#!/usr/bin/env python3
# coding: utf-8
"""Refresh config/*.txt with the latest VapourSynth release and a matching embeddable Python.

Progress goes to stderr; the only line on stdout is the summary used as the commit message.
"""
import os
import re
import sys
from urllib.parse import urljoin

import requests

VS_REPO = "vapoursynth/vapoursynth"
VS_PYPI = "https://pypi.org/pypi/vapoursynth/json"
PY_INDEX = "https://www.python.org/ftp/python/index-windows.json"

session = requests.Session()
session.headers["User-Agent"] = "vapoursynth-portable-win64-updater"


def log(*args) -> None:
    print(*args, file=sys.stderr)


def get(url: str, **kwargs) -> requests.Response:
    resp = session.get(url, timeout=60, **kwargs)
    resp.raise_for_status()
    return resp


def upstream_file(tag: str, path: str) -> str:
    return get(f"https://raw.githubusercontent.com/{VS_REPO}/refs/tags/{tag}/{path}").text


def latest_vs_release() -> tuple[str, list[str]]:
    """Newest stable VapourSynth on PyPI with a Windows x64 wheel, and those wheels' file names.

    PyPI gets the wheel even when the GitHub release has no assets (R77).
    """
    candidates = []
    for version, files in get(VS_PYPI).json()["releases"].items():
        if not re.fullmatch(r"\d+(\.\d+)*", version):  # skip 82rc1, 80a1, ...
            continue
        wheels = [f["filename"] for f in files if f["filename"].endswith("-win_amd64.whl") and not f["yanked"]]
        if wheels:
            candidates.append((tuple(map(int, version.split("."))), version, wheels))
    if not candidates:
        raise RuntimeError("no stable VapourSynth release with a Windows x64 wheel found on PyPI")
    _, version, wheels = max(candidates)
    return version, wheels


def has_wheel_for(wheels: list[str], major: int, minor: int) -> bool:
    """Whether one of the wheels installs on CPython major.minor (abi3 from its floor, or an exact cpXY)."""
    for wheel in wheels:
        python_tags, abi, _ = wheel.removesuffix(".whl").split("-")[-3:]
        for tag in python_tags.split("."):
            m = re.fullmatch(r"cp(\d)(\d+)", tag)
            if not m:
                continue
            tag_version = (int(m.group(1)), int(m.group(2)))
            if abi == "abi3" and tag_version <= (major, minor):
                return True
            if abi == f"cp{major}{minor}" and tag_version == (major, minor):
                return True
    return False


def upstream_python_version(tag: str) -> tuple[int, int]:
    """Python version upstream's own portable installer uses by default for this release.

    The Windows wheel is built and tested on this version (cp314 at R82) and retagged as
    cp312-abi3, so the wheel tag only gives the minimum, not the version to ship.
    """
    script = upstream_file(tag, "installer/install-portable-vapoursynth.ps1")
    major = re.search(r"\[int\]\$PythonVersionMajor\s*=\s*(\d+)", script)
    minor = re.search(r"\[int\]\$PythonVersionMinor\s*=\s*(\d+)", script)
    if not (major and minor):
        raise RuntimeError(f"cannot find the default Python version in install-portable-vapoursynth.ps1 at {tag}")
    version = (int(major.group(1)), int(minor.group(1)))

    pyproject = upstream_file(tag, "pyproject.toml")
    floor = re.search(r'requires-python\s*=\s*">=\s*(\d+)\.(\d+)', pyproject)
    if floor and version < (int(floor.group(1)), int(floor.group(2))):
        raise RuntimeError(f"Python {version} is older than requires-python {floor.group(0)} at {tag}")
    return version


def latest_python_embed(major: int, minor: int) -> str:
    """Newest stable Python major.minor with an embeddable amd64 build, from python.org's Windows index.

    Only bugfix releases get Windows binaries, so a security-only branch stays on its last
    bugfix release (e.g. 3.12.10) even when newer source-only tags exist.
    """
    want = f"pythonembed-{major}.{minor}-64"
    url = PY_INDEX
    while url:
        index = get(url).json()
        versions = [
            v["sort-version"] for v in index["versions"]
            if v["id"] == want and re.fullmatch(r"\d+\.\d+\.\d+", v["sort-version"])
        ]
        if versions:
            return max(versions, key=lambda v: tuple(map(int, v.split("."))))
        url = urljoin(url, index["next"]) if index.get("next") else None
    raise RuntimeError(f"no stable embeddable build of Python {major}.{minor} found on python.org")


def check_python_embed_zip(version: str) -> str:
    """The classic python-X.Y.Z-embed-amd64.zip the build downloads.

    The index above points at the install manager's "-embeddable-" package, a different file;
    the classic zip is the one on the release page and the one upstream's installer uses.
    """
    url = f"https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip"
    session.head(url, timeout=60, allow_redirects=True).raise_for_status()
    return url


def write_config(name: str, value: str) -> None:
    with open(os.path.join("config", name), mode="w", encoding="utf-8", newline="\n") as f:
        print(value, file=f)


if __name__ == "__main__":
    vs_version, vs_wheels = latest_vs_release()
    vs_tag = f"R{vs_version}"  # PyPI 82 <-> git tag R82; the build installs vapoursynth==${tag#R}
    log(f"VapourSynth {vs_tag} on PyPI: {', '.join(vs_wheels)}")

    py_major, py_minor = upstream_python_version(vs_tag)
    log(f"Upstream portable installer of {vs_tag} uses Python {py_major}.{py_minor}")
    if not has_wheel_for(vs_wheels, py_major, py_minor):
        raise RuntimeError(f"no VapourSynth {vs_version} wheel on PyPI installs on Python {py_major}.{py_minor}")

    py_version = latest_python_embed(py_major, py_minor)
    log(f"Python {py_version}: {check_python_embed_zip(py_version)}")

    write_config("VapourSynth.txt", vs_tag)
    write_config("Python.txt", py_version)

    print("VapourSynth {}, Python {}: bump version to v0.{}.{}".format(
        vs_tag,
        py_version,
        py_version.replace(".", ""),
        vs_tag.replace("R", "").replace("C", "").replace("-", "."),
    ))

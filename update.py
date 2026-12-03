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
PY_INDEX = "https://www.python.org/ftp/python/index-windows.json"

session = requests.Session()
session.headers["User-Agent"] = "vapoursynth-portable-win64-updater"


def log(*args) -> None:
    print(*args, file=sys.stderr)


def get(url: str, **kwargs) -> requests.Response:
    resp = session.get(url, timeout=60, **kwargs)
    resp.raise_for_status()
    return resp


def github_api(path: str):
    headers = {"Accept": "application/vnd.github+json"}
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    return get(f"https://api.github.com/{path}", headers=headers).json()


def upstream_file(tag: str, path: str) -> str:
    return get(f"https://raw.githubusercontent.com/{VS_REPO}/refs/tags/{tag}/{path}").text


def latest_vs_release() -> tuple[str, str]:
    """Newest stable release that actually ships a portable zip (R77, for example, has no assets)."""
    for release in github_api(f"repos/{VS_REPO}/releases?per_page=30"):
        if release["draft"] or release["prerelease"]:
            continue
        tag = release["tag_name"]
        assets = {a["name"]: a["browser_download_url"] for a in release["assets"]}
        url = assets.get(f"VapourSynth64-Portable-{tag}.zip")
        if not url:
            # fallback: shortest "*portable*.zip", which skips "Install-Portable-VapourSynth-*.zip"
            candidates = [n for n in assets if "portable" in n.lower() and n.lower().endswith(".zip")]
            if candidates:
                url = assets[min(candidates, key=len)]
        if url:
            return tag, url
        log(f"VapourSynth {tag} has no portable zip attached, skipping it")
    raise RuntimeError("no stable VapourSynth release with a portable zip found")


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
    vs_tag, vs_portable_url = latest_vs_release()
    log(f"VapourSynth {vs_tag}: {vs_portable_url}")

    py_major, py_minor = upstream_python_version(vs_tag)
    log(f"Upstream portable installer of {vs_tag} uses Python {py_major}.{py_minor}")

    py_version = latest_python_embed(py_major, py_minor)
    log(f"Python {py_version}: {check_python_embed_zip(py_version)}")

    write_config("VapourSynth.txt", vs_tag)
    write_config("VapourSynthPortable.txt", vs_portable_url)
    write_config("Python.txt", py_version)

    print("VapourSynth {}, Python {}: bump version to v0.{}.{}".format(
        vs_tag,
        py_version,
        py_version.replace(".", ""),
        vs_tag.replace("R", "").replace("C", "").replace("-", "."),
    ))

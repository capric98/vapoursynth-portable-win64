#!/usr/bin/env python3
# coding: utf-8
"""Pre-release check of an extracted portable package.

Run it with the package's own python.exe, after bootstrap.bat has put the package on PATH:

    python tests\\test_portable.py <package dir> <config dir>

Every check runs and all failures are listed at the end, so one CI run shows everything that is
broken. The checks:
  * python / vspipe / pip / vsrepo resolve inside the package, through the .bat launchers;
  * nothing is imported or loaded from outside the package (sys.path, modules, plugin DLLs);
  * VapourSynth needs no `vapoursynth config` and is the release in config/VapourSynth.txt;
  * creating a core autoloads every plugin in the package without a complaint (no API 3 builds,
    missing DLLs or duplicate namespaces);
  * every package in config/Plugins.txt and config/Scripts.txt (vsrepo) and config/PyPI.txt (pip)
    loads: plugin namespaces in the core, Python modules on import;
  * vspipe renders a clip through vspipe.bat, with the same plugins and modules available there.
"""
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

failures: list[str] = []


def check(ok: bool, message: str) -> bool:
    print(("ok    " if ok else "FAIL  ") + message, flush=True)
    if not ok:
        failures.append(message)
    return ok


def inside(path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(root)
        return True
    except ValueError:
        return False


def run(command: str) -> subprocess.CompletedProcess:
    # shell=True so cmd.exe resolves the command through PATH/PATHEXT, as a user's prompt would
    return subprocess.run(command, shell=True, capture_output=True, text=True, errors="replace")


def lookup(db: list[dict], name: str) -> dict | None:
    """A vsrepo package the way vsrepo finds it: identifier, namespace, modulename, then name."""
    for key in ("identifier", "namespace", "modulename"):
        for p in db:
            if p.get(key) == name:
                return p
    return next((p for p in db if p["name"].casefold() == name.casefold()), None)


def script_modules(package: dict) -> list[str]:
    """Top-level modules of a vsrepo PyScript, from its file names.

    Not the modulename field: insaneAA's says `insaneaa` for insaneAA.py, and imports are
    case-sensitive even on Windows.
    """
    release = next(r for r in package["releases"] if "script" in r)
    return sorted({Path(f).parts[0].removesuffix(".py") for f in release["script"]["files"]})


def requirement_names(path: Path) -> list[str]:
    """Project names in a pip requirements file (no options or URLs in ours)."""
    names = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", line.split("#")[0].strip())
        if m:
            names.append(m.group(0))
    return names


def dist_modules(dist: metadata.Distribution) -> list[str]:
    """Top-level modules and packages an installed distribution put in site-packages."""
    modules = set()
    for f in dist.files or []:
        if len(f.parts) == 1 and f.suffix == ".py":
            modules.add(f.stem)
        elif len(f.parts) == 2 and f.parts[1] == "__init__.py":
            modules.add(f.parts[0])
    modules.discard("vapoursynth")  # plugin wheels only add DLLs under vapoursynth/plugins
    return sorted(modules)


VPY = """\
import importlib
import vapoursynth as vs
from vapoursynth import core

def _arg(value):
    return value.decode() if isinstance(value, bytes) else value

for ns in filter(None, _arg(namespaces).split(",")):
    getattr(core, ns)  # AttributeError if the plugin did not load inside vspipe
for module in filter(None, _arg(modules).split(",")):
    importlib.import_module(module)

core.std.BlankClip(width=64, height=48, format=vs.YUV420P8, length=10, color=[235, 128, 128]).set_output()
"""


def main() -> int:
    root = Path(sys.argv[1]).resolve()
    config = Path(sys.argv[2])
    print(f"package: {root}\npython:  {sys.executable}\n")

    # --- the interpreter and the commands on PATH --------------------------------------------
    check(inside(sys.executable, root), f"python.exe is the packaged one: {sys.executable}")
    script_dir = Path(__file__).resolve().parent
    outside = [p for p in sys.path if p and not inside(p, root) and Path(p).resolve() != script_dir]
    check(not outside, f"sys.path stays inside the package: {outside or 'yes'}")

    for name, suffix in (("python", ".exe"), ("vspipe", ".bat"), ("pip", ".bat"), ("vsrepo", ".bat")):
        found = shutil.which(name)
        check(found is not None and inside(found, root) and found.lower().endswith(suffix),
              f"`{name}` resolves to the package's {suffix} launcher: {found}")
    leftovers = sorted(p.name for p in (root / "Python3" / "Scripts").glob("*.exe"))
    check(not leftovers, f"no Scripts\\*.exe launchers with the build machine's python.exe baked in: {leftovers or 'none'}")

    # --- VapourSynth itself --------------------------------------------------------------------
    import vapoursynth as vs
    from vapoursynth import core

    expected_release = (config / "VapourSynth.txt").read_text(encoding="utf-8").strip().removeprefix("R")
    check(str(core.core_version.release_major) == expected_release,
          f"VapourSynth core is R{core.core_version.release_major}, config says R{expected_release}")
    check(inside(vs.__file__, root), f"vapoursynth module is the packaged one: {vs.__file__}")
    check(inside(vs.get_plugin_dir(), root), f"plugin autoload dir is in the package: {vs.get_plugin_dir()}")

    env = run("python -m vapoursynth check-env")
    check(env.returncode == 0 and "NOT CONFIGURED" not in env.stdout,
          "VapourSynth works without `vapoursynth config` (portable layout detected)")
    print("      " + env.stdout.strip().replace("\n", "\n      "))

    plugins = {p.namespace: p for p in core.plugins()}
    foreign = [f"{ns}: {p.plugin_path}" for ns, p in plugins.items() if p.plugin_path and not inside(p.plugin_path, root)]
    check(not foreign, f"all {len(plugins)} loaded plugins come from the package: {foreign or 'yes'}")

    # a fresh process, so the messages VapourSynth prints while autoloading can be read back
    probe = subprocess.run([sys.executable, "-c", "from vapoursynth import core; core.plugins()"],
                           capture_output=True, encoding="utf-8", errors="replace")
    complaints = probe.stderr.strip()
    check(probe.returncode == 0 and not complaints, "creating a core autoloads every plugin file without a complaint")
    if complaints:
        print("      " + complaints.replace("\n", "\n      "))

    namespaces, modules = [], []

    def try_import(module: str, what: str) -> None:
        try:
            loaded = importlib.import_module(module)
        except Exception as e:  # noqa: BLE001 - any import error means the package is unusable
            check(False, f"{what} imports as `{module}`: {type(e).__name__}: {e}")
            return
        location = getattr(loaded, "__file__", None) or next(iter(getattr(loaded, "__path__", [])), "")
        if check(inside(location, root), f"{what} imports as `{module}` ({location})"):
            modules.append(module)

    # --- vsrepo packages listed in config (their dependencies may be API 3 builds removed at build time)
    update = run("vsrepo update")
    check(update.returncode == 0, f"`vsrepo update` works from the package (exit {update.returncode})")
    db_path = Path(os.environ["APPDATA"]) / "vsrepo" / "vspackages3.json"
    db = json.loads(db_path.read_text(encoding="utf-8"))["packages"]

    print()
    for listing in ("Scripts.txt", "Plugins.txt"):
        for name in (config / listing).read_text(encoding="utf-8").split():
            p = lookup(db, name)
            if p is None:
                check(False, f"vsrepo has no package named {name!r} ({listing})")
                continue
            what = f"vsrepo {p['type']} {p['name']}"
            if p.get("category") == "Plugin Dependency":
                print(f"skip  {what}: a library other plugins use, not a plugin")
            elif p["type"] == "VSPlugin":
                plugin = plugins.get(p["namespace"])
                if check(plugin is not None, f"{what} loads as core.{p['namespace']}" + (f" ({plugin.plugin_path})" if plugin else "")):
                    namespaces.append(p["namespace"])
            elif p["type"] == "PyScript":
                for module in script_modules(p):
                    try_import(module, what)
            elif p["type"] == "PyWheel":
                try_import(p["modulename"], what)
            else:
                print(f"skip  {what} (type {p['type']})")

    # --- pip packages listed in config -----------------------------------------------------------
    plugin_dir = Path(vs.get_plugin_dir()).resolve()
    for name in requirement_names(config / "PyPI.txt"):
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            check(False, f"pip {name} is installed")
            continue
        what = f"pip {name} {dist.version}"
        files = {Path(dist.locate_file(f)).resolve() for f in dist.files or []}
        if any(f.suffix.lower() in (".dll", ".so", ".dylib") and inside(f, plugin_dir) for f in files):
            # a wheel may carry helper DLLs too (akarin's libzstd.dll); at least one must be a plugin
            loaded = sorted(ns for ns, p in plugins.items() if p.plugin_path and Path(p.plugin_path).resolve() in files)
            if check(bool(loaded), f"{what} loads as {', '.join('core.' + ns for ns in loaded) or 'no plugin'}"):
                namespaces += loaded
        for module in dist_modules(dist):
            try_import(module, what)

    # --- vspipe through the launcher -----------------------------------------------------------
    version = run("vspipe --version")
    check(version.returncode == 0 and f"Core R{expected_release}" in version.stdout,
          f"`vspipe --version` reports Core R{expected_release}")

    with tempfile.TemporaryDirectory(prefix="vs portable ") as tmp:  # a space in the path on purpose
        script = Path(tmp) / "test script.vpy"
        script.write_text(VPY, encoding="utf-8")
        output = Path(tmp) / "out.y4m"
        render = run(f'vspipe "{script}" "{output}" -c y4m -a "namespaces={",".join(namespaces)}" -a "modules={",".join(modules)}"')
        data = output.read_bytes() if output.exists() else b""
        header, _, _ = data.partition(b"\n")
        expected_size = len(header) + 1 + 10 * (len(b"FRAME\n") + 64 * 48 * 3 // 2)
        tokens = header.split()  # b"YUV4MPEG2 C420 W64 H48 F24:1 ..."
        ok = (render.returncode == 0 and tokens[:1] == [b"YUV4MPEG2"] and {b"W64", b"H48"} <= set(tokens)
              and len(data) == expected_size)
        check(ok, f"vspipe renders 10 frames with the {len(namespaces)} plugins and {len(modules)} modules present "
                  f"(exit {render.returncode}, {len(data)}/{expected_size} bytes)")
        if not ok:
            print("      " + (render.stdout + render.stderr).strip().replace("\n", "\n      "))

    pip = run("pip --version")
    check(pip.returncode == 0 and inside(pip.stdout.split(" from ")[-1].split(" (python")[0], root),
          f"`pip` runs from the package: {pip.stdout.strip()}")

    print()
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

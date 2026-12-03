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
  * every package in config/Plugins.txt and config/Scripts.txt, plus the dependencies vsrepo pulls
    in, loads: VSPlugin namespaces in the core, PyScript/PyWheel modules on import;
  * vspipe renders a clip through vspipe.bat, with the same plugins and modules available there.
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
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


def resolve_packages(db: list[dict], names: list[str]) -> dict[str, dict]:
    """The packages vsrepo installs for `names`, dependencies included, by vsrepo's own lookup order."""

    def lookup(name: str):
        for key in ("identifier", "namespace", "modulename"):
            for p in db:
                if p.get(key) == name:
                    return p
        return next((p for p in db if p["name"].casefold() == name.casefold()), None)

    resolved: dict[str, dict] = {}

    def walk(name: str, via: str) -> None:
        p = lookup(name)
        if p is None:
            check(False, f"vsrepo has no package named {name!r} ({via})")
            return
        if p["identifier"] in resolved:
            return
        resolved[p["identifier"]] = p
        for dep in p.get("dependencies", []):
            if isinstance(dep, str):
                walk(dep, f"dependency of {p['name']}")

    for name in names:
        walk(name, "listed in config")
    return resolved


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

    # --- the packages from config, via vsrepo's database ---------------------------------------
    update = run("vsrepo update")
    check(update.returncode == 0, f"`vsrepo update` works from the package (exit {update.returncode})")
    db_path = Path(os.environ["APPDATA"]) / "vsrepo" / "vspackages3.json"
    db = json.loads(db_path.read_text(encoding="utf-8"))["packages"]

    names = []
    for listing in ("Scripts.txt", "Plugins.txt"):
        names += (config / listing).read_text(encoding="utf-8").split()
    packages = resolve_packages(db, names)
    print(f"\n{len(names)} packages listed, {len(packages)} with dependencies")

    namespaces, modules = [], []
    for p in sorted(packages.values(), key=lambda p: p["name"].casefold()):
        if p["type"] == "VSPlugin":
            ns = p["namespace"]
            plugin = plugins.get(ns)
            check(plugin is not None, f"plugin {p['name']} loads as core.{ns}" + (f" ({plugin.plugin_path})" if plugin else ""))
            if plugin:
                namespaces.append(ns)
        elif p["type"] in ("PyScript", "PyWheel"):
            module = p["modulename"]
            try:
                loaded = importlib.import_module(module)
            except Exception as e:  # noqa: BLE001 - any import error means the script is unusable
                check(False, f"{p['type']} {p['name']} imports as `{module}`: {type(e).__name__}: {e}")
            else:
                check(inside(loaded.__file__, root), f"{p['type']} {p['name']} imports as `{module}` ({loaded.__file__})")
                modules.append(module)
        else:
            print(f"skip  {p['name']} (type {p['type']})")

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

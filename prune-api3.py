#!/usr/bin/env python3
# coding: utf-8
"""Delete the plugins the packaged VapourSynth refuses because they use API 3.

VapourSynth has not loaded API 3 plugins since R80, but vsrepo still installs API 3 builds as
dependencies of scripts such as havsfunc. Left in the package, each one only prints a warning
every time a core is created. Run it with the package's own python.exe.
"""
import re
import subprocess
import sys
from pathlib import Path

import vapoursynth as vs

API3 = re.compile(r"Plugin (.+) uses API 3, which is no longer supported\.")


def autoload_messages() -> list[str]:
    """What VapourSynth prints while autoloading plugins into a new core."""
    probe = subprocess.run([sys.executable, "-c", "from vapoursynth import core; core.plugins()"],
                           capture_output=True, encoding="utf-8", errors="replace")
    return probe.stderr.splitlines()


if __name__ == "__main__":
    plugin_dir = Path(vs.get_plugin_dir()).resolve()
    for line in autoload_messages():
        m = API3.fullmatch(line.strip())
        if not m:
            continue
        path = Path(m.group(1)).resolve()
        path.relative_to(plugin_dir)  # raises rather than delete anything outside the plugin directory
        path.unlink()
        print(f"removed API 3 plugin {path.relative_to(plugin_dir)}")

    # whatever is left is for the test job to fail on; show it in the build log too
    for line in autoload_messages():
        print(f"autoload: {line}")

@echo off
rem vsrepo 2.0.0 has no __main__ module, so run vsrepo.vsrepo directly
"%~dp0python.exe" -m vsrepo.vsrepo %*

@echo off
rem relative path on purpose: pip's Scripts\vspipe.exe would hard-code the build machine's python.exe
"%~dp0Lib\site-packages\vapoursynth\vspipe.exe" %*

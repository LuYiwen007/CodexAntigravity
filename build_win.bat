@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_win.ps1" %*
set "BUILD_STATUS=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %BUILD_STATUS%

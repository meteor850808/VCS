@echo off
setlocal
title VCS Offline Deploy
rem Self-elevate to Administrator if needed.
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator privileges...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
    exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\deploy.ps1" %*
set RC=%errorlevel%
if %RC% neq 0 (
    echo.
    echo Deploy FAILED ^(exit %RC%^). See deploy\logs\ for details.
) else (
    echo.
    echo Deploy SUCCESS.
)
pause
exit /b %RC%

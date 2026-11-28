@echo off
title Sunone Client v6.20-AlignedMaster (main.py)
cd /d "%~dp0"

echo ========================================================
echo   Sunone Client v6.20-AlignedMaster (main.py)
echo   Low-Latency Dual-Machine Vision Link (640 TRT Mode)
echo ========================================================
echo.
echo [INFO] Target Server: 192.168.3.10:9999 (UDP/JPEG)
echo [INFO] Local Display: 2.5K 165Hz DXGI Capture
echo.

set "PY_BIN=python"

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python not found in PATH!
    pause
    exit /b 1
)

echo Starting Client...
"%PY_BIN%" main.py

if errorlevel 1 (
    echo.
    echo [ERROR] Client exited with error code %errorlevel%
    pause
) else (
    echo.
    echo [INFO] Client stopped normally.
    pause
)

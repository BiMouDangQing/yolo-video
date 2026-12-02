@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

REM ==================================================================
REM  Offline dependency installer (portable). Keep this file ASCII-only.
REM  Uses the bundled portable Python - no system Python required.
REM ==================================================================

set "VENV_PY=%~dp0python\python.exe"

echo ============================================
echo   Offline dependency install (portable)
echo ============================================
echo.

if not exist "%VENV_PY%" (
    echo [ERROR] Portable Python not found: %VENV_PY%
    echo.
    echo Please make sure the 'python\' folder is present.
    echo.
    pause
    exit /b 1
)

echo Installing dependencies from local wheels ...
"%VENV_PY%" -m pip install --no-index --find-links "%~dp0camera-console\wheels" -r "%~dp0camera-console\requirements-cpu.txt"
if errorlevel 1 (
    echo [ERROR] Offline install failed. See error above.
    echo.
    pause
    exit /b 1
)

echo.
echo [ OK ] Dependencies installed. Start with start.bat
echo.
pause
exit /b 0

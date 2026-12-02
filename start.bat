@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

REM ==================================================================
REM  Portable launcher. Keep this file ASCII-only.
REM  Uses the bundled portable Python (python\python.exe) - no system
REM  Python install required, fully offline.
REM ==================================================================

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "VENV_PY=%~dp0python\python.exe"
set "APP_DIR=%~dp0camera-console"

echo ============================================
echo   Industrial Camera Console (portable)
echo ============================================
echo.
echo Keep this window OPEN. Closing it stops the server.

if not exist "%VENV_PY%" goto :no_py

"%VENV_PY%" -c "import flask, cv2, numpy" >nul 2>&1
if errorlevel 1 goto :no_deps

echo [ OK ] Portable Python and dependencies ready.
echo Interpreter: %VENV_PY%
echo.

cd /d "%APP_DIR%"
"%VENV_PY%" app.py %*
set "RC=%ERRORLEVEL%"
goto :done

:no_py
echo [ERROR] Portable Python not found.
echo     %VENV_PY%
echo.
echo Make sure the python\ folder is present in this release.
echo.
set "RC=2"
goto :done

:no_deps
echo [ERROR] Missing dependencies in portable Python.
echo.
echo Run install_offline.bat first to install them from local wheels.
echo.
set "RC=2"
goto :done

:done
echo.
if "%RC%"=="0" (
    echo Stopped.
) else (
    echo [FAILED] exit code %RC%
)
echo.
pause
exit /b %RC%

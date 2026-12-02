@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

REM ==================================================================
REM  IMPORTANT: keep this file ASCII-only.
REM  cmd.exe mis-parses batch files containing UTF-8 multi-byte
REM  characters (e.g. Chinese REM/echo text), truncating the line and
REM  executing the tail as a command. Chinese user-facing messages are
REM  printed by app.py instead.
REM ==================================================================

REM Force UTF-8 so Python output renders correctly under chcp 65001.
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

for %%I in ("%~dp0..") do set "PROJECT_ROOT=%%~fI"
for %%I in ("%~dp0..\.venv\Scripts\python.exe") do set "VENV_PY=%%~fI"

echo ============================================
echo   Industrial Camera Console
echo ============================================
echo.
echo Keep this window OPEN. Closing it stops the server.

REM Use ONLY the project-local .venv. Never borrow another project or
REM Conda env, so dependency versions cannot leak between projects.
if not exist "%VENV_PY%" goto :no_venv

"%VENV_PY%" -c "import flask, cv2, numpy" >nul 2>&1
if errorlevel 1 goto :deps_broken

"%VENV_PY%" -c "import torch; assert torch.cuda.is_available()" >nul 2>&1
if errorlevel 1 (
    echo [WARN] Env OK but CUDA unavailable - YOLO26 will fall back to CPU.
) else (
    echo [ OK ] YOLO26 ready, GPU available.
)
echo Interpreter: %VENV_PY%
echo.

"%VENV_PY%" app.py %*
set "RC=%ERRORLEVEL%"
goto :done

:no_venv
echo [ERROR] Project virtualenv not found:
echo     %VENV_PY%
echo.
echo Create it once with:
echo     cd /d "%PROJECT_ROOT%"
echo     python -m venv .venv
echo     .venv\Scripts\python.exe -m pip install -r camera-console\requirements.txt
echo.
set "RC=2"
goto :done

:deps_broken
echo [ERROR] Project env is missing dependencies ^(Flask / OpenCV / NumPy^).
echo.
echo Install them with:
echo     "%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
SET "RC=2"
goto :done

:done
echo.
if "%RC%"=="0" goto :done_ok
echo [FAILED] exit code %RC%
if "%RC%"=="2" echo Fix the environment problem above, then run start.bat again.
if "%RC%"=="1" echo Startup failed. See the error above for details.
goto :done_pause

:done_ok
echo Stopped.

:done_pause
echo.
pause
set "FINAL_RC=%RC%"
endlocal & exit /b %FINAL_RC%

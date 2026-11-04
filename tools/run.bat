@echo off
REM ============================================================
REM  Computer-TELL-you-who-you-are - launch from source (Windows)
REM
REM  Messages are ASCII-only on purpose: cmd.exe mis-parses
REM  UTF-8 batch files containing CJK text (it reads bytes and
REM  drifts on multi-byte characters, then tries to execute line
REM  fragments as commands). Documentation lives in README.md.
REM ============================================================
setlocal
cd /d "%~dp0.."

echo ============================================================
echo   Computer-TELL-you-who-you-are - launching from source
echo ============================================================
echo.

if not exist "code\app.py" (
    echo [ERROR] code\app.py not found.
    echo         Run this script from the tools\ folder of the repo.
    pause
    exit /b 1
)

REM -- Find a Python that has tkinter (the GUI needs it)
set "PY=python"
"%PY%" -c "import tkinter" 2>nul
if errorlevel 1 (
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
        set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    )
)
"%PY%" -c "import tkinter" 2>nul
if errorlevel 1 (
    echo [ERROR] No usable Python found, or this Python lacks tkinter.
    echo.
    echo   Option 1: install Python 3.10+ from python.org and tick
    echo             "Add python.exe to PATH" and "tcl/tk and IDLE".
    echo   Option 2: skip the GUI and use the command line:
    echo             python code\msime_extract.py -o ime.md
    echo             python code\browser_extract.py -o browser.md
    echo.
    pause
    exit /b 1
)

echo Interpreter: %PY%
echo Starting the GUI...
echo (closing the window exits; this console closes with it)
echo.

"%PY%" "code\app.py"

if errorlevel 1 (
    echo.
    echo [ERROR] The program exited abnormally. Please include the
    echo         traceback above when opening an issue.
    pause
)

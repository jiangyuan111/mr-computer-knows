@echo off
REM ============================================================
REM  Computer-TELL-you-who-you-are - build a single-file exe (Windows)
REM
REM  Messages are ASCII-only on purpose: cmd.exe mis-parses
REM  UTF-8 batch files containing CJK text. See README.md.
REM ============================================================
setlocal
cd /d "%~dp0.."

echo ============================================================
echo   Computer-TELL-you-who-you-are - build single-file exe
echo ============================================================
echo.

REM -- 0. Normalize the repo root (drops the ".." from every path)
pushd "%~dp0.."
set "ROOT=%CD%"
popd
echo [0/4] Repo root: %ROOT%
echo.

REM -- 0b. Pre-create build\ and dist\
REM       PyInstaller creates specpath with "if not exists: makedirs",
REM       a check-then-act race. Any interference (leftovers, AV scan,
REM       an interrupted build) turns it into WinError 183. Creating the
REM       directories first makes that code path unreachable.
if exist "%ROOT%\build" if not exist "%ROOT%\build\" (
    echo        build is a file, not a directory - removing it
    del /f /q "%ROOT%\build"
)
if not exist "%ROOT%\build\" mkdir "%ROOT%\build"
if not exist "%ROOT%\dist\" mkdir "%ROOT%\dist"
echo        build: %ROOT%\build
echo        dist : %ROOT%\dist
echo.

REM -- 1. Find a Python that has tkinter
set "PY=python"
"%PY%" -c "import tkinter" 2>nul
if errorlevel 1 (
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
        set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    )
)
"%PY%" -c "import tkinter" 2>nul
if errorlevel 1 (
    echo [1/4] ERROR: no Python with tkinter found.
    echo         Install full Python 3.10+ including tcl/tk.
    pause
    exit /b 1
)
echo [1/4] Python: %PY%

"%PY%" -c "import PyInstaller" 2>nul
if errorlevel 1 (
    echo         PyInstaller not found, installing...
    "%PY%" -m pip install pyinstaller
    if errorlevel 1 (
        echo.
        echo [ERROR] Install failed. Check your network, or run:
        echo         pip install pyinstaller
        pause
        exit /b 1
    )
) else (
    echo         PyInstaller ready
)

REM -- 2. Build
REM    The .spec holds the size optimisation rules (exclude the indirectly
REM    pulled-in OpenSSL, trim unused Tcl data, optimise bytecode). Pass no
REM    --onefile / --windowed / --name here: those live in the spec now.
echo.
echo [2/4] Building (1-3 minutes)...
echo.

if not exist "%ROOT%\tools\app.spec" (
    echo [ERROR] tools\app.spec not found - incomplete download?
    pause
    exit /b 1
)

"%PY%" -m PyInstaller --noconfirm --clean ^
    --distpath "%ROOT%\dist" ^
    --workpath "%ROOT%\build" ^
    "%ROOT%\tools\app.spec"

if errorlevel 1 (
    echo.
    echo [ERROR] Build failed. Common causes:
    echo   1. build\ is locked - close Explorer preview / pause antivirus
    echo   2. tkinter missing - use a full Python install
    echo   3. syntax error in code - run: python code\app.py
    pause
    exit /b 1
)

REM -- 3. Verify
echo.
echo [3/4] Verifying output...
if not exist "%ROOT%\dist\Computer-TELL-you-who-you-are.exe" (
    echo [ERROR] Build reported success but the exe is missing.
    pause
    exit /b 1
)
for %%F in ("%ROOT%\dist\Computer-TELL-you-who-you-are.exe") do echo        %%~nxF  %%~zF bytes

echo.
echo ============================================================
echo   Done: %ROOT%\dist\Computer-TELL-you-who-you-are.exe
echo ============================================================
echo.
echo The exe bundles the Python runtime: copy it to any 64-bit
echo Windows machine and double-click - no Python needed there.
echo   - 64-bit only (packed with 64-bit Python)
echo   - unsigned, so SmartScreen may warn once on first run
echo.
pause

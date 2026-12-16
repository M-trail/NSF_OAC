@echo off
setlocal EnableExtensions

cd /d "%~dp0"

echo ========================================
echo SUMOtoRoadRunner Setup - Browser UI
echo ========================================

REM --------------------------------------------------
REM 1) Detect Python automatically.
REM    Priority: regular Python first, then Conda fallback.
REM    If Python is missing, try to install Python 3.12 with winget.
REM    Windows Store aliases under WindowsApps are ignored.
REM --------------------------------------------------

set "PY_CMD="
call :detect_python

if not defined PY_CMD (
    echo [INFO] Working Python 3 was not found.
    call :install_python
    call :refresh_python_path
    set "PY_CMD="
    call :detect_python
)

if not defined PY_CMD (
    echo [ERROR] A working Python 3 installation was not found.
    echo Automatic Python installation failed or Python is not visible in this terminal.
    echo Try manually: winget install --id Python.Python.3.12 -e
    echo Then close this window and run this script again.
    pause
    exit /b 1
)

echo [OK] Python detected: %PY_CMD%

REM --------------------------------------------------
REM 2) Make sure there is a virtual environment that runs on THIS PC.
REM
REM    A .venv cannot be copied between machines. "python -m venv" writes the
REM    absolute path of the base interpreter into .venv\pyvenv.cfg, and every
REM    Scripts\*.exe wrapper bakes in the absolute path of the .venv it was
REM    built in. A .venv carried over from another PC, another user account, or
REM    even another folder therefore still LOOKS complete - every file is
REM    present - while every call into it fails with
REM        did not find executable at 'C:\Users\<someone else>\...\python.exe'
REM
REM    "if not exist .venv\Scripts\python.exe" cannot tell that apart from a
REM    healthy one, so setup reported "already exists" and then died a step
REM    later with nothing on screen to explain why. The question has to be
REM    whether the .venv still RUNS, which is what :venv_is_usable asks, and one
REM    that does not is thrown away and rebuilt from the Python found above.
REM
REM    Nothing here is written as an absolute path: "cd /d %~dp0" at the top
REM    means .venv is always the one sitting next to this file.
REM --------------------------------------------------

set "VENV_PY=%CD%\.venv\Scripts\python.exe"

call :venv_is_usable

if not errorlevel 1 (
    echo [OK] Virtual environment already exists.
) else (
    if exist ".venv" (
        echo [INFO] The virtual environment here was built for another PC or folder.
        echo [INFO] Rebuilding it for this one.
        rmdir /s /q ".venv" >nul 2>nul
        if exist ".venv" (
            echo [ERROR] Could not remove the old .venv folder.
            echo Close any running SUMOtoRoadRunner window, then run this script again.
            pause
            exit /b 1
        )
    )

    "%PY_CMD%" -m sumotoroadrunner.setup_spinner "Creating virtual environment" -- "%PY_CMD%" -m venv ".venv"
    if errorlevel 1 (
        echo [ERROR] Failed to create the virtual environment.
        pause
        exit /b 1
    )

    call :venv_is_usable
    if errorlevel 1 (
        echo [ERROR] The virtual environment was created but cannot run.
        pause
        exit /b 1
    )

    echo [OK] Virtual environment ready.
)

REM --------------------------------------------------
REM 3) Upgrade pip
REM --------------------------------------------------

"%VENV_PY%" -m sumotoroadrunner.setup_spinner "Preparing Python environment" -- "%VENV_PY%" -m pip install --quiet --upgrade pip

REM --------------------------------------------------
REM 4) Install requirements
REM --------------------------------------------------

if exist "requirements.txt" (
    "%VENV_PY%" -m sumotoroadrunner.setup_spinner "Installing required packages" -- "%VENV_PY%" -m pip install --quiet -r requirements.txt

    REM "if errorlevel 1", not "if %errorlevel% neq 0": inside a parenthesised
    REM block %errorlevel% is substituted when cmd PARSES the block, before pip
    REM has run, so it reported the previous command's result, not this one's.
    if errorlevel 1 (
        echo [ERROR] Failed to install required packages.
        pause
        exit /b 1
    )
) else (
    echo [ERROR] requirements.txt not found.
    pause
    exit /b 1
)

REM --------------------------------------------------
REM 5) Run the browser UI with pythonw.exe, detached.
REM    pythonw has no console, so this window can close and the server keeps
REM    running behind the page. Everything that would have been printed goes to
REM    temp\sumotoroadrunner_web.log instead. The page has a Quit button, and stops the
REM    server by itself if it is closed, so nothing is left running unseen.
REM    The Python packages and SUMO are checked inside sumotoroadrunner.shared.environment.
REM    The port must match DEFAULT_PORT in sumotoroadrunner\web\server.py.
REM --------------------------------------------------

set "PORT=8767"
set "LOGFILE=%CD%\temp\sumotoroadrunner_web.log"

set "VENV_PYW=%CD%\.venv\Scripts\pythonw.exe"
if not exist "%VENV_PYW%" set "VENV_PYW=%VENV_PY%"

REM Already running? Keep it only if it is running the code that is on disk.
REM It is started with pythonw and has no window, so a server left over from
REM before an edit is invisible: the browser opens, the page looks right, and
REM every fix that was made since it started is missing. ensure_fresh decides.
REM   0 = keep it   1 = start a new one   2 = the port is not ours
call :port_is_listening
if not errorlevel 1 (
    "%VENV_PY%" -m sumotoroadrunner.web.ensure_fresh --port %PORT%
    if errorlevel 2 (
        pause
        endlocal
        exit /b 1
    )
    if not errorlevel 1 (
        echo [OK] SUMOtoRoadRunner is already running and up to date. Opening the page.
        start "" "http://127.0.0.1:%PORT%"
        endlocal
        exit /b 0
    )
)

if not exist "%CD%\temp" mkdir "%CD%\temp"
echo [OK] Starting SUMOtoRoadRunner. The browser opens in a moment.
start "" "%VENV_PYW%" -m sumotoroadrunner.web --port %PORT% --log "%LOGFILE%"

REM Wait for it to answer. The environment check runs before the port opens.
set /a WAITED=0
:wait_for_server
timeout /t 1 /nobreak >nul
call :port_is_listening
if not errorlevel 1 goto server_up
set /a WAITED+=1
if %WAITED% lss 60 goto wait_for_server

echo.
echo [ERROR] SUMOtoRoadRunner did not start within 60 seconds.
if exist "%LOGFILE%" (
    echo --- %LOGFILE% ---
    type "%LOGFILE%"
)
pause
endlocal
exit /b 1

:server_up
endlocal
exit /b 0

REM ==================================================
REM Is anything listening on the UI port?
REM   errorlevel 0 = yes, 1 = no
REM ==================================================
:port_is_listening
netstat -ano -p tcp | findstr /c:"127.0.0.1:%PORT%" | findstr /i "LISTENING" >nul 2>nul
exit /b %errorlevel%

REM ==================================================
REM Can the .venv next to this script actually run here?
REM Existence is not enough: a .venv built on another PC or in another folder
REM has every file in place and still cannot start, so ask it to run something.
REM   errorlevel 0 = usable, 1 = missing or built somewhere else
REM ==================================================
:venv_is_usable
if not exist "%VENV_PY%" exit /b 1
"%VENV_PY%" -c "import sys" >nul 2>nul
if errorlevel 1 exit /b 1
exit /b 0

REM ==================================================
REM Install helpers
REM ==================================================

:install_python
where winget >nul 2>nul
if %errorlevel% neq 0 (
    echo [ERROR] winget was not found. Cannot install Python automatically.
    exit /b 1
)

echo [INFO] Installing Python 3.12 with winget...
echo [INFO] Windows may ask for permission. Please approve it if prompted.
winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements
if %errorlevel% neq 0 (
    echo [ERROR] Python installation failed.
    exit /b 1
)

echo [OK] Python installation command completed.
exit /b 0

:refresh_python_path
REM Update PATH for this CMD window after a fresh Python install.
set "PATH=%LocalAppData%\Programs\Python\Python312;%LocalAppData%\Programs\Python\Python312\Scripts;C:\Program Files\Python312;C:\Program Files\Python312\Scripts;%PATH%"
exit /b 0

REM ==================================================
REM Python detection helpers
REM ==================================================

:detect_python
REM A) Prefer normal Python from PATH, but skip Microsoft Store aliases.
for /f "delims=" %%P in ('where python 2^>nul') do (
    call :try_python "%%P"
    if defined PY_CMD exit /b 0
)

REM B) Try python3 from PATH.
for /f "delims=" %%P in ('where python3 2^>nul') do (
    call :try_python "%%P"
    if defined PY_CMD exit /b 0
)

REM C) Common python.org install locations.
call :try_python "%LocalAppData%\Programs\Python\Python312\python.exe"
if defined PY_CMD exit /b 0

call :try_python "C:\Program Files\Python312\python.exe"
if defined PY_CMD exit /b 0

REM D) Conda fallback locations. These are fallbacks, not the primary target.
call :try_python "C:\Users\%USERNAME%\anaconda3\python.exe"
if defined PY_CMD exit /b 0

call :try_python "C:\Users\%USERNAME%\miniconda3\python.exe"
if defined PY_CMD exit /b 0

exit /b 0

:try_python
set "CAND=%~1"

if not exist "%CAND%" exit /b 0

echo %CAND% | findstr /i /c:"\WindowsApps\" >nul
if %errorlevel%==0 exit /b 0

"%CAND%" --version 2>nul | findstr /r /c:"Python 3\." >nul
if %errorlevel% neq 0 exit /b 0

"%CAND%" -m venv --help >nul 2>nul
if %errorlevel% neq 0 exit /b 0

set "PY_CMD=%CAND%"
exit /b 0

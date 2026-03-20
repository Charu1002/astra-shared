@echo off
setlocal enabledelayedexpansion
REM ============================================================
REM  NetSim Astra — NSSM Install  (INTERNAL TESTING SERVER)
REM  Branch : release-internal
REM  Run as Administrator — one time only
REM ============================================================

REM ── CONFIG — edit these before running ──────────────────────
set REPO_PATH=C:\app\repo
set PYTHON_EXE=C:\Python311\python.exe
set MANAGE_DIR=C:\manage
set MAIN_SERVICE=netsim-astra
set MANAGE_SERVICE=netsim-astra-manage
set HEALTH_URL=http://127.0.0.1:8000/
set MANAGE_PORT=8500
set GIT_BRANCH=release-internal
set MAIN_APP_SCRIPT=C:\app\repo\satellite_planner.py
REM ────────────────────────────────────────────────────────────

echo.
echo ============================================================
echo  NetSim Astra NSSM Install  (internal server, branch: %GIT_BRANCH%)
echo ============================================================
echo.

REM ── Check Administrator ─────────────────────────────────────
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: This script must be run as Administrator.
    echo Right-click the bat file and select "Run as administrator".
    pause & exit /b 1
)

REM ── Check prerequisites ─────────────────────────────────────
where nssm >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: nssm not found on PATH.
    echo Download from https://nssm.cc and place nssm.exe in C:\Windows\System32\
    pause & exit /b 1
)

if not exist "%PYTHON_EXE%" (
    echo ERROR: Python not found at %PYTHON_EXE%
    echo Update PYTHON_EXE at the top of this script.
    pause & exit /b 1
)

if not exist "%MANAGE_DIR%\manage_server.py" (
    echo ERROR: manage_server.py not found at %MANAGE_DIR%\manage_server.py
    echo Copy the manage\ folder to %MANAGE_DIR%\ before running this script.
    pause & exit /b 1
)

if not exist "%REPO_PATH%\.git" (
    echo ERROR: No .git directory at %REPO_PATH%
    echo Update REPO_PATH at the top of this script.
    pause & exit /b 1
)

echo [OK] Prerequisites checked.
echo.

REM ── Write manage_config.json ────────────────────────────────
echo Writing %MANAGE_DIR%\manage_config.json ...
"%PYTHON_EXE%" -c "import json; open(r'%MANAGE_DIR%\manage_config.json','w').write(json.dumps({'git_branch':'%GIT_BRANCH%','service_name':'%MAIN_SERVICE%','repo_path':'%REPO_PATH%','health_url':'%HEALTH_URL%'},indent=2))"
if %errorlevel% neq 0 (
    echo ERROR: Failed to write manage_config.json
    pause & exit /b 1
)
echo [OK] manage_config.json written.
echo.

REM ── Install main app service ─────────────────────────────────
sc query "%MAIN_SERVICE%" >nul 2>&1
if %errorlevel% equ 0 (
    echo [SKIP] Main service "%MAIN_SERVICE%" already exists.
) else (
    echo Installing main app service "%MAIN_SERVICE%" ...
    nssm install "%MAIN_SERVICE%" "%PYTHON_EXE%" "%MAIN_APP_SCRIPT%"
    nssm set "%MAIN_SERVICE%" AppDirectory "%REPO_PATH%"
    nssm set "%MAIN_SERVICE%" DisplayName "NetSim Astra"
    nssm set "%MAIN_SERVICE%" Description "NetSim Astra satellite planning web application"
    nssm set "%MAIN_SERVICE%" AppStdout "%REPO_PATH%\logs\app_stdout.log"
    nssm set "%MAIN_SERVICE%" AppStderr "%REPO_PATH%\logs\app_stderr.log"
    nssm set "%MAIN_SERVICE%" AppRotateFiles 1
    nssm set "%MAIN_SERVICE%" AppRotateBytes 10485760
    nssm set "%MAIN_SERVICE%" Start SERVICE_AUTO_START
    echo [OK] Main app service installed.
)
echo.

REM ── Install management service ───────────────────────────────
sc query "%MANAGE_SERVICE%" >nul 2>&1
if %errorlevel% equ 0 (
    echo [SKIP] Manage service "%MANAGE_SERVICE%" already exists.
    echo        Updating AppEnvironmentExtra ...
    nssm set "%MANAGE_SERVICE%" AppEnvironmentExtra MANAGE_PORT=%MANAGE_PORT% MANAGE_KC_CLIENT_ID=manage-server
) else (
    echo Installing management service "%MANAGE_SERVICE%" ...
    nssm install "%MANAGE_SERVICE%" "%PYTHON_EXE%" "%MANAGE_DIR%\manage_server.py"
    nssm set "%MANAGE_SERVICE%" AppDirectory "%MANAGE_DIR%"
    nssm set "%MANAGE_SERVICE%" DisplayName "NetSim Astra Management"
    nssm set "%MANAGE_SERVICE%" Description "NetSim Astra remote management and deployment service"
    nssm set "%MANAGE_SERVICE%" AppStdout "%MANAGE_DIR%\manage_stdout.log"
    nssm set "%MANAGE_SERVICE%" AppStderr "%MANAGE_DIR%\manage_stderr.log"
    nssm set "%MANAGE_SERVICE%" AppRotateFiles 1
    nssm set "%MANAGE_SERVICE%" AppRotateBytes 5242880
    nssm set "%MANAGE_SERVICE%" Start SERVICE_AUTO_START
    nssm set "%MANAGE_SERVICE%" AppEnvironmentExtra MANAGE_PORT=%MANAGE_PORT% MANAGE_KC_CLIENT_ID=manage-server
    echo [OK] Management service installed.
)
echo.

REM ── Set restart-on-failure for manage service ────────────────
echo Configuring restart-on-failure for "%MANAGE_SERVICE%" ...
nssm set "%MANAGE_SERVICE%" AppExit Default Restart
nssm set "%MANAGE_SERVICE%" AppRestartDelay 5000
echo [OK] Manage service will auto-restart within 5s of any crash.
echo.

REM ── Create log directories ───────────────────────────────────
if not exist "%REPO_PATH%\logs" mkdir "%REPO_PATH%\logs"
if not exist "%MANAGE_DIR%\logs" mkdir "%MANAGE_DIR%\logs" 2>nul

REM ── Summary ──────────────────────────────────────────────────
echo ============================================================
echo  Install complete. REQUIRED NEXT STEPS:
echo ============================================================
echo.
echo  1. Set secrets as NSSM env vars (run each line in an Admin CMD):
echo.
echo     nssm set %MANAGE_SERVICE% AppEnvironmentExtra ^
echo         MANAGE_PORT=%MANAGE_PORT% ^
echo         MANAGE_KC_CLIENT_ID=manage-server ^
echo         MANAGE_SECRET=^<generate a random 64-char string^> ^
echo         MANAGE_KC_CLIENT_SECRET=^<from Keycloak client manage-server^>
echo.
echo  2. Add nginx location block (see deploy\nginx-manage.conf):
echo     - Set your office IP in the allow list
echo     - nginx -t  then  nssm restart nginx
echo.
echo  3. Start services:
echo     nssm start %MAIN_SERVICE%
echo     nssm start %MANAGE_SERVICE%
echo.
echo  4. Verify at: https://^<your-domain^>/manage
echo.
echo  See deploy\manage_server.env.example for env var reference.
echo ============================================================
echo.
pause

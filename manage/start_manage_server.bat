@echo off
REM ============================================================
REM  NetSim Astra — Management Server (localhost dev launcher)
REM  Bypasses Keycloak auth. Localhost only.
REM ============================================================

REM Run from the manage\ directory regardless of where it was launched from
cd /d "%~dp0"

REM Write a dev manage_config.json pointing at the parent repo directory
REM (In production this is written by nssm-install.bat)
python -c "import json, pathlib; p=pathlib.Path('manage_config.json'); repo=str(pathlib.Path('.').resolve().parent); p.write_text(json.dumps({'git_branch': 'ShashiKant', 'service_name': '', 'repo_path': repo, 'health_url': 'http://127.0.0.1:8001/'}, indent=2))"

set MANAGE_DEV_BYPASS=1
set MANAGE_PORT=8500
set MANAGE_SECRET=dev-insecure-secret-do-not-use-in-production

echo.
echo  Management server starting at http://localhost:8500/manage
echo  Branch : ShashiKant
echo  Repo   : parent directory of this folder
echo  Auth   : BYPASSED (localhost only)
echo  Service: NSSM calls skipped (service_name is empty)
echo.

python manage_server.py

# NetSim Astra — Management Server Deployment Guide

This guide covers everything needed to deploy and configure the management server.
Complete sections in order. Each section only needs to be done once unless noted.

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Keycloak Configuration](#2-keycloak-configuration) — done once, shared by all servers
3. [Internal Testing Server Deployment](#3-internal-testing-server-deployment)
4. [Customer Server Deployment](#4-customer-server-deployment)
5. [Adding a New Customer Server](#5-adding-a-new-customer-server)
6. [Application Resource Limits](#6-application-resource-limits) — **required on every server**
7. [Verifying a Deployment](#7-verifying-a-deployment)
8. [Troubleshooting](#8-troubleshooting)

---

## 1. Prerequisites

These must be in place on **every server** before running any install script.

### On the server

| Requirement | How to check |
|-------------|-------------|
| Windows Server (any version) | — |
| Python 3.10+ installed | `python --version` |
| NSSM installed and on PATH | `nssm version` |
| Git installed and on PATH | `git --version` |
| nginx running as NSSM service | `sc query nginx` |
| App repo already cloned | Check `C:\app\repo\.git` exists |
| App main service already configured | `sc query netsim-astra` |

### Install NSSM (if not already)

1. Download `nssm-2.24.zip` from https://nssm.cc/download
2. Extract and copy `nssm.exe` (64-bit version) to `C:\Windows\System32\`
3. Verify: open a new CMD and run `nssm version`

### Prepare the manage folder

Copy the `manage\` folder from the repo to `C:\manage\` on the server.
The result must look like this:

```
C:\manage\
  manage_server.py
  templates\manage\dashboard.html
  templates\manage\forbidden.html
  static\manage\manage.css
  static\manage\manage.js
```

`manage_config.json`, `last_good.json`, and `manage_audit.log` are created automatically
— do not create them manually.

---

## 2. Keycloak Configuration

**Done once. Applies to all servers (internal + all customers).**

Log in to the Keycloak admin console at `https://auth.netsim-astra.com/auth/admin/`.

---

### 2.1 Create the `manage-server` client

1. Go to **Clients** → click **Create**
2. Fill in:
   - **Client ID**: `manage-server`
   - **Client Protocol**: `openid-connect`
   - Click **Save**
3. On the settings tab that opens:
   - **Access Type**: `confidential`
   - **Standard Flow Enabled**: `ON`
   - **Direct Access Grants Enabled**: `OFF`
   - **Valid Redirect URIs** — add one line per server (add more later as you add servers):
     ```
     https://<internal-server>/manage/callback
     http://localhost:8500/manage/callback
     ```
   - **Valid Post Logout Redirect URIs**:
     ```
     https://<internal-server>/manage
     http://localhost:8500/manage
     ```
   - **Web Origins**: `+`  (allows all valid redirect URI origins)
   - Click **Save**

4. Go to the **Credentials** tab
   - Copy the **Secret** value — you will need this as `MANAGE_KC_CLIENT_SECRET`

---

### 2.2 Create the `deploy-admin` realm role

> **Keycloak version note**: In newer Keycloak versions (17+) there is no **Roles** tab under
> Realm Settings. Instead, look for **Realm roles** as a direct entry in the left sidebar menu.
> In older Keycloak, it appears under **Realm Settings → Roles**.

1. Go to **Realm roles** (sidebar) or **Realm Settings → Roles** → click **Add Role** / **Create role**
2. Fill in:
   - **Role Name**: `deploy-admin`
   - **Description**: `Access to NetSim Astra management and deployment page`
   - Click **Save**

---

### 2.3 Assign the role to your admin user

1. Go to **Users** → find your admin user → click their username
2. Go to the **Role Mappings** tab
3. Under **Realm Roles** → find `deploy-admin` in the Available Roles list
4. Select it and click **Add selected**
5. Confirm it appears under **Assigned Roles**

---

### 2.4 Verify Keycloak setup

Before deploying to any server, confirm these are all true:

- [ ] `manage-server` client exists with Access Type = confidential
- [ ] Redirect URI for the target server is listed
- [ ] `deploy-admin` realm role exists
- [ ] Admin user has `deploy-admin` assigned under Role Mappings
- [ ] Client secret has been copied somewhere safe

---

## 3. Internal Testing Server Deployment

**Branch: `release-internal`**

---

### 3.1 Add internal server redirect URI to Keycloak

In Keycloak → Clients → `manage-server` → Settings:

Add to **Valid Redirect URIs**:
```
https://<internal-server>/manage/callback
```
Add to **Valid Post Logout Redirect URIs**:
```
https://<internal-server>/manage
```
Click **Save**.

---

### 3.2 Set up Git SSH deploy key

This allows the server to pull from GitHub without a password prompt.
Run these commands **in CMD or PowerShell as Administrator** on the server.

> **Note**: Use the `ssh-keygen` and `ssh-keyscan` that ship with Git for Windows
> (`C:\Program Files\Git\usr\bin\`), not the Windows built-in OpenSSH.
> The built-in version is too old and will show `choose_kex: unsupported KEX method` errors.

```cmd
REM 1. Create the SSH key directory
mkdir C:\apps\manage\.ssh

REM 2. Generate a read-only deploy key (Git's ssh-keygen, not Windows built-in)
"C:\Program Files\Git\usr\bin\ssh-keygen.exe" -t ed25519 -f C:\apps\manage\.ssh\deploy_key -C "netsim-manage-internal" -N ""

REM 3. Display the public key — copy this output
type C:\apps\manage\.ssh\deploy_key.pub
```

Go to **GitHub → repo → Settings → Deploy keys** → click **Add deploy key**:
- **Title**: `netsim-manage-internal`
- **Key**: paste the public key output from step 3
- **Allow write access**: leave **unchecked** (read-only)
- Click **Add key**

Back on the server:

```cmd
REM 4. Pre-populate known_hosts using Git's ssh-keyscan (avoids KEX warnings)
"C:\Program Files\Git\usr\bin\ssh-keyscan.exe" -t rsa,ecdsa,ed25519 github.com >> C:\apps\manage\.ssh\deploy_key_known_hosts

REM 5. Verify the file has actual key lines (not just comments)
type C:\apps\manage\.ssh\deploy_key_known_hosts
```

You should see lines starting with `github.com ssh-rsa`, `github.com ecdsa-sha2-nistp256`,
and `github.com ssh-ed25519`. If the file is empty, re-run step 4.

```cmd
REM 6. Create SSH config so git uses this key and known_hosts automatically
REM    (Create the file in Notepad or paste via echo)
```

Create `C:\apps\manage\.ssh\config` with this content:
```
Host github.com
    IdentityFile C:/apps/manage/.ssh/deploy_key
    UserKnownHostsFile C:/apps/manage/.ssh/deploy_key_known_hosts
    StrictHostKeyChecking yes
    IdentitiesOnly yes
```

> **Important**: `UserKnownHostsFile` must be included — without it SSH ignores your
> custom known_hosts file and may prompt interactively during deploys.

```cmd
REM 7. Test the connection — must succeed with zero prompts
ssh -T -i C:\apps\manage\.ssh\deploy_key ^
    -o UserKnownHostsFile=C:\apps\manage\.ssh\deploy_key_known_hosts ^
    git@github.com
```

Expected response: `Hi <org>! You've successfully authenticated, but GitHub does not provide shell access.`

If you see a password prompt or `Permission denied`, the deploy key was not added to GitHub correctly.

```cmd
REM 8. Switch repo remote to SSH
git -C C:\app\repo remote set-url origin git@github.com:<org>/<repo>.git

REM 9. Test git fetch — must work with zero prompts
set GIT_SSH_COMMAND=ssh -F C:/apps/manage/.ssh/config
git -C C:\app\repo fetch origin
```

If step 9 succeeds silently, the SSH setup is complete.

If the fetch in step 9 prompts for anything or fails, fix it before continuing —
the deploy sequence will hang silently if git requires input.

> **Note**: `GIT_SSH_COMMAND` must also be added to NSSM so the manage **service**
> (running as SYSTEM) uses the same SSH config. See [Section 3.4](#34-set-secret-env-vars-in-nssm).

---

### 3.3 Run the NSSM install script

1. Open **Command Prompt as Administrator**
2. Before running, open `deploy\nssm-install-internal.bat` in a text editor and verify
   the CONFIG section at the top matches your server:
   ```
   REPO_PATH     = C:\app\repo         ← where the git repo is
   PYTHON_EXE    = C:\Python311\python.exe
   MANAGE_DIR    = C:\manage
   MAIN_SERVICE  = netsim-astra
   HEALTH_URL    = http://127.0.0.1:8000/
   ```
3. Run the script:
   ```cmd
   cd C:\path\to\repo\deploy
   nssm-install-internal.bat
   ```
4. The script will:
   - Write `C:\manage\manage_config.json` automatically
   - Install the `netsim-astra-manage` service
   - Set restart-on-failure
   - Print the remaining steps

---

### 3.4 Set secret env vars in NSSM

Run this in an **Admin CMD** (replace placeholder values with real ones):

> **Important**: Run this command from `C:\` (not from inside any folder that contains files).
> CMD line-continuation (`^`) picks up filenames from the current directory and corrupts the
> env var string. If the resulting string looks wrong, `cd C:\` and re-run.

```cmd
cd C:\
nssm set netsim-astra-manage AppEnvironmentExtra ^
    MANAGE_PORT=8500 ^
    MANAGE_KC_CLIENT_ID=manage-server ^
    MANAGE_SECRET=<generate-with-python-secrets-token-hex-32> ^
    MANAGE_KC_CLIENT_SECRET=<from-keycloak-credentials-tab> ^
    GIT_SSH_COMMAND=ssh -i C:/apps/manage/.ssh/deploy_key -o UserKnownHostsFile=C:/apps/manage/.ssh/deploy_key_known_hosts -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes
```

> **GIT_SSH_COMMAND path note**: If `C:/Program Files/Git/...` causes "No such file" errors
> because of spaces, use the 8.3 short path instead:
> `GIT_SSH_COMMAND=C:/PROGRA~1/Git/usr/bin/ssh.exe -i C:/apps/manage/.ssh/deploy_key ...`

To generate a secure `MANAGE_SECRET`:
```cmd
python -c "import secrets; print(secrets.token_hex(32))"
```

Verify the vars were saved:
```cmd
nssm get netsim-astra-manage AppEnvironmentExtra
```

---

### 3.5 Add nginx location block

1. Open your nginx config file (usually `C:\nginx\conf\nginx.conf` or a file in `conf.d\`)
2. Find the `server { }` block for `<internal-server>`
3. If you don't already have a `limit_req_zone` for manage, add this **inside the `http { }` block**
   (outside `server { }`):
   ```nginx
   limit_req_zone $binary_remote_addr zone=manage_limit:1m rate=10r/m;
   ```
4. Paste the contents of `deploy\nginx-manage.conf` **inside the `server { }` block**
5. **Replace `<YOUR_OFFICE_IP>`** with your actual office/VPN IP address
6. Test the config:
   ```cmd
   nginx -t
   ```
7. If the test passes, reload nginx:
   ```cmd
   nssm restart nginx
   ```

---

### 3.6 Start services and verify

```cmd
nssm start netsim-astra
nssm start netsim-astra-manage
```

Check both are running:
```cmd
sc query netsim-astra
sc query netsim-astra-manage
```

Both should show `STATE: 4 RUNNING`.

Set the application resource limits — [Section 6](#6-application-resource-limits) — then open a
browser and go to `https://<internal-server>/manage`.
Run through the verification checklist in [Section 7](#7-verifying-a-deployment).

---

## 4. Customer Server Deployment

**Branch: `release`**

The process is identical to the internal server with two differences:
- Use `nssm-install-customer.bat` instead of `nssm-install-internal.bat`
- Add the customer server's callback URL to Keycloak

---

### 4.1 Add customer server redirect URI to Keycloak

In Keycloak → Clients → `manage-server` → Settings, add:

**Valid Redirect URIs**:
```
https://<customer-name>.netsim-astra.com/manage/callback
```
**Valid Post Logout Redirect URIs**:
```
https://<customer-name>.netsim-astra.com/manage
```
Click **Save**.

---

### 4.2 Set up Git SSH deploy key

Both servers pull from the same GitHub repo, so the **same deploy key can be reused**.
Copy the key files from the internal server to the customer server:

```cmd
REM On the customer server — copy from internal server via RDP or SCP:
mkdir C:\apps\manage\.ssh
REM Copy deploy_key and deploy_key_known_hosts from internal server to this folder
```

Fix permissions on the copied key (same as internal server):
```cmd
icacls C:\apps\manage\.ssh\deploy_key /inheritance:r
icacls C:\apps\manage\.ssh\deploy_key /remove "BUILTIN\Users"
icacls C:\apps\manage\.ssh\deploy_key /remove "Everyone"
icacls C:\apps\manage\.ssh\deploy_key /remove "BUILTIN\Administrators"
icacls C:\apps\manage\.ssh\deploy_key /grant:r "NT AUTHORITY\SYSTEM:(F)"
icacls C:\apps\manage\.ssh\deploy_key /grant:r "Administrator:(F)"
```

No new GitHub deploy key needed — the existing one already grants read access to the repo.

**Switch the repo remote to SSH** (if it was cloned with HTTPS):
```cmd
REM Check current remote URL
git -C C:\app\repo remote get-url origin

REM If it shows https://github.com/... switch to SSH:
git -C C:\app\repo remote set-url origin git@github.com:<org>/<repo>.git

REM Test fetch — must work with zero prompts
set GIT_SSH_COMMAND=ssh -i C:/apps/manage/.ssh/deploy_key -o UserKnownHostsFile=C:/apps/manage/.ssh/deploy_key_known_hosts -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes
git -C C:\app\repo fetch origin
```

> **Why this matters**: HTTPS remotes prompt for credentials. The manage service runs as
> `NT AUTHORITY\SYSTEM` which has no stored GitHub credentials — the git pull will hang
> indefinitely and eventually crash the manage service with no useful error message.

---

### 4.3 Run install, set env vars, configure nginx, start services

Follow steps [3.3](#33-run-the-nssm-install-script) through [3.6](#36-start-services-and-verify)
but use `nssm-install-customer.bat` in step 3.3.

---

## 5. Adding a New Customer Server

When a brand new customer `<new-customer>.netsim-astra.com` needs the management page:

### 5.1 Keycloak — add redirect URIs (2 min)

In Keycloak → Clients → `manage-server` → Settings:

Add to **Valid Redirect URIs**:
```
https://<new-customer>.netsim-astra.com/manage/callback
```
Add to **Valid Post Logout Redirect URIs**:
```
https://<new-customer>.netsim-astra.com/manage
```
Click **Save**. The same `manage-server` client and `deploy-admin` role are reused —
no new Keycloak client needed.

### 5.2 On the new server — full setup

Complete these steps in order:

| Step | Section |
|------|---------|
| Copy `manage\` folder to `C:\manage\` | [Section 1 — Prerequisites](#1-prerequisites) |
| Set up SSH deploy key for new server | [Section 3.2](#32-set-up-git-ssh-deploy-key) |
| Run `nssm-install-customer.bat` as Administrator | [Section 4.3](#43-run-install-set-env-vars-configure-nginx-start-services) |
| Set `MANAGE_SECRET` + `MANAGE_KC_CLIENT_SECRET` in NSSM | [Section 3.4](#34-set-secret-env-vars-in-nssm) |
| Add nginx location block with this server's office IP | [Section 3.5](#35-add-nginx-location-block) |
| Set `MAX_TOTAL_ROWS` on `netsim-astra` | [Section 6](#6-application-resource-limits) |
| Start both services, verify | [Section 3.6](#36-start-services-and-verify) |

> **Note**: Each server gets its own `MANAGE_SECRET` (different random value per server).
> They all share the same `MANAGE_KC_CLIENT_SECRET` (same Keycloak client).

---

## 6. Application Resource Limits

**Required on every server.** Applies to the main app service `netsim-astra`, not the manage
service. Do this before putting a server into use.

### Why this is needed

`MAX_TOTAL_ROWS` is checked as a *CSV size* estimate before a temporal coverage run starts
(`satellite_planner.py`, `estimated_rows = min(approx_points, MAX_GRID_POINTS) * total_steps`).
It is also the only thing that transitively bounds `us.precomputed_timesteps`, which holds the
**full unslimmed grid for every timestep in per-user process memory** — `_slim_grid` runs when a
timestep is served, not when it is stored, so it does not reduce what is retained.

Measured cost of a real 48-field grid point: **~2,700 bytes**. So the limit maps directly to RAM
held by a *single* run:

| `MAX_TOTAL_ROWS` | Retained by one run |
|------------------|---------------------|
| 1,000,000        | ~2.5 GB             |
| 2,000,000        | ~5 GB               |
| 5,000,000        | ~12.6 GB            |
| 100,000,000      | ~251 GB             |

Set too high, a run passes validation and then **exhausts memory mid-computation** — the user
gets a crash instead of the clean *"Estimated CSV too large… Reduce grid size or duration"*
error the check exists to produce.

**Sizing formula:**

```
MAX_TOTAL_ROWS = (RAM budget for the app in bytes) / 2700 / (concurrent runs to support)
```

A 16 GB server allocating ~8 GB to the app and supporting ~3 concurrent runs lands near
1,000,000. **Use 1,000,000 unless you have measured headroom to go higher.**

> The code default in `config_ui.py` is deliberately permissive for developer machines. It is
> **not** a safe production value — set the env var explicitly on every server.

### Apply it

> **Important**: `AppEnvironmentExtra` **replaces** the entire environment block; it does not
> append. Capture the existing value first, or you will silently drop variables the service
> needs and it will fail to start.

```cmd
REM 1. Record what is already set — copy the output
nssm get netsim-astra AppEnvironmentExtra
```

```cmd
REM 2. Re-set it with the existing variables PLUS the new one.
REM    Run from C:\ — see the AppEnvironmentExtra corruption note in Troubleshooting.
cd C:\
nssm set netsim-astra AppEnvironmentExtra ^
    MAX_TOTAL_ROWS=1000000 ^
    <every variable that step 1 printed>
```

If step 1 printed nothing, the single `MAX_TOTAL_ROWS` line is all that is required.

```cmd
REM 3. Restart and confirm the service came back
nssm restart netsim-astra
sc query netsim-astra
```

### Verify the app picked it up

Request a coverage run large enough to trip the guard. The error message reports the live value:

```
Estimated CSV too large (N rows). Max: 1,000,000. Reduce grid size or duration.
```

Seeing `1,000,000` confirms it. A larger number means the service is still running with the old
environment — re-check step 2 and restart again.

### Related limits

`MAX_GRID_POINTS` and `MAX_TIMESTEPS` are set the same way and default in the same file.
`MAX_GRID_POINTS` is not only a ceiling: it also derives the grid step for synthesised
no-satellite timesteps (`target_step_deg = sqrt(area_deg2 / MAX_GRID_POINTS)`), so changing it
alters output geometry, not just the cap.

Only `netsim-astra` reads these. The engine services (`netsim-constellation`, `netsim-radio`)
do not — no need to set them there.

---

## 7. Verifying a Deployment

Run through this checklist after every new server deployment.

### Minimal success criteria (must all pass)

| # | Test | How | Expected |
|---|------|-----|----------|
| 1 | Login | Visit `https://<server>/manage` | Redirects to Keycloak login page |
| 2 | Wrong role | Log in with a user without `deploy-admin` | Shows forbidden.html (403) |
| 3 | Correct role | Log in with deploy-admin user | Dashboard loads, shows branch + commit |
| 4 | Branch correct | Check status card | Shows correct branch (`release` or `release-internal`) |
| 5 | Pull latest | Click **Pull Latest** | Steps: Stop ✓ → Git ✓ → Start ✓ → Health ✓. Green banner. |
| 6 | Last Known Good | After successful pull | LKG panel appears with correct commit |
| 7 | Rollback | Click **Rollback** on previous commit, confirm | Steps complete, app serving old version |
| 8 | Manage stays up | Watch manage page during pull | Page remains responsive throughout |
| 9 | Logout | Click Logout | Session cleared, redirects to Keycloak |

### Additional checks

```cmd
REM Confirm manage_config.json was written correctly
type C:\manage\manage_config.json

REM Confirm last_good.json was created after first successful pull
type C:\manage\last_good.json

REM Check audit log has entries
type C:\manage\manage_audit.log

REM Confirm manage service auto-restarts after crash
taskkill /F /IM python.exe   ← kills manage process
timeout /t 8
sc query netsim-astra-manage ← should show RUNNING again
```

---

## 8. Troubleshooting

### Manage page returns 502 Bad Gateway
The manage Flask service is not running.
```cmd
sc query netsim-astra-manage
nssm start netsim-astra-manage
REM Check logs:
type C:\manage\manage_stderr.log
```

### Manage page returns 403 from nginx (not Flask)
Your IP is not in the nginx allowlist.
```
# In nginx config, your location /manage block:
allow <YOUR_ACTUAL_IP>;
```
Check your current IP, add it, then `nginx -t` and `nssm restart nginx`.

### Login redirects to Keycloak then returns "Authentication error"
- Check `MANAGE_KC_CLIENT_SECRET` is set correctly in NSSM
- Check the callback URL matches exactly what's in Keycloak (no trailing slash difference)
- Check `nssm get netsim-astra-manage AppEnvironmentExtra`

### Dashboard loads but shows "deploy-admin role required" (forbidden.html)
The logged-in user doesn't have the `deploy-admin` realm role in Keycloak.
Go to Keycloak → Users → Role Mappings and assign `deploy-admin`.

### Pull fails at "Git pull" step
```cmd
REM Test git manually with the SSH config
set GIT_SSH_COMMAND=ssh -F C:/apps/manage/.ssh/config
git -C C:\app\repo fetch origin
```
If this prompts for credentials or fails, the SSH key is not set up correctly.
Re-check [Section 3.2](#32-set-up-git-ssh-deploy-key), especially the SSH config file
and known_hosts.

### Pull fails with "dubious ownership" error (optional fix)

Happens when the repo was cloned by `Administrator` but the manage service runs as
`NT AUTHORITY\SYSTEM`. Git refuses to operate in repos owned by a different user.

```cmd
REM Fix — add the repo as a safe directory for all users including SYSTEM
git config --system --add safe.directory C:/Apps/Satellite

REM Verify it was saved
git config --system --list | findstr safe

REM Restart the manage service
nssm restart netsim-astra-manage
```

> **Note**: Use the actual repo path on your server (e.g. `C:/apps/SatellitePlanner`).
> Run as Administrator — no PsExec needed since `--system` applies to all users.

### `ssh-keyscan` shows `choose_kex: unsupported KEX method` warnings
The Windows built-in `ssh-keyscan` is too old. Use Git's bundled version:
```cmd
"C:\Program Files\Git\usr\bin\ssh-keyscan.exe" -t rsa,ecdsa,ed25519 github.com >> C:\apps\manage\.ssh\deploy_key_known_hosts
```
The warnings appear on stderr and do not affect the output file.
Confirm the file has actual key lines with `type C:\apps\manage\.ssh\deploy_key_known_hosts`.

### Pull fails at "Stop service" step
The main app service is stuck.
```cmd
sc query netsim-astra
tasklist | findstr python
taskkill /F /PID <pid>
nssm start netsim-astra
```

### Health check fails after pull
The app started but isn't responding with `"NetSim Astra"` in the body.
- Check if `HEALTH_URL` in `manage_config.json` is correct
- Open `HEALTH_URL` in a browser on the server — does it load the app?
- Check `type C:\app\repo\logs\app_stderr.log` for Python errors

### Stale deploy.lock after crash
If a deploy was interrupted and now all deploys return 409:
```cmd
del C:\manage\deploy.lock
```
The lock is also auto-cleaned on manage service restart (if older than 10 min).

### Pull crashes the manage service with no error in the log

Symptom: clicking "Pull Latest" causes the manage service to crash and restart. The audit log
shows nothing after "Stop service". `manage_stderr.log` may show a Python traceback or be empty.

**Most likely cause**: the repo remote URL is `https://github.com/...` instead of SSH.
The SYSTEM service user has no stored GitHub credentials — git hangs waiting for a password,
then the timeout kills the process.

```cmd
REM Check remote URL
git -C C:\app\repo remote get-url origin

REM Fix — switch to SSH
git -C C:\app\repo remote set-url origin git@github.com:<org>/<repo>.git

REM Verify fetch works manually with SSH
set GIT_SSH_COMMAND=ssh -i C:/apps/manage/.ssh/deploy_key -o UserKnownHostsFile=C:/apps/manage/.ssh/deploy_key_known_hosts -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes
git -C C:\app\repo fetch origin

REM Restart the manage service
nssm restart netsim-astra-manage
```

### SSH key asks for a passphrase

If `ssh -T git@github.com` or a git fetch prompts `Enter passphrase for key`, the deploy key
was generated with a passphrase. Services cannot enter passphrases interactively — regenerate
without one:

```cmd
REM Delete the old key pair
del C:\apps\manage\.ssh\deploy_key
del C:\apps\manage\.ssh\deploy_key.pub

REM Generate a new key with no passphrase (-N "")
"C:\Program Files\Git\usr\bin\ssh-keygen.exe" -t ed25519 -f C:\apps\manage\.ssh\deploy_key -C "netsim-manage" -N ""

REM Display the new public key and add it to GitHub Deploy keys
type C:\apps\manage\.ssh\deploy_key.pub
```

Then re-apply the `icacls` permission commands from Section 3.2 / 4.2 on the new key file.

### Service shows STATE: 4 PAUSED after restart

NSSM sometimes pauses a service instead of running it (especially after a stop/start cycle):

```cmd
sc continue netsim-astra-manage
REM or
nssm start netsim-astra-manage
```

If it keeps pausing, check `manage_stderr.log` for startup errors.

### AppEnvironmentExtra looks corrupted (contains filenames or extra text)

Symptom: `nssm get netsim-astra-manage AppEnvironmentExtra` shows unexpected text like
`DEPLOYMENT.md` mixed into the env var string.

**Cause**: The `nssm set` command was run from a directory containing files. CMD's `^`
line-continuation picks up filenames in the current directory.

**Fix**: Run the `nssm set` command again from `C:\`:
```cmd
cd C:\
nssm set netsim-astra-manage AppEnvironmentExtra ^
    MANAGE_PORT=8500 ^
    MANAGE_KC_CLIENT_ID=manage-server ^
    MANAGE_SECRET=<your-secret> ^
    MANAGE_KC_CLIENT_SECRET=<your-kc-secret> ^
    GIT_SSH_COMMAND=ssh -i C:/apps/manage/.ssh/deploy_key -o UserKnownHostsFile=C:/apps/manage/.ssh/deploy_key_known_hosts -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes
nssm restart netsim-astra-manage
```

### GIT_SSH_COMMAND "No such file or directory" error

Symptom: audit log shows `C:/Program Files/Git/usr/bin/ssh.exe: No such file or directory`.

**Cause**: Spaces in the path break argument parsing when passed through NSSM env vars.

**Fix**: Use the 8.3 short path (no spaces):
```cmd
cd C:\
nssm set netsim-astra-manage AppEnvironmentExtra ^
    ... ^
    GIT_SSH_COMMAND=C:/PROGRA~1/Git/usr/bin/ssh.exe -i C:/apps/manage/.ssh/deploy_key -o UserKnownHostsFile=C:/apps/manage/.ssh/deploy_key_known_hosts -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes
nssm restart netsim-astra-manage
```

> **Do not** try to copy `ssh.exe` to a path without spaces — it depends on DLLs from the
> full Git installation and will fail with missing library errors.

### Health check always fails (http_status: 0 or redirect error)

Symptom: deploy always reaches the Health check step and fails, then auto-rolls back.
The audit log shows `http_status: 0` or a redirect error.

**Cause**: The app redirects unauthenticated requests to Keycloak (`302 Found`). Older
versions of `manage_server.py` followed redirects and then failed trying to reach the
external Keycloak URL.

**Fix**: Update `manage_server.py` to the latest version — it uses a custom `_NoRedirect`
handler that treats HTTP `302` as healthy. Then copy to `C:\manage\` and restart:
```cmd
xcopy /E /Y C:\app\repo\manage\* C:\manage\
nssm restart netsim-astra-manage
```

### Commit log takes 2–3 minutes to load

**Cause**: The `/manage/api/status` endpoint was calling `git fetch origin` on every request.

**Fix**: Already applied in the current `manage_server.py` — git fetch is cached and runs
at most once every 5 minutes. If you see the slow behaviour, update `manage_server.py`:
```cmd
xcopy /E /Y C:\app\repo\manage\* C:\manage\
nssm restart netsim-astra-manage
```

### Dashboard buttons do nothing (no loading spinner, no response)

**Cause**: nginx CSP headers block inline `onclick=` and `style=` attributes. The browser
silently drops the event handlers.

**Fix**: The current version of `manage.js` uses `addEventListener` (CSP-safe). Update:
```cmd
xcopy /E /Y C:\app\repo\manage\* C:\manage\
nssm restart netsim-astra-manage
```

If you have custom nginx CSP headers, ensure `script-src` includes `'self'` and
`style-src` includes `'self'`. Do **not** add `'unsafe-inline'` — it is not needed.

### Wrong branch shown or pull updates wrong branch

**Cause**: `manage_config.json` has the wrong branch name. Branch names are case-sensitive
on GitHub (`Release` ≠ `release`).

Check and fix:
```cmd
type C:\manage\manage_config.json
REM Edit git_branch to match exact GitHub branch name (capital R if "Release")
```

Then restart the manage service:
```cmd
nssm restart netsim-astra-manage
```

Or re-run the install script — it overwrites `manage_config.json` with the correct branch.

### GIT_EXE not found
If git is not on the PATH for Windows services:
```cmd
nssm set netsim-astra-manage AppEnvironmentExtra ^
    ... ^
    GIT_EXE=C:\Program Files\Git\bin\git.exe
nssm restart netsim-astra-manage
```

### Large runs return 504 Gateway Timeout
nginx waits `proxy_read_timeout` for the app to answer and shows a 504 when it runs
out, even though the app keeps working. With no value on the app's `location /` it is
60s. `deploy.ps1` and `ToolConfig/nginx_*.conf` set 300s; servers configured from
`ToolConfig/` before 27 Sep 2026 do not have it.

The **nginx** card on the dashboard shows the current value. When it is below 300s,
**Set app timeout to 300s** fixes it without Remote Desktop:

1. backs up `nginx.conf` as `nginx.conf.bak-<date>-<time>` beside it
2. adds (or raises) `proxy_read_timeout 300s;` in each `location` that proxies to the
   app (the host:port of `health_url`) — nothing else in the file changes
3. runs `nginx -t`, then `nginx -s reload` (no services restart, no connections drop)

If `nginx -t` or the reload fails, the original file is put back and the error is
shown. If the app location cannot be found — for example it lives in an `include`d
file — nothing is changed; set the value by hand, then `nginx -t` and `nginx -s reload`.

nginx is looked for in `C:\nginx`. For another location, add `"nginx_dir"` to
`manage_config.json` (or set `NGINX_DIR` on the manage service). The manage service must
run as LocalSystem (the NSSM default) to write `nginx.conf`.

### manage_server.py was updated (new version from git)
The manage service files live in `C:\manage\` — outside the repo — so they are NOT
updated by a pull. To update the management server itself:

```cmd
REM 1. Copy updated files from repo to C:\manage\
xcopy /E /Y C:\app\repo\manage\* C:\manage\

REM 2. Restart the manage service
nssm restart netsim-astra-manage
```

---

*Last updated: 2026-08-03*

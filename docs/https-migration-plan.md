# HTTPS Migration Plan — School Kiosk

Status: **IMPLEMENTED** (см. `CHANGELOG.md` → Unreleased). Итоговая схема:
HTTPS на порту **8443**, plain-HTTP редиректор (301) на порту **8765**,
эндпоинт `GET /cert.pem`; сертификат генерируется/доверяется установщиком
(в т.ч. при автообновлении). Разделы ниже сохранены как проектная записка.
Scope: migrate **both** the Tauri desktop app and the LAN web version from plain
HTTP to HTTPS using a **single self-signed certificate**, with no user-facing
"choose name/IP" step, no mkcert, and no local CA.

---

## 0. Executive summary

- The app is **one origin**: the FastAPI/uvicorn backend serves both the SPA and
  the API on `0.0.0.0:8765`; the Tauri WebView and LAN browsers both load from
  that same server. The frontend already uses **relative** API paths, so most of
  the frontend needs no change when the origin flips to `https://`.
- HTTPS is therefore **one switch**: make uvicorn serve TLS on port 8765 and make
  the OS/WebView trust the self-signed cert.
- The cert must be generated **at install time on the kiosk** (not at build time)
  so its SAN list can contain the real machine hostname and current LAN IPv4
  addresses without asking the user anything.
- **Both** auto-update and install-from-file run the same **NSIS installer**, and
  both execute `NSIS_HOOK_POSTINSTALL` in
  [`src-tauri/windows/hooks.nsh`](../src-tauri/windows/hooks.nsh:34). Hooking cert
  generation + trust there covers both flows with a single change.

---

## 1. Findings (reconnaissance)

### 1.1 Backend server (FastAPI / uvicorn)

| Item | Location |
|---|---|
| App factory + middleware + SPA/uploads mounts | [`backend/src/main.py:122`](../backend/src/main.py:122), [`_mount_spa()`](../backend/src/main.py:191), [`_mount_uploads()`](../backend/src/main.py:163) |
| CORS (currently wide open) | [`backend/src/main.py:130`](../backend/src/main.py:130) |
| `start()` (console-script entry) | [`backend/src/main.py:229`](../backend/src/main.py:229) |
| `uvicorn.run(...)` in `start()` | [`backend/src/main.py:232`](../backend/src/main.py:232) |
| PyInstaller entry point | [`backend/run_backend.py:17`](../backend/run_backend.py:17) |
| `uvicorn.run(...)` in `run_backend.main()` | [`backend/run_backend.py:18`](../backend/run_backend.py:18) |
| `[project.scripts] app = "src.main:start"` | [`backend/pyproject.toml:131`](../backend/pyproject.toml:131) |
| `uvicorn` dependency | [`backend/pyproject.toml:16`](../backend/pyproject.toml:16) |
| Settings module (`BaseSettings`, `env_prefix="BACKEND_"`) | [`backend/src/core/config.py:96`](../backend/src/core/config.py:96) |
| `server_host` (default `0.0.0.0`) | [`backend/src/core/config.py:109`](../backend/src/core/config.py:109) |
| `server_port` (default `8765`) | [`backend/src/core/config.py:110`](../backend/src/core/config.py:110) |

- The server runs **plain HTTP today**. There is **no TLS anywhere**.
- `uvicorn.run(app, host=..., port=..., reload=...)` is called in two places
  ([`main.py:232`](../backend/src/main.py:232) and
  [`run_backend.py:18`](../backend/run_backend.py:18)). Both accept
  `ssl_certfile=` / `ssl_keyfile=` keyword arguments — this is the only change
  needed to serve TLS.
- The natural place for cert paths is the existing `Settings` class
  ([`config.py:96`](../backend/src/core/config.py:96)): adding
  `ssl_certfile: str | None = None` and `ssl_keyfile: str | None = None` gives
  env vars `BACKEND_SSL_CERTFILE` / `BACKEND_SSL_KEYFILE` for free
  (pydantic-settings `env_prefix`).
- Host/port already flow from the Rust shell via env (`BACKEND_SERVER_HOST`,
  `BACKEND_SERVER_PORT` — see [`process.rs:359`](../src-tauri/src/process.rs:359)),
  so the same mechanism works for the cert paths.
- **Incidental note to verify while editing:** [`config.py:91`](../backend/src/core/config.py:91)
  reads `except OSError, KeyError, tomllib.TOMLDecodeError:`, which is invalid
  Python 3 syntax (should be a tuple `except (OSError, KeyError, ...):`). Confirm
  the real file content before/after touching this module.

### 1.2 Frontend / web version

| Item | Location |
|---|---|
| Vite dev server + proxy | [`frontend/vite.config.ts:25`](../frontend/vite.config.ts:25) |
| Proxy targets `http://localhost:8765` | [`frontend/vite.config.ts:34`](../frontend/vite.config.ts:34), [`frontend/vite.config.ts:38`](../frontend/vite.config.ts:38) |
| Build script | [`frontend/package.json:8`](../frontend/package.json:8) |
| Copies `frontend/dist` → `src-tauri/web/dist` (served by backend) | [`scripts/copy-web.mjs`](../scripts/copy-web.mjs) |
| Frontend base-URL logic | [`frontend/src/config/kioskConfig.ts:85`](../frontend/src/config/kioskConfig.ts:85) |
| Hardcoded backend URL | [`frontend/src/config/kioskConfig.ts:36`](../frontend/src/config/kioskConfig.ts:36) |
| LAN URLs built with `http://` | [`frontend/src/components/LanInfoPanel.tsx:40`](../frontend/src/components/LanInfoPanel.tsx:40) |

- **The built SPA is served by the backend** (FastAPI), not by a separate static
  server or proxy. There is no Nginx/static host in the web deployment. So the
  web version's origin == the backend origin.
- Vite dev server (`:5173`) is HTTP and proxies `/api` + `/uploads` to the
  backend — **dev only**.
- **The frontend uses relative API paths in normal operation.** `getKioskConfig()`
  returns `DEV_API_PREFIX` (`/api/v1`) unless the page is on the deprecated
  `tauri://` protocol ([`kioskConfig.ts:91`](../frontend/src/config/kioskConfig.ts:91)).
  Relative paths inherit the page scheme, so flipping the origin to HTTPS needs
  **no API-base change**.
- The only hardcoded `http://` in `frontend/src`:
  - [`kioskConfig.ts:36`](../frontend/src/config/kioskConfig.ts:36) —
    `BACKEND_BASE_URL = "http://127.0.0.1:8765"` (only used by the legacy
    `tauri://` fallback).
  - [`LanInfoPanel.tsx:40-41`](../frontend/src/components/LanInfoPanel.tsx:40) —
    builds the LAN display URL / QR target as `http://<hostname|ip>:8765`.
- All other services ([`kiosk.ts`](../frontend/src/services/kiosk.ts),
  [`announcements.ts`](../frontend/src/services/announcements.ts),
  [`weather.ts`](../frontend/src/services/weather.ts)) consume `apiBaseUrl`
  (relative) — no change needed.

### 1.3 Tauri desktop app

| Item | Location |
|---|---|
| Window config, `frontendDist`, `devUrl`, CSP | [`src-tauri/tauri.conf.json:14`](../src-tauri/tauri.conf.json:14) |
| `app.security.csp = null` | [`src-tauri/tauri.conf.json:42`](../src-tauri/tauri.conf.json:42) |
| Remote-origin IPC allowlist | [`src-tauri/capabilities/default.json:11`](../src-tauri/capabilities/default.json:11) |
| Backend port / health / frontend URL constants | [`src-tauri/src/lib.rs:20`](../src-tauri/src/lib.rs:20) |
| `HEALTH_URL` | [`src-tauri/src/lib.rs:23`](../src-tauri/src/lib.rs:23) |
| `FRONTEND_URL` (WebView target) | [`src-tauri/src/lib.rs:26`](../src-tauri/src/lib.rs:26) |
| WebView `navigate()` to backend | [`src-tauri/src/lib.rs:76`](../src-tauri/src/lib.rs:76) |
| Dev backend spawn (`poetry run uvicorn`) | [`src-tauri/src/process.rs:291`](../src-tauri/src/process.rs:291) |
| Packaged backend spawn + env | [`src-tauri/src/process.rs:340`](../src-tauri/src/process.rs:340), [`process.rs:356`](../src-tauri/src/process.rs:356) |
| TCP health-check (scheme-agnostic) | [`src-tauri/src/process.rs:412`](../src-tauri/src/process.rs:412) |
| URLPattern regression tests | [`src-tauri/tests/remote_url_pattern.rs:47`](../src-tauri/tests/remote_url_pattern.rs:47) |
| Remote-IPC regression test | [`src-tauri/tests/acl_app_commands.rs:36`](../src-tauri/tests/acl_app_commands.rs:36) |

- In **release**, the WebView does **not** use `tauri://` or bundled static files
  for display; it is navigated to `FRONTEND_URL = http://127.0.0.1:8765/`
  ([`lib.rs:26`](../src-tauri/src/lib.rs:26), [`lib.rs:79`](../src-tauri/src/lib.rs:79)).
  The bundled `frontendDist`/`web/dist` resource is served by the Python backend
  (see [`copy-web.mjs`](../scripts/copy-web.mjs) and
  [`config.py:205`](../backend/src/core/config.py:205)).
- In **dev**, the WebView stays on the Vite `devUrl`
  (`http://localhost:5173`, [`tauri.conf.json:20`](../src-tauri/tauri.conf.json:20))
  and the backend runs plain HTTP.
- Because the WebView loads a **remote** (`http://127.0.0.1:8765`) origin, custom
  IPC commands are only allowed via `capabilities/default.json → remote.urls`
  ([`default.json:11`](../src-tauri/capabilities/default.json:11)). This list is
  **http-only today** and must gain `https://` entries, otherwise the admin
  hotkey panel silently stops working in release (exactly the regression the
  tests in [`remote_url_pattern.rs`](../src-tauri/tests/remote_url_pattern.rs:1)
  were written to catch).
- CSP is `null` (disabled), so no CSP change is required.
- `dangerousUseHttpScheme` is **not** relevant here (it is for serving the app
  over `http` when Tauri would otherwise use a custom protocol; we are moving the
  other way).
- The health check is a raw **TCP connect** ([`process.rs:412`](../src-tauri/src/process.rs:412)),
  which works unchanged over TLS.

### 1.4 Auto-update and install-from-file

| Item | Location |
|---|---|
| Updater plugin + pubkey + quiet install | [`src-tauri/tauri.conf.json:6`](../src-tauri/tauri.conf.json:6) |
| Updater feed URL (GitHub raw, HTTPS) | [`src-tauri/src/updater.rs:91`](../src-tauri/src/updater.rs:91) |
| Check/install loop | [`src-tauri/src/updater.rs:247`](../src-tauri/src/updater.rs:247), [`updater.rs:308`](../src-tauri/src/updater.rs:308) |
| Feed publisher | [`scripts/publish_feed.sh`](../scripts/publish_feed.sh) |
| Signing key generator | [`scripts/gen_update_keys.ps1`](../scripts/gen_update_keys.ps1) |
| IPC permissions for updater status/channel | [`src-tauri/permissions/get-update-status.toml`](../src-tauri/permissions/get-update-status.toml), [`get-update-channel.toml`](../src-tauri/permissions/get-update-channel.toml) |
| Windows installer format | **NSIS** — [`tauri.conf.json:48`](../src-tauri/tauri.conf.json:48) |
| Install-time hook | [`src-tauri/windows/hooks.nsh:34`](../src-tauri/windows/hooks.nsh:34) |

- Windows installer format is **NSIS** (`bundle.targets: ["nsis"]`,
  [`tauri.conf.json:48`](../src-tauri/tauri.conf.json:48)), per-user install
  (`installMode: currentUser`, [`tauri.conf.json:62`](../src-tauri/tauri.conf.json:62)),
  so **no admin/UAC**.
- Auto-update downloads and runs the NSIS installer in quiet mode
  ([`tauri.conf.json:9`](../src-tauri/tauri.conf.json:9), `installMode: "quiet"`).
- Install-from-file is the same NSIS `.exe` run manually.
- **Both flows execute the same NSIS `NSIS_HOOK_POSTINSTALL` macro**
  ([`hooks.nsh:34`](../src-tauri/windows/hooks.nsh:34)). This macro already
  writes `settings.json` ([`hooks.nsh:116`](../src-tauri/windows/hooks.nsh:116))
  and adds a firewall rule with `nsExec::Exec` ([`hooks.nsh:131`](../src-tauri/windows/hooks.nsh:131)).
  → **This is the single correct hook for cert import for BOTH flows.**
- `get-update-status.toml` / `get-update-channel.toml` are just IPC command
  allowlists — unrelated to TLS; **no change needed**.

### 1.5 Existing certificate / TLS / trust handling

- **None.** A repo-wide search for `certutil`, `openssl`, `.pfx`, `.cer`, `.pem`,
  `ssl_certfile`, `ssl_keyfile`, `self-signed`, `Trusted Root` found only:
  - transitive lockfile noise: `openssl-probe` / `rustls-pki-types` in
    [`src-tauri/Cargo.lock`](../src-tauri/Cargo.lock:2514) and an optional
    `pyopenssl` extra in [`backend/poetry.lock`](../backend/poetry.lock:2412).
  - No code uses any of it.
- This is a **greenfield** TLS integration.

### 1.6 Setup / install scripts

| Script | Purpose | Relevance |
|---|---|---|
| [`scripts/setup.bat`](../scripts/setup.bat) | dev environment bootstrap (Rust/MSVC/Tauri CLI/npm/poetry) | good place to add a dev cert-gen step (optional) |
| [`scripts/dev.bat`](../scripts/dev.bat) | `cargo tauri dev` | dev stays HTTP by default |
| [`scripts/kill-backend.ps1`](../scripts/kill-backend.ps1) | stop this build's backend | no change |
| [`src-tauri/windows/hooks.nsh`](../src-tauri/windows/hooks.nsh) | NSIS install hooks | **primary cert-install hook** |
| [`Makefile`](../Makefile) | build orchestration | `build-backend` / `build` unchanged (maybe add a `cert` target) |

### 1.7 Deployment targets and hostnames (SAN requirements)

| Hostname / address | Source |
|---|---|
| `127.0.0.1`, `localhost`, `::1` | loopback; used by the Tauri WebView and dev |
| machine hostname | [`backend/src/apps/system/routes.py:56`](../backend/src/apps/system/routes.py:56) (`socket.gethostname()`) |
| LAN IPv4 addresses (dynamic, DHCP) | [`routes.py:59`](../backend/src/apps/system/routes.py:59) (`socket.gethostbyname_ex`) |
| `0.0.0.0` bind (all interfaces) | [`process.rs:359`](../src-tauri/src/process.rs:359) |
| `<hostname>.local` (mDNS) | documented in [`docs/INSTALLATION.md:204`](../docs/INSTALLATION.md:204) |

- The LAN panel/QR shows `http://<hostname>:8765` and `http://<ip>:8765`
  ([`LanInfoPanel.tsx:40`](../frontend/src/components/LanInfoPanel.tsx:40),
  [`docs/INSTALLATION.md:185`](../docs/INSTALLATION.md:185),
  [`docs/ADMIN.md:18`](../docs/ADMIN.md:18)).
- Because the IP is dynamic, the cert must carry the **hostname** (stable) and,
  best-effort, the **current IPs** captured at generation time.
- Loopback IPs must be excluded from the "LAN" list (already done in
  [`routes.py:60`](../backend/src/apps/system/routes.py:60)) but **included** in
  the cert SAN.

---

## 2. Recommended minimal design

### 2.1 Certificate strategy

A **single self-signed certificate** generated **once at install time on the
kiosk**, with a fixed, auto-detected SAN list — no prompts:

```
subjectAltName =
  DNS:localhost
  IP:127.0.0.1
  IP:::1
  DNS:<COMPUTERNAME>
  DNS:<COMPUTERNAME>.local
  IP:<each non-loopback LAN IPv4 detected at install time>
```

- 10-year validity, RSA 2048 (or EC P-256), generated by `openssl`.
- Idempotent: if `cert.pem`/`key.pem` already exist and are valid, reuse them;
  otherwise (re)generate.
- Stored at `%APPDATA%\com.schoolkiosk.app\https\cert.pem` and `key.pem`
  (the Tauri app data dir; the installer already writes
  `%APPDATA%\com.schoolkiosk.app\settings.json` at
  [`hooks.nsh:116`](../src-tauri/windows/hooks.nsh:116), confirming this base).

### 2.2 Generation and OS trust (Windows-friendly)

1. **Generate** with `openssl` (single command, produces PEM directly):
   ```
   openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
     -keyout key.pem -out cert.pem \
     -subj "/CN=School Kiosk" \
     -addext "subjectAltName=DNS:localhost,IP:127.0.0.1,IP:::1,DNS:<host>,DNS:<host>.local,IP:<lan-ip>" \
     -addext "basicConstraints=critical,CA:TRUE" \
     -addext "keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign" \
     -addext "extendedKeyUsage=serverAuth"
   ```
   `openssl` is required on the kiosk at install time. Options (pick one):
   - bundle a static `openssl.exe` as an installer resource (recommended), or
   - rely on it being on `PATH` (Git for Windows / chocolatey).
   *(See §7 for the "generate via bundled Python `cryptography`" alternative that
   removes the external binary.)*

2. **Trust for the current user** (no admin needed, because the install is
   per-user):
   ```
   certutil -user -addstore Root "%APPDATA%\com.schoolkiosk.app\https\cert.pem"
   ```
   WebView2/Chromium reads the `CurrentUser\Root` store, so the WebView and any
   browser running as the kiosk user will trust it.

3. **Backend consumes** the PEM via uvicorn `ssl_certfile` / `ssl_keyfile`.

### 2.3 Wiring

- **Backend**: add `ssl_certfile` / `ssl_keyfile` settings
  ([`config.py:96`](../backend/src/core/config.py:96)) and pass them to both
  `uvicorn.run` call sites ([`main.py:232`](../backend/src/main.py:232),
  [`run_backend.py:18`](../backend/run_backend.py:18)). TLS is enabled **iff**
  both paths are set → dev stays HTTP automatically.
- **Rust shell**: when spawning the packaged backend
  ([`process.rs:356`](../src-tauri/src/process.rs:356)), set
  `BACKEND_SSL_CERTFILE` / `BACKEND_SSL_KEYFILE` to the app-data `https/*.pem`
  paths. Change `HEALTH_URL`/`FRONTEND_URL`
  ([`lib.rs:23`](../src-tauri/src/lib.rs:23), [`lib.rs:26`](../src-tauri/src/lib.rs:26))
  to `https://127.0.0.1:8765/`.
- **Capabilities**: add `https://127.0.0.1:*`, `https://localhost:*`,
  `https://127.0.0.1`, `https://localhost` to
  [`default.json:11`](../src-tauri/capabilities/default.json:11).
- **Frontend**: only [`LanInfoPanel.tsx:40`](../frontend/src/components/LanInfoPanel.tsx:40)
  needs the scheme change (use `https://`, ideally derived from
  `window.location.protocol`). Relative API paths need no change.
- **Installer/updater**: extend [`hooks.nsh`](../src-tauri/windows/hooks.nsh:34)
  `NSIS_HOOK_POSTINSTALL` to run the cert script; bundle the script (and
  `openssl.exe` if bundled) via `bundle.resources`
  ([`tauri.conf.json:52`](../src-tauri/tauri.conf.json:52)).

### 2.4 Flow diagram

```mermaid
flowchart TD
  A[NSIS installer or auto-update] --> B[POSTINSTALL runs install-cert.ps1]
  B --> C[Detect hostname and non-loopback LAN IPv4]
  C --> D[openssl writes cert.pem and key.pem with SANs]
  D --> E[certutil -user -addstore Root cert.pem]
  E --> F[Cert trusted for CurrentUser and WebView2]
  F --> G[Tauri shell starts python-backend with BACKEND_SSL_CERTFILE]
  G --> H[uvicorn serves HTTPS on port 8765]
  H --> I[WebView navigates to https://127.0.0.1:8765]
  H --> J[LAN browser opens https://hostname:8765]
```

---

## 3. File-by-file change list

### Backend
- [`backend/src/core/config.py`](../backend/src/core/config.py:96) — add
  `ssl_certfile: str | None = None`, `ssl_keyfile: str | None = None` to
  `Settings` (env `BACKEND_SSL_CERTFILE` / `BACKEND_SSL_KEYFILE`). Optional
  helper property `tls_enabled`.
- [`backend/src/main.py`](../backend/src/main.py:229) — in `start()`, pass
  `ssl_certfile=settings.ssl_certfile, ssl_keyfile=settings.ssl_keyfile` to
  `uvicorn.run` when set.
- [`backend/run_backend.py`](../backend/run_backend.py:17) — same in `main()`
  (this is the production path).
- *(optional)* [`backend/src/apps/system/routes.py`](../backend/src/apps/system/routes.py:48)
  — leave as-is; the frontend decides the scheme.

### Frontend
- [`frontend/src/config/kioskConfig.ts`](../frontend/src/config/kioskConfig.ts:36)
  — update the legacy fallback `BACKEND_BASE_URL` to `https://127.0.0.1:8765`
  (or remove the `tauri://` fallback entirely). Relative path stays default.
- [`frontend/src/components/LanInfoPanel.tsx`](../frontend/src/components/LanInfoPanel.tsx:40)
  — build `https://<hostname|ip>:<port>`; prefer
  `${window.location.protocol}//...` so it follows the actual origin.
- *(optional)* [`frontend/vite.config.ts`](../frontend/vite.config.ts:33) — keep
  dev proxy on `http://localhost:8765` (dev stays HTTP).

### Tauri / Rust
- [`src-tauri/src/lib.rs`](../src-tauri/src/lib.rs:23) — `HEALTH_URL` and
  `FRONTEND_URL` → `https://127.0.0.1:8765/`.
- [`src-tauri/src/process.rs`](../src-tauri/src/process.rs:356) — set
  `BACKEND_SSL_CERTFILE` / `BACKEND_SSL_KEYFILE` in `spawn_packaged_backend`
  (only when the files exist). Dev spawn ([`process.rs:291`](../src-tauri/src/process.rs:291))
  stays HTTP.
- [`src-tauri/capabilities/default.json`](../src-tauri/capabilities/default.json:11)
  — add `https://127.0.0.1`, `https://localhost`, `https://127.0.0.1:*`,
  `https://localhost:*` to `remote.urls`.
- [`src-tauri/tauri.conf.json`](../src-tauri/tauri.conf.json:52) — add the cert
  script (and bundled `openssl.exe`, if used) to `bundle.resources`. No `csp`
  change (`null`).
- [`src-tauri/tests/remote_url_pattern.rs`](../src-tauri/tests/remote_url_pattern.rs:47)
  — add https-pattern cases (keep http cases if dual-serving).
- [`src-tauri/tests/acl_app_commands.rs`](../src-tauri/tests/acl_app_commands.rs:36)
  — update `REMOTE_ORIGIN` to `https://127.0.0.1:8765/` (or add a second case).

### Installer / scripts
- [`src-tauri/windows/hooks.nsh`](../src-tauri/windows/hooks.nsh:34) — call the
  cert install script from `NSIS_HOOK_POSTINSTALL` (after the settings write,
  before/after the firewall rule).
- **New** `src-tauri/windows/install-cert.ps1` (or `scripts/https/install-cert.ps1`)
  — detect SANs, generate PEM with `openssl`, `certutil -user -addstore Root`,
  idempotent.
- *(optional)* [`scripts/setup.bat`](../scripts/setup.bat) — generate a dev cert
  for optional local HTTPS testing.
- *(optional)* [`Makefile`](../Makefile) — add a `cert` / `dev-cert` target.

### Docs
- [`docs/INSTALLATION.md`](../docs/INSTALLATION.md:185) — LAN URLs →
  `https://...`; add a "trust the cert on other devices" note.
- [`docs/ADMIN.md`](../docs/ADMIN.md:18) — `https://<IP>:8765` (also lines ~167,
  ~172 for the `curl` examples).
- [`README.md`](../README.md) / [`docs/DEVELOPMENT.md`](../docs/DEVELOPMENT.md) —
  brief HTTPS notes.

### CI
- [`.github/workflows/release-build.yml`](../.github/workflows/release-build.yml:110)
  — no functional change if the script/openssl are added via
  `bundle.resources`; verify the resources exist in the runner.

---

## 4. Ordered implementation subtasks

Each subtask is scoped to be delegated to a Code-mode task.

1. **Backend TLS switch.** Add `ssl_certfile`/`ssl_keyfile` to `Settings`
   ([`config.py`](../backend/src/core/config.py:96)) and pass them to both
   `uvicorn.run` calls ([`main.py`](../backend/src/main.py:232),
   [`run_backend.py`](../backend/run_backend.py:18)). No behavior change when
   unset. Add a unit test asserting TLS is off by default.
2. **Cert generator + trust script.** Create `install-cert.ps1`: compute SANs
   (hostname, `<hostname>.local`, non-loopback IPv4), run `openssl req -x509`,
   `certutil -user -addstore Root`, idempotent. Add a manual invocation path for
   testing.
3. **Installer hook.** Extend
   [`hooks.nsh`](../src-tauri/windows/hooks.nsh:34) `NSIS_HOOK_POSTINSTALL` to
   invoke `install-cert.ps1` via `nsExec::Exec`; add the script (+ bundled
   `openssl.exe`) to `bundle.resources`
   ([`tauri.conf.json:52`](../src-tauri/tauri.conf.json:52)).
4. **Rust shell wiring.** Point `HEALTH_URL`/`FRONTEND_URL` to `https`
   ([`lib.rs`](../src-tauri/src/lib.rs:23)) and pass cert/key env vars in
   `spawn_packaged_backend` ([`process.rs`](../src-tauri/src/process.rs:356)).
5. **Capabilities + Rust tests.** Add `https://` remote URLs
   ([`default.json`](../src-tauri/capabilities/default.json:11)) and update/extend
   [`remote_url_pattern.rs`](../src-tauri/tests/remote_url_pattern.rs:47) and
   [`acl_app_commands.rs`](../src-tauri/tests/acl_app_commands.rs:36).
6. **Frontend scheme.** Update [`LanInfoPanel.tsx`](../frontend/src/components/LanInfoPanel.tsx:40)
   and the legacy fallback in
   [`kioskConfig.ts`](../frontend/src/config/kioskConfig.ts:36).
7. **Docs.** Update INSTALLATION/ADMIN/README URLs and add cert-trust guidance.
8. **CI + release verification.** Confirm the release build bundles the script
   and openssl; extend [`release-smoke.yml`](../.github/workflows/release-smoke.yml:103)
   (optional) to assert the cert files/script are present in the installed tree.

---

## 5. Risks and backward-compatibility

- **Old HTTP bookmarks / clients break.** After the switch the server no longer
  answers plain HTTP on 8765, so `http://<host>:8765` links and old LAN
  bookmarks fail. Mitigation options: (a) accept it (documented), or (b)
  dual-serve — run a second plain-HTTP listener (different port) or a tiny
  HTTP→HTTPS redirect. Requirement leans "simple", so recommend (a) with docs.
- **Cross-version update skew.** The desktop app and its bundled
  `python-backend.exe` update **together** in one installer, so there is no
  long-lived old-client/new-server skew. The only transition window is the update
  itself; both old and new shells talk to their own bundled backend.
- **LAN devices get a cert warning.** Phones/laptops that open
  `https://<hostname>:8765` will not trust the self-signed cert until it is
  installed there too. This is unavoidable without mkcert/a CA. Consider serving
  the public cert for download (e.g. `GET /cert.pem`) so LAN users can install it.
- **Mixed content.** Everything is same-origin HTTPS (SPA + API on one server),
  so no mixed-content blocking. Risk only appears if any absolute `http://`
  remains in frontend code — currently only the two spots in §1.2.
- **SAN/key stability on auto-update.** If the generator regenerates on every
  update, the trusted cert changes each time. Make the script **idempotent**
  (reuse existing PEM) and re-run `certutil -addstore` to be safe.
- **`openssl` availability on the kiosk.** If not bundled, generation fails on a
  clean machine. Bundling a static `openssl.exe` is the robust choice.
- **Per-user trust scope.** `certutil -user` trusts only the installing user. If
  the app is ever changed to all-users install, this must move to the machine
  store (and then admin/UAC is required).
- **IPv6 `::1` / IP SAN correctness.** Ensure the SAN uses `IP:::1` (OpenSSL
  syntax) and that Chromium accepts the self-signed leaf as a trust anchor
  (verify manually in WebView2 and Edge).
- **Data-dir base mismatch to confirm.** [`config.py:44`](../backend/src/core/config.py:44)
  falls back to `%LOCALAPPDATA%\SchoolKiosk`, while
  [`hooks.nsh:116`](../src-tauri/windows/hooks.nsh:116) uses
  `%APPDATA%\com.schoolkiosk.app`. Confirm the Rust `app_data_dir()` base and
  keep the cert path consistent with it.

---

## 6. Suggestions to do it better / simpler

- **Prefer generating the cert in the Rust shell on first run** instead of the
  NSIS hook if you want to avoid NSIS/PowerShell scripting: the shell already
  knows `app_data_dir()`, and both install-from-file and auto-update end with a
  launch of the new shell. (The NSIS hook is closer to the literal "install
  script" requirement; the shell approach is less install-time plumbing.)
- **Avoid the external `openssl` binary** by adding `cryptography` to the backend
  and exposing `python-backend.exe --gen-cert <dir>`: the Python runtime is
  already bundled, so no extra binary ships. Trade-off: one new Python dep.
- **Derive the LAN URL scheme from `window.location.protocol`** in
  [`LanInfoPanel.tsx`](../frontend/src/components/LanInfoPanel.tsx:40) so the
  panel is correct whether served over HTTP (dev) or HTTPS (prod).
- **Expose the public cert** at `GET /cert.pem` (served by the backend) so LAN
  devices have a one-click download for trust installation.
- **Consider EC (P-256)** instead of RSA 2048 for a smaller/faster cert (optional).
- **Keep the port 8765** for both HTTP and HTTPS to minimize changes to the
  firewall rule ([`hooks.nsh:131`](../src-tauri/windows/hooks.nsh:131)),
  capabilities, and docs.
- **Add a startup guard in the Rust shell**: if the cert files are missing (e.g.
  the hook didn't run), regenerate/trust before navigating — a cheap safety net.

---

## 7. Open questions

1. Is bundling a static `openssl.exe` acceptable, or should cert generation use
   the bundled Python (`cryptography`) to avoid a second binary?
2. Do we keep a plain-HTTP listener for backward compatibility, or drop HTTP
   entirely (documented breakage for old links)?
3. Confirm the exact Tauri `app_data_dir()` base on Windows (Roaming `%APPDATA%`
   vs `%LOCALAPPDATA%`) to fix the cert storage path.
4. Should the cert also be distributed to LAN clients automatically (e.g. a
   download endpoint), or is a browser warning acceptable for LAN viewers?
5. Should **dev** also run HTTPS (for parity), or stay HTTP?
6. Is regenerating the cert on every auto-update acceptable, or should it be
   strictly generate-once-and-reuse?

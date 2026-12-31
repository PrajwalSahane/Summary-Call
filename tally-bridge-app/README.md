# GodValley Tally Bridge (local agent)

Small HTTP service that runs **on the same Windows PC as TallyPrime / Tally.ERP 9**. Your **browser** (with the GodValley web app open) sends voucher XML here; this app forwards it to **Tally’s XML interface** (default `http://127.0.0.1:9000`).

## Why this exists

- The hosted **website cannot** reach `127.0.0.1:9000` on the user’s machine.
- Flow: **Web app (browser) → this bridge (localhost) → Tally :9000**  
  Tally must be running with **Enable HTTP** (typical port **9000**).

## End users — Windows installer

1. Run **`PVS-Tally-Bridge-Setup.exe`** (from your IT team or `dist\installer\` after a dev build).
2. After install, find **GodValley Tally Bridge** in the Start menu. The app runs in the **system tray** (near the clock).
3. Right-click the tray icon:
   - **Show window** — bridge status, Tally connection, URL
   - **Start / Stop bridge**
   - **Settings** — Tally URL, bridge port, optional token, default company hint
   - **Quit**
4. The bridge starts automatically when the app opens (change in Settings).
5. Optional: enable **Start on Windows login** in Settings (or during install).

Settings are stored in `%LOCALAPPDATA%\PVS-Tally-Bridge\settings.json`.

**Tally:** keep Tally running with **Enable HTTP** (port **9000**). The bridge listens on **`http://127.0.0.1:17412`** by default.

## Developers — run from source

### Console bridge only (unchanged)

```powershell
cd tally-bridge-app
python -m venv .venv
.\.venv\Scripts\activate
pip install --require-hashes -r requirements.txt
python bridge_server.py
```

### Tray app (same API, system tray UI)

```powershell
pip install --require-hashes -r requirements.txt
python tray_app.py
```

### Build `.exe` and installer

Prerequisites: uv 0.12.5 (installs pinned Python 3.13.15), optional [Inno Setup 6](https://jrsoftware.org/isinfo.php) for the setup wizard.

```powershell
cd tally-bridge-app
.\build.ps1              # PyInstaller → dist\PVS-Tally-Bridge\PVS-Tally-Bridge.exe
.\build.ps1 -Installer   # Also builds dist\installer\PVS-Tally-Bridge-Setup.exe
```

Outputs:

| Path | Purpose |
|------|---------|
| `dist\PVS-Tally-Bridge\PVS-Tally-Bridge.exe` | Portable folder build (ship whole folder or use installer) |
| `dist\installer\PVS-Tally-Bridge-Setup.exe` | End-user Windows installer |

Defaults:

- Bridge listens on **`http://127.0.0.1:17412`**
- Tally target **`http://127.0.0.1:9000`**

Override with environment variables (or tray **Settings**):

| Variable | Meaning |
|----------|---------|
| `TALLY_BRIDGE_HOST` | Bind address (default `127.0.0.1`) |
| `TALLY_BRIDGE_PORT` | Bridge port (default `17412`) |
| `TALLY_SERVER_URL` | Tally HTTP URL (default `http://127.0.0.1:9000`) |
| `TALLY_BRIDGE_TOKEN` | If set, clients must send `Authorization: Bearer <token>` or `X-Tally-Bridge-Token: <token>` on `/tally/*` routes |
| `TALLY_BRIDGE_ALLOW_ORIGINS` | Comma-separated browser origins. Defaults to `https://godvalley.ai,https://www.godvalley.ai`. Set `http://localhost:5173,http://127.0.0.1:5173` for local Vite development. |
| `TALLY_DEFAULT_COMPANY` | Optional hint stored by the tray app (web app still uses Review → Bridge) |

In the GodValley **Review → Bridge** dialog, set **default counterparty** and **default bank** ledger names to match ledgers that **already exist** in the open Tally company (TallyPrime often ships **Miscellaneous Expenses** plural, not “Miscellaneous Expense”).

## Health check

- `GET http://127.0.0.1:17412/health` — bridge is up  
- `POST http://127.0.0.1:17412/tally/ping` — optional JSON `{"tally_url":"http://127.0.0.1:9000"}` — forwards a tiny request to Tally

## Dummy XML probe (recommended after install)

Static envelopes live in `fixtures/dummy_*.xml`. A probe script POSTs each file through the bridge with several dates until Tally reports success (`CREATED` ≥ 1):

```powershell
cd tally-bridge-app
.\.venv\Scripts\python.exe .\probe_tally_until_ok.py
.\.venv\Scripts\python.exe .\probe_tally_until_ok.py --company "Exact company name from Gateway"
```

On success it writes `PROBE_LAST_RESULT.txt` in this folder. By default the probe targets company **Test** (`SVCURRENTCOMPANY`); use `--open-only` for no company tag, or `--company "Other Name"` to match Gateway.

If **today’s** date fails but **month-start** works, the issue is almost always **Alt+F2 current period** (or **Books beginning from**) not covering that calendar day — not bad XML (Tally often still says *Voucher date is missing*).

The GodValley web app also defaults **Tally company name** to **Test** until you change it under Review → Bridge (clear the field and save to post only into the book already open in Tally).

## XML envelope (vouchers)

The web app builds voucher XML per **TallyHelp — Case Study I (XML Request and Response Formats)**:

- `HEADER`: `VERSION` = `1`, `TALLYREQUEST` = **`Import`** (not `Import Data`), `TYPE` = `Data`, `ID` = `Vouchers`
- `BODY`: `DESC` then `DATA` → `TALLYMESSAGE` → `VOUCHER`…  
  **TallyPrime 7+:** do not send `<STATICVARIABLES></STATICVARIABLES>` with no children — Tally may return `Could not find Company ''`. The GodValley web app fills `STATICVARIABLES` with **`SVCURRENTCOMPANY`** (when set), **`SVFROMDATE`** / **`SVTODATE`** in **D-MMM-YYYY** (from statement + row dates), and voucher `<DATE>` as **yyyymmdd** — the on-screen Alt+F2 range alone does not always apply to HTTP import.

Older `IMPORTDATA` / `REQUESTDESC` samples can fail to set `SVCurrentCompany` in TallyPrime.

## Import vouchers

`POST /tally/import` with JSON:

```json
{
  "xml": "<?xml version=\"1.0\"?> ... full Tally import envelope ...",
  "tally_url": "http://127.0.0.1:9000"
}
```

`tally_url` is optional if it matches `TALLY_SERVER_URL`.

Response JSON includes `ok`, HTTP status from Tally, and a longer preview (up to 8000 chars) of Tally’s response for debugging.

The GodValley web app may send **two** imports in sequence when auto-create ledgers is on: first **LEDGER** masters only, then **VOUCHER**s only (some Tally builds mis-handle a single mixed envelope). **SVFROMDATE/SVTODATE** in XML are **off** by default; enable in Review → Bridge only if needed.

## Browser note

Chrome may prompt for **local network access** when a **public HTTPS** site calls `http://127.0.0.1:17412`. Allow it for your domain. If your GodValley UI is served over **plain HTTP** during dev (`localhost`), calls to the bridge usually work without extra prompts.

### Reproducible dependency updates

The workspace `uv.lock` is authoritative. After reviewing a stable update, regenerate
`requirements.txt` from the repository root:

```sh
uv export --project tally-bridge-app --locked --group build --no-dev --no-emit-workspace --format requirements-txt --output-file tally-bridge-app/requirements.txt
```

`build.ps1` syncs these exact hashes into `.venv-build` and stops on every failed
build command. CI compiles the Windows executable; it does not exercise a real
Tally company. Keep the executable private until the sandbox posting checklist
in `Docs/RELEASE_HARDENING.md` has passed.

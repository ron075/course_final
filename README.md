# LabManager

LabManager is a PySide6 desktop application for organizing laboratory reagents,
mixtures, protocols, inventory, and journal entries. On launch, choose **Online**
to connect to an existing server, **Offline** to open the local workspace, or
**Server** to create/load a server configuration and run a hosted workspace.

## Run

```powershell
cd application
python -m lab_manager.app
```

On the first launch from the system Python, LabManager creates `.venv` in the
repository root, checks the requirements, installs them if needed, and relaunches
inside that environment. Keep using the same launch command afterward. The
installed `lab-manager` command follows the same startup path.

On Linux, Qt WebEngine uses Qt Quick's software backend, disables Chromium GPU
acceleration, and uses software video decoding to avoid graphics-driver issues
when rendering chat embeds. This may use more CPU.

To bypass the project virtual environment for one launch, add `--skip-venv`:

```powershell
python -m lab_manager.app --skip-venv
```

If using the installed command, use `lab-manager --skip-venv`.

This uses the current Python interpreter; missing dependencies are still
installed there. The first automatic setup requires internet access.

## Try the demo server

The repository includes a ready-to-run, localhost-only server with demo
accounts, chats and messages (including voice), invitations, rule sets,
reagents, mixtures, protocols, inventory, journal entries, and logs. See the
[Demo guide](DEMO_GUIDE.md) for startup instructions, sample accounts, and how
to create a fresh copy. The demo credentials are intentionally simple and must
only be used on localhost.

## Project layout

- `application/` contains the Python package, install metadata, dependencies,
  and the preserved offline workspace database.
- `demo_server/` contains the reproducible online demo, a loadable offline
  sample database, config, and seeder.
- `project_files/` contains the test suite, manual test plan, and a preserved
  copy of the previous demo server.

The single `application/requirements.txt` contains desktop and server
dependencies. Automatic startup setup uses it together with
`application/pyproject.toml` and only reinstalls when either file changes.
To install dependencies manually or use a custom environment, run
`python -m pip install -r application/requirements.txt`.

Offline lab data is stored in `application/lab_manager.sqlite3` for the
preserved workspace when the app is launched from `application/`; new
workspaces use the current working directory.
Client-only preferences, including theme and fullscreen, are stored
on that PC in `~/.labmanager/client-settings.json`. Theme and fullscreen
preferences are shared between workspaces on the same PC; inventory
notification settings remain with their lab workspace. An older
`~/.labmanager/theme.json` is migrated automatically.

## Local and hosted use

**Offline** opens the local database without an account or internet connection.
**Online** asks for a server address, username, and password. **Server** offers **Create server** and **Load config…** on the first menu.
Creating opens editable settings; loading opens the same setup screen with the
saved configuration fields filled in and read-only. Neither screen asks for
account credentials; **Continue to sign in** opens the login screen with blank
username and password fields. If a selected local server is stopped, LabManager
verifies the entered credentials against its account database before starting
it. If the server is already running, it connects without starting another
instance. The first start creates the manager account from the credentials
entered at sign-in. Passwords are never written to the configuration.
LabManager windows use an application icon, and each running embedded server
adds a tray icon with its address and open/shutdown actions.
Account and lab databases are kept separately in the selected folder. Use the
server screen to start the service and connect to it as manager. The Offline
workspace can return to the mode chooser with **Back to options**; the hosted
workspace uses **Log out**, and **Shut down server** stops the local service and
returns to the chooser.
The **Logs** tab groups activity by type and includes a live list of online
sessions. An account can have only one active session at a time.

Local desktop use does not require an account. Deleting an item archives it;
dependent records and historical snapshots are kept. Use **Archived** in the
sidebar to restore records.

The optional hosted API keeps authentication data separate from lab records:

- Authentication database: `%USERPROFILE%\.labmanager\auth.sqlite3`
- Hosted lab database: `%USERPROFILE%\.labmanager\lab.sqlite3`

Install the application (including server components) and create the initial
manager account:

```powershell
python -m pip install -e .\application
cd application
python -m lab_manager.server create-manager --username manager
```

From the same `application/` folder, run the API on a loopback address for
local testing:

```powershell
python -m lab_manager.server run --host 127.0.0.1 --port 8000
```

For a network-facing deployment, from `application/` provide a TLS certificate
and private key:

```powershell
python -m lab_manager.server run --host 0.0.0.0 --port 8000 `
  --ssl-certfile C:\path\to\fullchain.pem --ssl-keyfile C:\path\to\privkey.pem
```

On a desktop client, install the application from the repository root and run
the installed command from `application/` so the offline workspace database is
the preserved one:

```powershell
python -m pip install -e .\application
cd application
lab-manager
```

The hosted client stores its bearer token only in memory and lets users browse,
create, update, and archive lab records. Each account has an **Account** view
showing its role, sign-in details, and permissions; passwords can be changed,
but usernames cannot. Users can read, create, edit, and archive lab records.
Managers can do the same, and additionally create accounts, assign user or
manager roles, enable/disable accounts, review activity tracking, change
workspace settings, and restore archived records. User creation is manager-only;
public self-registration is not enabled. Passwords are stored as Argon2id hashes.
Each account is limited to one active client session: a second sign-in is
rejected until the first client signs out or its session expires. Managers can
require another account to reset its password; the user must enter the existing
password and choose a new one at the next sign-in. Managers never see stored
passwords. The server's Settings tab can require new passwords to include
lowercase and uppercase letters, a number, and a symbol. Passwords must contain
at least four characters; when complexity is enabled, existing noncompliant
passwords trigger a reset prompt at the next sign-in. Non-local server binds
require TLS, and the client refuses to send credentials to a non-local HTTP
address.

Each server configuration owns a folder containing `labmanager-server.json`,
`auth.sqlite3` for accounts/sessions, and `lab.sqlite3` for lab records. Missing
folders are created when the configuration is saved or the server starts. Use
**Back up full server folder…** in Server mode to copy the configuration and
both databases to another location. For a consistent copy, the app briefly
stops a running local server and restarts it afterward. The backup is a
separate server folder and can be loaded as its own configuration.

Client-only preferences belong to the client PC, not the server. They live in
one `client-settings.json` file; the app does not copy passwords or session
tokens into it. Audio preferences, including voice-message volume and separate
alarm/timer notification controls, are client preferences and persist in this
file. Server-specific identity, database paths, bind address, port, and TLS
paths belong to the server's `labmanager-server.json` in its data folder. If
future UI preferences need server-specific overrides, store them in the same
client settings file keyed by the server address rather than writing them to a
server database.

### Telegram sticker packs in hosted chat

To load complete Telegram sticker sets in hosted chat, a Manager can open
**Server configuration → Telegram**. In Telegram, message **@BotFather**, send
`/newbot`, and follow its prompts. Paste the resulting API token into the tab,
use **Test connection**, then save. The token remains server-side in the
authentication database and is masked in settings responses and redacted from
audit details. The server uses Telegram's Bot API to retrieve the set and proxy
individual sticker files to authenticated clients. The
`TELEGRAM_BOT_TOKEN` environment variable can be used as a server-side
alternative. Do not put a real token in a checked-in server configuration or
share it with users.

The picker renders supported static raster stickers from downloaded files.
Animated Telegram `.TGS` and `.WEBM` stickers are not currently animated or
rendered by the raster preview; the picker reports previews it could not
display. Configure a valid token on the hosted server before testing saved
Telegram packs.

To email generated one-time account tokens, configure `smtp_host`, `smtp_port`,
`smtp_sender`, and optional `smtp_username` in `labmanager-server.json`. SMTP
authentication uses STARTTLS and reads its password from the environment
variable named by `smtp_password_environment` (default:
`LABMANAGER_SMTP_PASSWORD`); the password itself is never written to the
configuration. If email is not configured or delivery fails, the manager is
shown the token to provide manually. Users can edit their profile and choose
which profile fields are visible from Settings → Profile visibility.
Deleted lab records go to Trash, where they can be restored until the manager's
configured retention period expires (30 days by default). Permanent deletion
does not proceed while dependent records still reference an item.

Set `LABMANAGER_AUTH_DB` and `LABMANAGER_LAB_DB` to choose different server
database paths. Do not put either SQLite file on a network share or expose it
directly to clients; clients communicate with the authenticated API. Back up
both databases independently. A production deployment should still use a
reverse proxy or managed TLS certificate, firewall the API, monitor backups,
and validate the deployment's concurrency and recovery requirements.

## Features

- Reagent and mixture management, ordered preparation steps, and indirect-cycle prevention
- Tabbed reagent and mixture records with linked form/storage values, pH ranges, tag suggestions, SDS links, note-only steps, and form-aware mass/volume units
- Protocol general metadata and editable step/text modes, including booking and reagent-use details
- Read-only views reuse the reagent, mixture, protocol, inventory, and journal forms
- Alias and tag chips, tag suggestions, `$alias` / `#tag` search syntax, and
  `@username` search in connected workspaces
- Files tabs for adding/removing extra files and opening field-linked documents
- Print and PDF export from reagent, mixture, and protocol create/edit dialogs
- Keyboard shortcuts for switching tabs in forms
- Resizable, word-wrapped tables with per-record-type saved manager columns, and an animated icon-only sidebar mode
- Read-only views reuse the same data-entry forms for reagents, mixtures, protocols, inventory, and journal entries
- Reagents, mixtures, protocols, and journal entries have attributed version
  histories with read-only saved-version views, export/print, and permission-
  gated reverts; protocol references retain historical data snapshots
- Step-based and Markdown-compatible protocols with ordered steps and preview
- Inventory items with atomic transaction history, filters, expiry warnings, and low-stock notifications
- Chronological journal with versioned entity snapshots and optional, transaction-safe inventory consumption/output
- Tag chips suggest existing unassigned tags while typing; `$` searches aliases and `#` searches tags
- Global search across modules with read-only result details
- Hosted chat with distinct message, file, and voice-message permissions,
  built-in/custom rule sets, saved Telegram sticker packs, and configurable
  notification sounds and volumes
- Immutable user and manager permission presets for read-only, full-control,
  and no-permission access
- Built-in and custom themes with JSON import/export, live color previews, and fullscreen preference
- SQLite backup creation from Settings
- Offline workspace picker with multiple local databases and import/export
- Dependency-aware archive and restore, with before/after audit snapshots
- Optional hosted API with separate account storage, Argon2id password hashing,
  expiring bearer sessions, manager-only tracking and settings, and a PySide server client

See the exhaustive, offline-first
[manual test plan](project_files/TEST_PLAN.md) for user acceptance checks.
Run the automated suite from `application/` with `python -m pytest -q`.
# Running the LabManager demo

The bundled demo is a standalone, reproducible localhost server. It includes
manager and user accounts, custom permission rule sets, three chats with
ordinary and voice messages, an attached file, a pending invitation, a
scheduled message, and representative reagents, mixtures, protocols,
inventory, journal entries, and audit/login history. A few mixtures and
journal entries demonstrate single-value pH and pH ranges. Stickers and bot
credentials are intentionally not included.

## Install and start

The virtual environment lives in the repository root as `.venv/` (it is
Git-ignored). Replace `/path/to/course_final` below with the folder where you
cloned the repository. Start from that root even if your terminal is currently
inside `application/`:

```sh
cd /path/to/course_final
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ./application
```

For Windows PowerShell, use `py -m venv .venv` and activate it with
`.venv\Scripts\Activate.ps1` instead. In each new terminal, return to the
repository root and activate `.venv` before running LabManager or the demo
seeder.

Launch the client from the repository root after activating the environment:

```sh
cd application
lab-manager
```

Alternatively, from the repository root, run it directly from the source
folder:

```sh
cd application
python -m lab_manager.app
```

In the launch screen, choose **Server**, then **Load config…**, and select
`../demo_server/labmanager-server.json`. The config points to the seeded
databases and listens only on `127.0.0.1:8765`. Choose **Continue to sign in**.
Alternatively, choose **Online** and connect to `http://127.0.0.1:8765`.

## Try the offline sample

In the launch screen, choose **Offline → Choose workspace…** and select
**Bundled offline demo (copy)**. The picker also lets you create separate
workspaces and import or export SQLite databases. The app opens a writable
personal copy at `~/.labmanager/offline-demo.sqlite3`, so changes do not modify
the bundled sample. They persist in that personal copy; remove it after closing
the workspace if you want to reload a fresh copy.

To share a workspace with another computer, select it in the picker and choose
**Export…**. Send the resulting `.sqlite3` file to the other computer; there,
choose **Import…**, select the file, and give the local copy a name.
The database is transferred, but attachments stored separately on the original
PC are not included in the `.sqlite3` file.

## Try a manager and user in two clients

Create the demo data once from the repository root if the demo databases do
not exist yet. The seeder refuses to overwrite existing files:

```sh
python demo_server/seed_demo_server.py
```

In the first terminal, return to the repository root, activate its `.venv`,
then start the manager's client:

```sh
cd /path/to/course_final
source .venv/bin/activate
cd application
python -m lab_manager.app
```

In that client, choose **Server → Load config…**, select
`../demo_server/labmanager-server.json`, then sign in as `manager` with
password `1111`. If the demo server is stopped, this client starts it.

Open a second terminal at the repository root and start another client:

```sh
cd /path/to/course_final
source .venv/bin/activate
cd application
python -m lab_manager.app
```

In the second client, choose **Online**, connect to
`http://127.0.0.1:8765`, and sign in as `chemist` with password `1111`.
`chemist` is a regular user account; `trainee` is also available as a
read-only user.

To run the bundled server process separately, from `application/`:

```sh
python -m lab_manager.server run --host 127.0.0.1 --port 8765
```

Then launch a client and choose **Online** to connect to that address.

## Demo accounts

| Role | Username | Password | Access |
| --- | --- | --- | --- |
| Manager | `manager` | `1111` | Full manager access and audit history |
| Chemist | `chemist` | `1111` | Create/read records and participate in chats |
| Technician | `technician` | `1111` | Create/read records and participate in chats |
| Trainee | `trainee` | `1111` | Read-only records; has a pending chat invitation |

The manager can manage accounts, settings, chats, records, and backups. The
trainee can sign in and inspect records but cannot modify them; the trainee's
pending invitation can be accepted to explore chat access.

## Safety and rebuilding

The demo credentials are intentionally weak and intended only for local
testing. Keep the server bound to `127.0.0.1`; do not expose it to a network or
use it for real laboratory data. No Telegram bot token or sticker pack is
included. Never add a real bot token or password to the repository.

The checked-in demo database files are already seeded. To make another fresh
copy, run this from the repository root:

```sh
python demo_server/seed_demo_server.py --folder /path/to/new-demo-server
```

The seeder refuses to overwrite an existing config or database. It produces
the same localhost-only setup and prints the demo account names. More detail
on the sample data is in [demo_server/README.md](demo_server/README.md).

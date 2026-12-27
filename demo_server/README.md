# LabManager local demo server

This folder contains a fresh, reproducible server for local evaluation. It is
separate from the preserved older server in
`project_files/previous_demo_server/`.

The demo has four accounts, custom account and chat rule sets, three chats,
normal and voice messages, an attached text note, a pending invitation, a
scheduled message, and login/audit history. Its lab database includes
reagents, mixtures and components, protocols, inventory lots, journal entries,
and linked records. `offline_demo.sqlite3` is the lab data provided for
offline practice; it contains the same sample lab records as `lab.sqlite3`.
Some mixtures demonstrate a pH range and another a single measured pH. No
sticker packs or bot credentials are seeded.

## Start the demo

1. From the project root, run `python -m pip install -e ./application`.
2. From `application/`, launch `lab-manager`, or run
   `python -m lab_manager.app`.
3. In the first menu choose **Load config…** and select
   `../demo_server/labmanager-server.json`.
4. Sign in with an account below. The server listens only on
   `127.0.0.1:8765`.

| Role | Username | Password | Notes |
| --- | --- | --- | --- |
| Manager | `manager` | `1111` | Full manager access and audit history |
| Chemist | `chemist` | `1111` | Create/read records and participate in chats |
| Technician | `technician` | `1111` | Create/read records and participate in chats |
| Trainee | `trainee` | `1111` | Read-only records; has a pending chat invitation |

These intentionally weak credentials are for local testing only. Do not expose
this server to a network. Time-tool alarms and timers are client-local
preferences rather than server-owned records, so they are not included in the
server database.

## Use the offline sample

Start the app and choose **Offline → Choose workspace…**, then select
**Bundled offline demo (copy)**. The app makes a writable copy at
`~/.labmanager/offline-demo.sqlite3`, leaving the bundled sample unchanged.
Your edits persist in that personal copy. To reset it to the original sample,
close the offline workspace and remove your personal copy before loading the
bundled database again.

The workspace picker can create multiple local workspaces and import/export
SQLite databases. To move a workspace to another computer, select it and choose
**Export…**; on the other computer, choose **Import…** and select the exported
`.sqlite3` file. Attached files are stored separately from the database, so
they are not included in the exported file.

## Rebuild

The seeder refuses to overwrite an existing config or database. To create a
fresh copy elsewhere:

```sh
python demo_server/seed_demo_server.py --folder /path/to/new-demo-server
```

The new folder receives a loopback-only server config and fresh SQLite
databases, including `offline_demo.sqlite3`. The preserved prior demo can be
found under `project_files/previous_demo_server/`; its database contents were
not replaced.

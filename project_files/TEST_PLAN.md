# LabManager Manual Test Plan

This is the exhaustive manual acceptance checklist for a release candidate.
Perform the **Offline** section first, then the **Online** section. Use disposable
data and accounts throughout. Never test destructive operations or restores
against production data.

## Test setup and evidence

- [ ] Record the application version, OS, Python version, screen resolution, and
  selected theme.
- [ ] Use a new disposable offline working directory and verify it contains its
  own `lab_manager.sqlite3`.
- [ ] Use a separate disposable server folder for each server configuration.
  Each folder should contain `labmanager-server.json`, `auth.sqlite3`, and
  `lab.sqlite3`; do not share either database between server configurations.
- [ ] Use distinct manager and user accounts. Store test credentials in a
  temporary password manager or test notes, not in the server configuration.
- [ ] Capture the expected result, actual result, and a screenshot/log for every
  failure. Note whether it is reproducible after restarting the app/server.

# Offline mode (perform first)

## O-01. Launch, options, and preferences

- [ ] Install with `python -m pip install -e ./application`, then start from
  the installed command and from `python -m lab_manager.app` while in
  `application/`.
- [ ] Confirm the entry screen presents exactly **Online**, **Offline**, and
  **Server** options.
- [ ] Use **Offline → Choose workspace…** to create two distinct workspaces,
  export one, and import it under a new name. Verify the bundled demo opens as
  a separate writable copy without changing the shipped sample database.
- [ ] Open Online and Server setup pages, then return to the three-option page
  using Back. Verify no app process or dialog is stranded.
- [ ] Toggle the entry theme Light → Dark → Light. Confirm the full window
  updates immediately, including entry cards, labels, fields, and buttons.
- [ ] Close and relaunch. Confirm the last selected theme is remembered.
- [ ] If upgrading from a version that has `~/.labmanager/theme.json`, verify
  the theme migrates into `~/.labmanager/client-settings.json` and still loads.
- [ ] Confirm client-only theme/fullscreen preferences are in the client PC's
  one settings file, not in a server database. Confirm no password or session
  token is stored there.
- [ ] Change fullscreen in Settings, close and reopen the local workspace, and
  verify it opens fullscreen. Turn fullscreen off and verify normal window mode.
- [ ] Open a second offline workspace/database on the same PC and verify the
  same theme/fullscreen preferences apply; changing them should not alter the
  first workspace's lab data.
- [ ] Verify desktop notification and expiry-warning preferences remain scoped
  to the active lab workspace.
- [ ] Open Settings → Appearance. Change theme and custom colors; confirm live
  preview, create/duplicate/rename/delete a custom theme, import/export one,
  and verify invalid JSON/color data is rejected without corrupting the active
  theme.
- [ ] Verify built-in Light/Dark themes cannot be renamed, edited, or deleted.
- [ ] Open Settings → Data. Create a database backup, verify the file opens as
  SQLite and includes representative records, restore it into a disposable
  workspace, and verify records/relations survive.
- [ ] In Settings → Sound, adjust master, video, and voice-message volume
  independently. Verify values persist after restart, are limited to 0–100,
  and mute-all affects playback without overwriting the individual sliders.
- [ ] Configure alarm and timer sounds, volumes, and enabled states separately.
  Trigger one of each and verify the corresponding sound preference is used;
  disabling one type must not disable the other.
- [ ] Cancel a restore confirmation and verify the active database is unchanged.
- [ ] Resize the app to a small supported size and verify navigation, settings,
  and long editors remain usable with scrollbars instead of clipping.

## O-02. Local navigation, search, and read-only views

- [ ] Open every sidebar section: Compounds, Protocols, Inventory,
  Journal / Diary, and Archived. Verify the page title and subtitle update.
- [ ] Use global search for a full name, partial name, formula, tag, and a term
  with no matches. Confirm results open the correct read-only record and the
  empty state is clear.
- [ ] Test each list's filters, clear buttons, sorting, row selection, and
  double-click/read-only details.
- [ ] Confirm reference clicks show data without edit/save controls, and closing
  the detail view leaves the parent selection intact.
- [ ] Verify Archived can be filtered, selected, restored, and refreshed.

## O-03. Reagent workflow

- [ ] Create a reagent with only required fields; verify missing/invalid required
  values show a useful error and do not save.
- [ ] Populate chemical identity, formula, CAS/EC, category, manufacturer,
  supplier, catalog number, concentration, and reference links. Save/reopen and
  compare values.
- [ ] Populate appearance, physical state, pH, storage temperature/location,
  container, expiry, shelf life, and compatibility. Save/reopen and compare.
- [ ] Toggle light, moisture, and air sensitivity and inert-atmosphere options;
  verify yes/no fields are checkboxes and values persist.
- [ ] Populate GHS classification/pictograms, signal word, hazard and
  precautionary statements, PPE, handling, toxicity, exposure limits, first
  aid, spill, contamination, firefighting, disposal, and safety notes. Confirm
  long forms scroll and content persists.
- [ ] Verify optional fields are not shown on the General tab when the editor
  separates required/general from detailed fields.
- [ ] Attach/view documentation if the selected workflow supports it; confirm a
  missing attachment path is surfaced clearly.
- [ ] Edit the name and formula. Verify modified time/version history changes
  and the list shows the latest values.
- [ ] Inspect reagent version history and verify old snapshots remain read-only.
- [ ] Archive a standalone reagent; verify it disappears from the active list
  and appears in Archived. Restore it and verify it is active again.

## O-04. Mixtures and ordered preparation steps

- [ ] Create a mixture using the step selector. Add two components with
  quantities, form-appropriate units, and concentration values; verify order.
- [ ] Add a note-only step, edit an earlier step, then remove a step. Verify the
  blank final selector entry remains available and the saved order is correct.
- [ ] Verify liquid forms offer nL/uL/mL/L with mL selected by default and
  solid/powder forms offer ng/ug/mg/g with mg selected by default.
- [ ] Create a second mixture containing the first mixture plus another reagent.
  Verify it appears as an ordered item rather than a composition tree.
- [ ] Try an empty name, fewer than two actual components, missing components,
  and archived components. Confirm actionable validation and no partial writes.
- [ ] Attempt direct self-reference and indirect cycles while creating and
  editing mixtures. Confirm every loop is rejected with a clear error and the
  existing graph remains unchanged.
- [ ] Archive a reagent used by a mixture. Confirm the dependency list is shown;
  cancel once, then confirm archival and verify dependent links/history remain.
- [ ] Verify archived component references remain inspectable and can be
  restored without losing mixture composition.
- [ ] Edit a mixture and inspect version history, including component snapshots.
- [ ] Double-click a saved mixture version and verify it opens read-only; export
  or print the history and verify each row identifies its editor.
- [ ] Revert to an earlier version and verify the selected data is restored
  while the pre-revert current state remains in history.

## O-05. Protocol workflow

- [ ] Create a step-based protocol with title, purpose, materials, equipment,
  safety, duration, difficulty, author, category, and tags.
- [ ] Add, reorder, edit, and remove protocol steps; include optional timing,
  temperature, quantity, notes, and warnings.
- [ ] Create a Markdown protocol and verify formatting/preview and saved content.
- [ ] Edit each protocol and confirm versions/history preserve prior snapshots.
- [ ] Double-click a protocol history row and verify saved steps/references open
  in read-only view; verify history export/print and editor attribution.
- [ ] Enter existing tags and partial tags. Verify suggestions update/filter
  while typing, selecting one preserves other tags, and new tags can be saved.
- [ ] Add reagent, mixture, and inventory references where supported. Click each
  reference and verify the correct read-only details appear.
- [ ] Try invalid/empty required fields and malformed references; confirm save
  is rejected clearly and existing data is not lost.

## O-06. Inventory workflow

- [ ] Create an unlinked inventory item with quantity, unit, lot, location,
  supplier, expiry, minimum stock, and notes.
- [ ] Create inventory linked to a reagent and separately linked to a mixture.
  Reopen/edit each and verify typed links are preserved.
- [ ] Edit quantity, unit, storage location, and expiry. Verify list/details
  show current values and previous transactions remain.
- [ ] Record additions, removals, adjustments, and corrections with reasons.
  Confirm quantities, sign/direction, timestamps, and transaction history.
- [ ] Test low-stock and expiry-warning boundaries immediately below, at, and
  above configured thresholds.
- [ ] Change desktop notifications and expiry-warning days. Verify behavior
  follows the workspace and settings persist after restart.
- [ ] Archive linked reagent/mixture records. Confirm inventory references are
  preserved and display archived state; restore and verify normal active links.
- [ ] Test invalid negative quantities, missing required values, unknown links,
  and insufficient-stock operations. Confirm no partial stock transaction.

## O-07. Journal workflow

- [ ] Create General activity and protocol-execution entries with title, date,
  tags, details, and optional attachment.
- [ ] Link an entry to a protocol, reagent, and mixture. Save, reopen, and verify
  each relation and snapshot.
- [ ] Create and edit mixture-preparation entries, including prepared quantity,
  unit, and optional inventory output. Verify the inventory output is correct.
- [ ] Record inventory consumptions where supported. Verify insufficient stock
  is rejected atomically; successful use creates the expected stock transactions.
- [ ] Edit an entry and verify older journal versions and relation snapshots
  remain readable.
- [ ] Open journal version history, double-click a saved version, export/print,
  and verify editor attribution. Revert to a prior version and verify the
  current state is kept as a new history entry.
- [ ] Filter journal entries by date/type/tag, and verify linked record detail
  opens read-only.
- [ ] Archive referenced records and verify journal links/history remain
  available; restore the records and verify current references resolve.

## O-08. Archive, history, and local recovery

- [ ] For reagent, mixture, protocol, and journal permissions, verify Revert is
  available only when Edit and History are both granted; toggling Revert on
  enables both prerequisites, and disabling either clears Revert.
- [ ] Verify a user lacking either Edit or History receives a permission error
  when requesting a version revert.
- [ ] Archive standalone reagent, mixture, protocol, inventory, and journal
  records. Verify each disappears from active lists and appears in Archived.
- [ ] For each referenced type, inspect the dependency list. Cancel once and
  verify nothing changes; confirm on disposable data and verify dependent
  records/history are retained.
- [ ] Restore each archived type and verify active lists, references, and
  historical snapshots.
- [ ] Try restoring an already-active, missing, or invalid record and verify a
  clear error rather than a false success.
- [ ] Back up the local database, make a change, restore the backup into a new
  test folder, and verify the restored state matches the backup timestamp.
- [ ] Verify cancelling restore leaves all current records unchanged.
- [ ] Close and relaunch; verify database integrity, records, settings, and
  attachments remain usable.

# Online mode and server mode (perform after Offline)

## N-01. Server config and data-folder lifecycle

- [ ] Create a new server from the Server entry option and select a new folder
  that does not exist. Set bind host, port, client address, and first manager
  credentials.
- [ ] Start it and verify missing parent/data folders are created.
- [ ] Confirm that folder contains a copy of `labmanager-server.json`, a users/
  authentication database (`auth.sqlite3`), and a separate lab-data database
  (`lab.sqlite3`).
- [ ] Inspect configuration contents. Confirm paths/address/TLS details are
  present as intended and no manager password, user password, bearer token, or
  session secret is stored.
- [ ] Create a second server with a different folder/port. Verify its users,
  sessions, settings, lab records, audit history, and IDs do not leak into or
  overwrite the first server.
- [ ] Stop and restart each server from its configuration JSON. Repeat by
  selecting the containing folder. Verify the same respective users/data load.
- [ ] Copy a server folder to a new location and load the copied config. Verify
  the copied config resolves its own copied databases and can run independently.
- [ ] Test an empty folder path, invalid/missing config, unsupported config
  version, malformed JSON, invalid port, unavailable port, and missing data
  folder. Confirm clear errors and no unrelated files are overwritten.
- [ ] Test missing/incomplete TLS certificate/key pairs and nonexistent TLS
  files. Confirm startup is rejected before accepting network connections.
- [ ] Verify a non-local bind cannot start without TLS and non-local clients
  cannot submit credentials over plain HTTP.
- [ ] Verify stopping a server frees its port and can be followed by a clean
  restart. Close the app while running and confirm the embedded server stops.

## N-02. Whole-server-folder backup and restore

- [ ] Start a server and create representative users, settings, audit events,
  and lab records with references.
- [ ] Use **Back up full server folder…** and choose a destination outside the
  source folder. Verify the entire folder is copied, including the config,
  `auth.sqlite3`, `lab.sqlite3`, and other files.
- [ ] Verify a running server is briefly stopped for a consistent copy and
  automatically restarted afterward; health and sign-in should work again.
- [ ] Compare the source and backup database contents and confirm a copied
  config has no password/token and points to the copied data folder.
- [ ] Select the source folder itself or a child destination and confirm the app
  rejects unsafe recursive backup placement.
- [ ] Repeat backup while the server is already stopped.
- [ ] Attempt a destination with insufficient permissions or insufficient space.
  Confirm a visible failure and, if the server had been running, verify it
  restarts or the failure state is clearly reported.
- [ ] Load the copied folder as a new server. Verify copied accounts, lab data,
  relations, and audit history. Make a change in the copy and confirm the
  original server remains unchanged.
- [ ] Verify backup folder names are unique and an existing backup is never
  silently overwritten.

## N-03. Login, sessions, and transport security

- [ ] Sign in online using a valid server address, username, and password.
  Verify the server address is required and malformed URLs are rejected.
- [ ] Try an unknown username, wrong password, disabled account, malformed
  username, and password of invalid length. Confirm generic authentication
  errors and no session is created.
- [ ] Sign the same account into a second client. Confirm it receives a duplicate
  active-session error. Sign out on client one and confirm client two can then
  sign in.
- [ ] Leave a session idle past a short configured expiry and confirm it is
  rejected/removed; verify expired sessions do not block later login.
- [ ] Close a hosted client normally and verify its session is released. Test
  the documented timeout behavior after an unexpected process termination.
- [ ] Use two different accounts concurrently. Confirm each sees the same
  server data after refresh without sharing identity or permissions.
- [ ] Use HTTPS with a valid test certificate on a non-local address. Confirm
  login and data operations work.
- [ ] Try plain HTTP to a non-local address and verify the client refuses to
  send username/password. Try binding to all/network interfaces without TLS and
  verify the server refuses startup.
- [ ] Verify bearer tokens are held only in memory and absent from config,
  client settings, logs, screenshots, and backups.

## N-04. Account information and password changes

- [ ] Open Account as a User and as a Manager. Verify username, role, account
  status, creation date, last sign-in, and role-specific permission description.
- [ ] Confirm username is displayed as fixed/read-only and has no edit path.
- [ ] Change password with the correct current password and matching new
  passwords. Verify success without signing out the current session.
- [ ] Try incorrect current password, mismatched confirmation, fewer than 12
  characters, more than the supported maximum, and reusing the current password.
  Verify clear errors and no password change.
- [ ] Sign out after a successful change. Verify the old password fails and the
  new password works. Confirm the password is stored only as an Argon2id hash.
- [ ] Verify password changes are audited without including the password in
  audit details.
- [ ] Disable an account from another Manager session and verify its existing
  session loses access; re-enable it and verify it can sign in again.

## N-05. User/Manager permissions and user administration

- [ ] Sign in as a regular User. Verify it can view, create, edit, and archive
  lab records, and can access its Account information.
- [ ] Verify regular users cannot see/use Tracking, Users, manager Settings,
  Archived restore, or other manager-only actions.
- [ ] Call manager-only API routes as a regular User (user list/create/update,
  audit, settings, restore). Confirm each returns HTTP 403 and changes nothing.
- [ ] Sign in as Manager. Create a User with a valid username and 12+ character
  password. Verify account creation, displayed role/status, and audit event.
- [ ] Try duplicate/invalid usernames, weak passwords, and invalid roles.
  Confirm no partial account is created.
- [ ] Change a selected account from User to Manager and back. Verify the
  permission description and manager-only API access follow the new role after
  refresh/re-login.
- [ ] Disable and re-enable a non-self account. Verify status, session
  revocation, sign-in behavior, and audit records.
- [ ] Attempt to demote or disable the signed-in Manager. Confirm the UI and API
  reject self-lockout.
- [ ] Attempt to demote/disable the last active Manager from another Manager.
  Confirm it is rejected. Verify another active Manager can be demoted when a
  different active Manager remains.
- [ ] Verify user-management controls clearly describe the User and Manager
  role capabilities. Confirm permission levels are role-based and not
  misleadingly represented as arbitrary per-action settings.

## N-06. Online lab records, relationships, and sync

- [ ] As Manager, create/edit a reagent and verify account identity, audit
  before/after values, and version history.
- [ ] Repeat reagent checkbox, validation, long-field, read-only view, and
  archive/restore tests from Offline.
- [ ] Create nested mixtures and verify recursive view, link preservation, and
  direct/indirect cycle rejection through the API and UI.
- [ ] Create/edit step-based and Markdown protocols, tags, references, and
  version snapshots. Verify each reference resolves read-only.
- [ ] Create/edit inventory linked to reagent/mixture; verify quantity, location,
  lot, transactions, and cross-client refresh.
- [ ] Create/edit journal entries linked to protocol, reagent, and mixture.
  Verify references/snapshots and cross-client refresh.
- [ ] Repeat dependency-aware archive/restore for referenced records. Verify
  confirmation shows all dependencies, cancel changes nothing, and confirmed
  archive preserves links/history.
- [ ] Create a record on client one and refresh client two; edit on client two
  and refresh client one; verify data and relations agree.
- [ ] Archive/restore on one client and verify the other client updates after
  refresh and cannot use stale active-list data.
- [ ] Attempt malformed payloads, nonexistent references, archived references,
  unsupported entity types, and unauthorized calls. Confirm explicit errors
  and no partial writes.

## N-07. Manager settings, tracking, and server persistence

- [ ] Change organization name and session duration. Verify values persist after
  logout, server restart, and config reload.
- [ ] Verify manager audit/tracking records user creation, role/status updates,
  password changes, login/logout, settings updates, and lab record create/edit/
  archive/restore actions.
- [ ] Confirm audit details do not expose passwords, tokens, private keys, or
  other secrets.
- [ ] Set a Telegram sticker bot token in **Server configuration**. Confirm the
  value is masked after saving and absent from the settings response and audit
  details. Leave the field blank and save again; verify the existing token is
  retained.
- [ ] Verify regular Users receive 403 when requesting settings or tracking.
- [ ] Stop/restart the server and verify authentication, user roles, server
  settings, lab records, relations, versions, inventory transactions, journal
  references, archive state, and audit history remain intact.
- [ ] Verify no server database is written into the client working directory and
  no client theme/fullscreen preference is written into server databases.

## N-08. Client settings and multiple servers on one PC

- [ ] Use the same client PC to connect to two different server configurations.
  Verify local theme/fullscreen preference is shared across them.
- [ ] Change one server's data, users, settings, or archive state. Verify those
  changes remain isolated to that server folder.
- [ ] Confirm credentials and session tokens are never saved in client settings.
- [ ] If server-specific client preferences are introduced later, verify they
  are stored in the same client-PC settings file keyed by server address and
  never written to the server PC without explicit synchronization.

## N-09. Hosted chat, sticker packs, and voice messages

- [ ] Verify user and manager rule-set lists include immutable Read only, Full
  control, and No permissions presets; attempts to edit or delete them must be
  rejected. Assign each preset to a matching-role account.
- [ ] Verify chat rule sets include built-in read-only, text-only, participant,
  and full-control presets that cannot be changed or deleted. Custom presets
  can be edited and removed.
- [ ] With a text-only chat rule set, verify text messages work while file
  attachments and voice messages are rejected. Verify attachment and voice
  permissions can be changed independently and are preserved through invites,
  acceptance, and member settings.
- [ ] In rule-set and member editors, turning off message sending clears file,
  voice, and record-link permissions; enabling any of those dependent options
  turns message sending on.
- [ ] With a Telegram bot token configured on the server, add a public sticker
  pack by its Telegram URL. Verify the saved URL persists across client
  restarts and the picker loads the full set, not just the first 20 items.
- [ ] Verify static raster stickers render from downloaded files, the picker
  remains responsive while loading a large set, and unavailable files are
  reported rather than silently omitted. `.TGS` and `.WEBM` animated previews
  are not currently supported by the raster picker.
- [ ] Without a configured token, verify the picker displays a clear
  configuration error. Verify unauthorized requests to the sticker endpoints
  are rejected.
- [ ] Record and send a voice message while holding the record control. Verify
  cancellation, upload failure, playback, permission/settings restrictions,
  and voice-message volume behavior.
- [ ] Verify timer/alarm sounds and chat notification sounds respect their
  individual enabled/volume settings, master volume, and mute-all without
  changing the saved individual volumes.

## Release exit criteria

- [ ] All applicable checklist items pass, or each failure has a linked issue,
  impact assessment, and an approved release exception.
- [ ] From `application/`, `python -m pytest -q` passes.
- [ ] From `application/`, `python -m compileall -q lab_manager ../project_files/tests` passes.
- [ ] `git diff --check` passes.
- [ ] Test servers are stopped, temporary credentials are discarded, and no
  production data was modified.

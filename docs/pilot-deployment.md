# Arco single-tenant pilot hosting

One client, one deployment, one disk, at `https://<client>.arco-intel.com`, from one image
(`deploy/pilot/Dockerfile`):

| | Render (paid) | VPS (docker compose) |
|---|---|---|
| Files | `deploy/pilot/render.pilot.yaml` | `deploy/pilot/docker-compose.yml`, `Caddyfile`, `pilot.env.example` |
| HTTPS | Render-managed certificate | Caddy + Let's Encrypt |
| Disk | Render persistent disk at `/app/_local` (encrypted at rest, daily snapshots kept 7 days) | Docker named volume `arco-data` at `/app/_local` |
| Shell | Dashboard → Shell, or SSH (`srv-…@ssh.frankfurt.render.com`, key in Account Settings) | `docker compose exec arco …` |

The free demo (`render.yaml`) is untouched and ephemeral: never put client data on it.

## What persists

Everything the app writes lives under `/app/_local`, the disk: the archive DB
(`live/archive-10000.db`), the hub event log (`live/hub-10000.jsonl`, replayed on start, also the
per-sitting fact-check count), imported sittings (`sessions/`), uploaded reference documents
(`docs/`), the optional Bill and statute index (`statute/index.sqlite3`) and uploaded prints
(`statute/uploads/`), media (`video/`, `thumbs/`, `faces/`, `voices/`), on-disk backups (`backups/`) and
`.arco-pilot-data` (which client owns the disk). Memory only: the fact-check source cache,
in-flight import/analysis jobs, live connections.

The entrypoint refuses to start when `/app/_local` is not a mounted disk, when `ARCO_CLIENT`
differs from the disk's owner, when the disk has files but no owner marker (it never adopts them),
when the disk was wiped, when another server already holds the disk, when `DESPATCH_PORT` is not
10000 (it names the data files), or when `MISTRAL_API_KEY` is missing. New pilots use
`DESPATCH_INDIVIDUAL_ACCESS=1`. The app runs as the unprivileged `arco` user.

### Dating an uploaded or linked recording

Set the event date in the Desk when uploading a recording, importing a public URL or editing
either type of sitting. Parliamentlive imports keep the official date. A recording played in
live processing mode is still a replay for source selection.

| Desk choice | API fields | Last admissible publication day |
|---|---|---|
| Event date | `as_of=2019-01-15`, optionally `evidence_mode=historical` | 15 January 2019, inclusive |
| Date unknown | Omit both fields on import, or PATCH `{"as_of": null}` to clear | Import day, labelled separately from the unknown event date |
| As of today | `evidence_mode=current`, optionally with the event date | UTC day the option was selected, saved as `evaluated_on` |

The same fields work on `POST /live/upload` (multipart), `POST /live/catalog/import-url`
and `PATCH /live/sessions/{id}` (JSON). The session list exposes `event_date`,
`evidence_mode` and `evidence_cutoff`. The existing `date` field remains the import day for
these recordings. Invalid calendar dates and future event dates are rejected. Reopening
a saved current assessment preserves its cutoff. Choose today again to advance it.

Stop active analysis before changing dates. Changing the cutoff removes active checks and
the generated summary while preserving the transcript, speaker reviews and event history.
Verify claims again as needed. The edit itself starts no new paid checks. Dated evidence
after the cutoff is excluded. Undated operator attachments can still be used as reference
material, so check their publication dates before relying on them for a historical report.

### Working with document versions

The Desk shows a short version ID next to each document. Open the title to read the exact
extracted text. Each active reference counts towards the 25-document limit. Uploading
the same text with the same citation metadata reuses the existing version and timestamp,
even at capacity. Changes to the text, label, publisher, publication date, URL or Bill
metadata create a new version. A different filename alone has no effect if the label is
unchanged. The server rejects extracted text longer than 1,000,000 characters to avoid
losing the end of a document.

Ordinary versions coexist. Replacing a Bill print under the same print label retires the
previous print from verification. Its extracted text stays in **Previous print** for old
citations and can be removed separately. This history uses disk space. The original print
file and indexed clauses still follow the Bill replacement policy.

Rendered reports link to the stored version on the originating deployment, subject to its
access controls. JSON dossiers carry citation IDs and excerpts. Copying a dossier does
not transfer the reference library. Deleting a version makes its link unavailable. Legacy
IDs still resolve to their stored text where available. A version overwritten before this
change can only be recovered from a separate copy.

### Reviewing a briefing quotation

Select the time beside a quotation in the dashboard to open the original transcript
with the passage highlighted. The Desk preview links to the recording at the start of
the turn. Client reports give elapsed time and source language next to the speaker.
Check the surrounding context and speaker attribution against the recording before delivery.

The writer selects a literal passage from a single identified speech. Arco derives the
range from the transcript (Unicode code points, inclusive start and exclusive end).
A missing, ambiguous or mismatched passage is withheld. The review count in the briefing
shows how many were omitted. Correct the transcript or attribution and regenerate as needed.
Older quotations without a turn ID require a unique match for the named speaker.
The JSON event history retains the original submissions, including rejected legacy text.

### Checking whether a briefing is current

The dashboard and Desk show a warning on older briefings without an input fingerprint
and when the sitting changes. A pending count includes checkable claims without a final
result, even when automatic checks are off. A completed analysis job can still have
pending checks. Regenerate after reviewing the results. Adding a reference changes the
fingerprint but does not run a check against that document.

- A normal `POST /live/briefing` reuses a matching native briefing with or without a
  language parameter. The server serializes writes for the same sitting in one runtime.
  A new translation may still require a model call. Use `force=true` to rewrite deliberately.
- `existing_only=true` reads the saved draft. A response with `stale=true` needs review.
  `GET /live/briefing/status` returns the version, freshness and pending count without
  starting any model. Both return 204 when there is no active briefing.
- If the inputs change during writing, the interactive request returns 409. Retry once
  the changes settle. Previously saved versions remain available.
- **Previous versions** opens the earlier memo. A version ID from `previous_versions`
  also works as `version` on `GET /live/briefing/export` for HTML, DOCX and email.
  Historical exports replay the transcript and evidence up to that version and use the
  saved header. They do not certify human approval or preserve the original file bytes.
  Removing an attachment can break a historical source link. Versions belong to the
  current analysis and cannot be reopened through this route after a reset or replacement.

### Limiting media work

Imports from a link or ParliamentLive enter the same in-memory queue as batch analyses.
Desk shows queued work separately from downloads. Set these environment variables before
starting the server. Each server process has its own limits.

| Variable | Default | Applies to |
|---|---|---|
| `DESPATCH_MAX_CONCURRENT_JOBS` | 2 | Downloads and analysis jobs combined |
| `DESPATCH_MAX_CONCURRENT_DOWNLOADS` | Job limit | Download jobs, including helpers launched by yt-dlp |
| `DESPATCH_MAX_CONCURRENT_ANALYSES` | Job limit | Batch analyses and retries |
| `DESPATCH_MAX_CONCURRENT_CONVERSIONS` | 1 | Server conversions of uploaded files, batch audio extraction, thumbnails and portrait frames |

Use a job limit of 1 to serialize background work on a small pilot. A direct upload
continues to use its HTTP request and shares the conversion limit. Conversions started
internally by yt-dlp belong to the download job. The queue does not survive a restart.

New media IDs include a random suffix. Each active import stages files in a private
directory alongside `video/`, outside the media URL tree. Publishing uses a hard link,
so keep both on the same volume with hard link support. Existing filenames and sessions remain valid.
Cancelling a queued download prevents it from starting. On Linux and macOS, cancellation
stops the download process group before its staging directory is removed. If a recording
was already saved when preparation was cancelled, it stays in the archive. A subsequent
batch analysis has a separate job ID.

### Attaching documents during import

Desk assigns files and Bill print details to the submission when you send it. You can
prepare documents for another submission while the first import runs. Keep the tab open
until the uploads finish. **Retry** resends only failed documents. You can also choose
to continue with just the documents already attached. If the import is cancelled or
fails, use **Return to the form** to stage its documents again.

For a recording submitted for batch analysis with documents, the server saves the
expected count in `pending_references`. It checks the submitted `reference_ids` against
distinct active documents in that sitting before queuing and again when the first batch
starts. Cancelling a queued batch leaves the hold in place. The browser keeps unsent
files in memory only. After a reload, use **Edit** in the archive to attach missing
documents, then confirm analysis with the saved documents. That confirmation sends
`continue_without_references: true`. Live sessions wait in the submitting tab only.

### Understanding partial analysis

Desk counts the union of processed intervals, clipped to the recording. For example,
the last 10 seconds of a 600-second file count as 2% after rounding. A batch records
measured chunks including silence. A live stream records the interval when the
transcriber confirms completion. Earlier logs only establish the spans of saved turns.
Speech time is an estimate from those turns and can include pauses.

- The archive retains the 90% completion threshold. Unknown duration, pending checks
  or failed steps leave a nonempty sitting partial, even with a saved briefing.
  A recording can resume at the first gap. The furthest timestamp remains available
  as `resume_at` for older clients.
- A job ending with pending checks or failed steps reports `partial`. The job records
  what was known when it ended. Later evidence updates the archive. Provisional results,
  unavailable checks and checks deferred by budget or on-demand mode remain pending.
  Use the individual verification control for a deferred or unavailable check.
- On a server recording, **Retry failed steps** sends `{"retry_failed": true}` to
  `POST /live/sessions/{id}/analyse`. It retries recoverable claim extraction, readings,
  key points and briefings from saved turns. It skips transcription and successful steps.
  Retried model calls and checks for new claims can cost money. Review briefing freshness
  afterwards. A 409 means the session is busy or there are no recoverable steps left.
  A replacement analysis still needs separate confirmation.
- Older sessions require no log conversion. The server adds a column to the derived
  archive index and rebuilds summaries from the event log. Older builds ignore the
  extra events and column and revert to the former progress estimates.

### Removing an imported sitting

**Remove from archive** takes the sitting and its active analysis out of the Desk and search.
The server cancels active work, drops the archive rows and attempts to remove the thumbnail,
speaker photos, microphone voice files and any recording used only by this sitting.
Shared recordings stay while another sitting uses them. Built-in sittings cannot be removed.

**Remove reference documents first** if you want their stored text and metadata removed.
Choose **Edit details → Reference documents** and remove each item. Check the list before
removing the sitting. The document controls and API become unavailable once the sitting is gone.
Archive removal leaves the files under `docs/`, including extracted text for Bill uploads.
The server separately attempts to clear the sitting's indexed Bill prints, bindings and statute uploads.

The event log retains prior events, which may contain transcripts, checks and excerpts.
A reset hides earlier events from the active view. Existing backups, snapshots and exported
copies are unchanged. Restoring a backup from before removal can bring a sitting back.
Use the agreed [offboarding process](#offboarding-about-10-minutes) for a whole pilot.
For an imported sitting, use the [offline purge](#offline-purge-of-one-imported-sitting).
Retained reference files and events have no automatic expiry.

| API call | Effect |
|---|---|
| `GET /live/sessions/{id}/removal` | Read-only preview. `recording` is `none`, `shared` or `exclusive`. `listed_reference_documents` counts entries in the current index. |
| `GET /live/sessions/{id}/docs` | List active `docs` and retired Bill text in `history` while the sitting exists. |
| `GET /live/sessions/{id}/docs/{doc_id}` | Read the version as plain text. Missing versions return 404. A mismatch with the saved SHA-256 identity returns 409 and excludes the version from general reference retrieval. |
| `DELETE /live/sessions/{id}/docs/{doc_id}` | Remove an individual reference before removing the sitting. Previous events and backups remain. |
| `DELETE /live/sessions/{id}` | Recheck the scope, remove the archive entry and return `deleted` with the sitting ID and `removal` with the scope at execution time. |

The preview and the `removal` field report `scope="archive"`, `purge=false` and the retained
categories `reference_files`, `event_history` and `backups`. These describe the operation.
A zero index count does not certify that every file has been erased. A configuration removal
error returns HTTP 500 and leaves the analysis and media in place.

## Offline purge of one imported sitting

Only a disk operator can run this irreversible operation. Keep the current pilot image and
the latest recovery receipt available. Prefer purging while the sitting configuration still
identifies the recording. After archive removal the tool can only infer standard generated
media names. Review any custom or unassigned recordings separately.

1. Stop the server and all external writers, including standalone workers. Allow enough free
   space for copies of the largest log and SQLite database. Use the marked client volume.
   From the VPS pilot directory, preview the exact imported ID and client first.

   ```sh
   docker compose stop arco
   docker compose run --rm --no-deps arco python -m despatch.live.purge demo-1 --confirm acme
   ```

   On Render, enter [maintenance mode](#maintenance-mode-render) and run
   `setpriv --reuid=arco --regid=arco --init-groups /app/.venv/bin/python -m despatch.live.purge demo-1 --confirm acme`.
   The preview reads the disk without editing content, including when a SQLite WAL exists.
   Keep the report private. It includes file names and the sitting ID.

2. Review the files, event counts for each hub log and pitch snapshot, affected archive,
   search and statute rows, and retained copies. Built-in sittings are excluded. Resolve
   pending hub writes before starting. If the Spanish operator registry names this sitting,
   remove the relevant entry or limit it to remaining sittings. An empty scope can make a
   Bill global. Check ambiguous media ownership before proceeding.
3. Only after approving the inventory, repeat the same command with `--yes`. It removes
   historical references, raw uploads, media owned by this sitting, overrides, staging files,
   pre-reset events and revisions. It rebuilds search data, compacts affected databases,
   checks integrity and inventories the target again. Save the returned `verified: true`
   and **latest `purge_epoch` per client outside the volume**, separately from the archive.
   The disk marker and operator log also retain this receipt. After interruption, keep the
   server stopped and repeat the command for the same ID. Startup, backups and restores
   stay blocked until it finishes. Never delete the in-progress marker to bypass recovery.
4. Immediately make and verify a new backup with the current `arco-data`, transfer it to
   protected storage and check its receipt. Restart the server and check search and another
   sitting. Automatic demo seeding stays off on a purged disk. To roll back application
   code, keep the current entrypoint and recovery tools, and suspend further purges.

The result covers active pilot data. Shared recordings and voice sources, account and audit
history, old backups, previous restore directories, exports, manually copied files and
provider snapshots can still contain sensitive data. Apply the agreed retention policy to
those copies separately. The default rotation keeps seven completed archives by count.
Never restore a provider snapshot directly into service or reuse an old restore directory.
A full-volume rollback can also rewind the disk's receipt. Compare against the independently
stored latest receipt first. Logical removal cannot guarantee physical erasure on storage
media or erase information independently supplied to another sitting or service.

## Security model

Each pilot has its own disk and client ID. The server checks the owner marker before
using the account files. Each person signs in with an account ID and a random key in
a POST form. Share only the dashboard URL or sitting link. Old links containing a key
no longer authenticate. Rotate any secret previously sent in a URL.

| Permission | Viewer | Editor |
|---|---|---|
| Read saved results, play media, follow live events and export reports | Yes | Yes |
| Read translations already on disk | Yes | Yes |
| Submit audio, commission translations, run analysis or generate a briefing | No | Yes |
| Upload, correct, reset, cancel or remove material | No | Yes |
| Issue or revoke accounts through the dashboard | No | No |

The server enforces the roles across HTTP and audio connections. The worker and the
health check use direct loopback requests to the hub. Keep port 10000 private behind
the supplied proxy. The dashboard uses a random HTTP-only session cookie with
`SameSite=Lax` and `Secure` on HTTPS. Sessions expire after 12 hours or on server
restart. Use **Settings → Sign out** to invalidate the current session.

### Manage named accounts

Run these commands from the VPS checkout in `deploy/pilot`. Use lowercase account IDs
of up to 40 characters. The first character must be a letter or digit. Hyphens and
underscores are allowed after it.

```sh
docker compose exec --user arco arco python -m despatch.live.accounts issue ana editor
docker compose exec --user arco arco python -m despatch.live.accounts issue bob viewer
docker compose exec --user arco arco python -m despatch.live.accounts list
docker compose exec --user arco arco python -m despatch.live.accounts revoke bob
```

On Render, run the equivalent in the service shell with the app identity. This command creates an editor.

```sh
setpriv --reuid=arco --regid=arco --init-groups /app/.venv/bin/python -m despatch.live.accounts issue ana editor
```

Each issue command prints the new key once. Deliver it through a password manager.
Only a digest is saved. Revoke and reissue to rotate a key or change a role. Revocation
takes effect at the next request and open audio and event streams recheck every two
seconds. Jobs already submitted continue until cancelled. Other accounts stay signed in.

- `.arco-users/` contains account records. `.arco-access.jsonl` records account changes,
  successful sign-ins and sign-outs, denied authenticated requests, audio access and
  responses to writes and exports. Rows include the actor, UTC time, client, action and
  applicable object IDs and HTTP status. Treat this local log as sensitive. Arrange retention
  and restricted external storage if required.
- `arco-data` content backups exclude these two paths. Restoring content on the same
  disk preserves the current accounts, revocations and log. Provision accounts on a
  fresh disk. A provider snapshot covers the whole disk, so check revocations before
  reopening access after a full disk rollback.
- **Existing pilots** keep shared editor access when the flag is absent or `0` and
  `DESPATCH_ACCESS_KEY` is set (at least 24 characters). This mode has no individual
  attribution or revocation. To migrate, deploy this version, issue accounts, set the
  flag to `1` and restart. The shared key is ignored in this mode, even with no accounts.
  Remove it after verifying sign-in. To roll back to shared mode, set a fresh shared
  key and the flag to `0`, then restart. Older builds also accept URL credentials.

### Data handling

- At rest: Render encrypts disks and their snapshots. On a VPS use the provider's volume
  encryption. Keep off-box copies of client content encrypted (`age`/`gpg`) and restrict
  access to operators.
- Transcripts, claims and document excerpts go to the Mistral API (a processor: check the
  contract). Use a **separate Mistral key per client** with a spend limit in the Mistral console.

Fact-check budget (Arco defaults, set in both config files): `DESPATCH_VERIFY_MODE=budgeted`,
15 automatic checks per sitting, 2 searches per claim, corpus first, no deep fallback, 24 MB
source cache. On-demand verify bypasses the per-sitting cap but still uses at most 2 searches.

## Onboarding (about 10 minutes hands-on, plus the image build)

You need: the client slug (e.g. `acme`), a per-client Mistral key, the reviewed commit, DNS access.

**Render**
1. `sed 's/CLIENT_SLUG/acme/g' deploy/pilot/render.pilot.yaml > deploy/pilot/render.acme.yaml`;
   commit and push it (no secrets in it).
2. Render → New → Blueprint → the repo and branch containing the client file, Blueprint Path `deploy/pilot/render.acme.yaml`; paste
   the Mistral key; Apply.
3. Settings → Custom Domains → `acme.arco-intel.com`; create the CNAME Render shows.
4. Logs show `entrypoint: client=acme … verify_mode=budgeted checks/sitting=15 …`.
5. [Issue accounts](#manage-named-accounts) and [verify access](#verify-2-minutes).
6. Shell: `arco-data backup`.

Deploys are manual (`autoDeployTrigger: off`). A disk means one instance and a few seconds of
downtime per deploy (Render stops the old instance first).

**VPS** (Docker Engine + compose plugin, 2 vCPU / 4 GB+, only ports 22/80/443 open)
1. DNS `A` (and `AAAA`) `acme.arco-intel.com` → the VPS, TTL 300.
2. `git clone <repo> /opt/arco-acme && cd /opt/arco-acme && git checkout <commit> && cd deploy/pilot`
3. `cp pilot.env.example .env && chmod 600 .env`; fill `ARCO_CLIENT`, `ARCO_DOMAIN`, `ACME_EMAIL`,
   and `MISTRAL_API_KEY`. Keep `DESPATCH_INDIVIDUAL_ACCESS=1`.
4. `docker compose up -d --build`; wait for `docker compose ps` to show `arco` healthy.
5. [Issue accounts](#manage-named-accounts) and [verify access](#verify-2-minutes).
6. If the pilot includes nightly backups, create a restricted `/srv/arco-backups/` directory, install this crontab entry, and arrange encrypted transfer to the agreed off-host destination:
   ```cron
   15 3 * * * cd /opt/arco-acme/deploy/pilot && f=$(docker compose exec -T arco arco-data backup) && docker compose cp "arco:$f" /srv/arco-backups/ && docker compose cp "arco:$f.sha256" /srv/arco-backups/
   ```

## Verify (2 minutes)

```sh
D=https://acme.arco-intel.com
for p in / /live/sessions /hub/state; do curl -s -o /dev/null -w "$p %{http_code}\n" "$D$p"; done   # all 401
```

Open two private browser profiles. Sign in as an editor in one and a viewer in the
other. Use a synthetic sitting to check playback and export. Check that only the editor
can change the title and that the log identifies the editor and the export. Revoke the
test viewer and reload both profiles. Only the viewer should return to sign-in.
Restart the server, sign in again and verify that the sitting and title persisted.

## Backups and restore with arco-data

Inside the container (Render Shell/SSH, or `docker compose exec arco …`; it drops to the app user
by itself):

| Command | |
|---|---|
| `arco-data backup` | Archive client content while the app runs. Prints the path of `backups/arco-<client>-<UTC>.tar.gz` (+ `.sha256`). Keeps the newest `ARCO_BACKUP_KEEP` (7) |
| `arco-data verify <archive>` | Read-only check. Also on any machine with Python 3.11+: `python3 deploy/pilot/arco_data.py verify <archive>` |
| `arco-data restore <archive> --confirm <client> [--purge-epoch <receipt>]` | Server stopped. Replaces the data, keeping the old one in `.arco-pre-restore-<UTC>/` |
| `arco-data wipe --confirm <client> [--yes]` | Server stopped. Offboarding erase; dry run without `--yes` |

Restore now requires `--purge-epoch` when the disk lacks a receipt, including empty disks.
Supply the most recent receipt from the independent operator record. Use `none` only after
confirming this client has never purged a sitting. If the history is unknown, stop.
A disk with a receipt enforces it even when an argument is supplied. Only matching
archives can replace active data. Verification alone can still succeed on an older copy.
Update any recovery scripts before the first restore.

### What the backup covers

- Each pilot database present on disk (`live/archive-<port>.db` and `statute/index.sqlite3`)
  gets a standalone SQLite online backup. Both appear under `databases` in
  `BACKUP-MANIFEST.json` when present. SQLite checks integrity during backup, verification
  and restore. A failed check stops restore before replacing the current data. Keep the
  default index path for this pilot. An index stored elsewhere via `DESPATCH_STATUTE_INDEX`
  needs its own SQLite backup and recovery procedure.
- **Each database has its own snapshot time.** The hub log, session files, attachments and
  media are read separately. For a coordinated recovery point, let jobs finish and pause
  edits, uploads and removals until backup completes. Leave room for the snapshots, the
  compressed archive and WAL growth during concurrent writes.
- The hub log ends at the last complete line. The tool retries reading mutable JSON until
  it parses, hashes each file into the manifest and skips import staging directories and
  temporary uploads. If media shrinks during backup, retry once the job has finished.
- **Locks on the disk itself**: the server holds `.arco-server.lock` for its whole life; backup,
  restore and wipe take `.arco-ops.lock`; restore and wipe also take the server lock. So two
  backups never overlap, and restore/wipe refuse to run while a server is up, even from another
  container. The lock files are never deleted or replaced.
- Restore and verify accept only plain files at safe relative paths that match the manifest (no
  links, `..`, absolute paths, locks, markers or `backups/` members). Restore refuses an archive of
  another client (`--confirm`, `ARCO_CLIENT`, the disk marker and the archive must agree) and a disk
  that holds unmarked files. On an empty new disk it writes the marker from the archive.
- A killed backup or restore leaves scratch files that the next run removes. If a restore dies
  half-way, the server refuses to start until you run it again (`.arco-restore-in-progress`).

An archive on the same disk protects against mistakes, not disk loss: always copy it off. Render's
daily disk snapshots (Disks page, 7 days) restore the whole disk only. See the [Render disk and file transfer reference](https://render.com/docs/disks) and [SSH setup](https://render.com/docs/ssh).

On the VPS, run `./deploy/pilot/backup.sh snapshot` from the checkout to create an archive. After stopping the service, use `./deploy/pilot/backup.sh wipe --confirm acme` for a dry run of offboarding. Add `--yes` only when the preview and retention agreement match.

### Rehearse recovery on a separate disk

1. Copy the archive and its matching `.sha256` to separate storage. Run
   `arco-data verify /restore/<archive>` there. Check the integrity messages for each
   expected database. If the pilot uses Bill prints, confirm that the statute index is present.
2. Mount an empty test volume at the data path in an isolated pilot container with the
   matching `ARCO_CLIENT`. Mount the backup directory read-only at `/restore`. Keep the
   target server stopped and run
   `arco-data restore /restore/<archive> --confirm <client> --purge-epoch <latest-receipt-or-none>`.
   The source server can continue running during this rehearsal.
3. Open the recovered archive in isolation. Reopen a known sitting, play its recording,
   check its duration and follow a Bill citation to its clause. Compare the print version,
   document and clause text with the expected source. Keep the previous disk intact
   until these checks pass.
4. Save the `elapsed_ms` lines from stderr for backup, verification and restore, together
   with the data size. Measure transfer, startup and functional checks separately to
   estimate the full recovery time. Backup still prints the archive path alone on stdout.

Use the current `arco-data` for verification and restore, even if rolling back the server.
Older tools may reject a declared statute index. For older archives with an undeclared
index, the current tool checks file hashes first and lets SQLite recover the extracted
copy in scratch space. A legacy warning means that the original database and WAL were
copied separately. Integrity checks cannot establish whether every recent write was
captured. Check the expected versions and take a fresh online backup when possible.

### Maintenance mode (Render)

On Render the shell only exists while the service runs, so restore and wipe use a maintenance
deploy that keeps the port bound but never starts the app:

1. Environment → `ARCO_MAINTENANCE` = `1` → **Save and deploy**. Logs show
   `MAINTENANCE: the server is NOT running`. Every request now gets
   `503 Arco is down for maintenance` and no client data. The disk stays attached and unlocked.
2. SSH in only after that deploy is live (a deploy closes SSH sessions).
3. To come back: `ARCO_MAINTENANCE` = `0` → Save and deploy, then verify.

Render's own Settings → Maintenance Mode switch can be turned on as well for a nicer page, but it
keeps the server running, so on its own it does **not** allow a restore or wipe.

### Restore

Set `PURGE_EPOCH` from the independent record for this client. Use `none` only for a
client with no purges. Run the restart step only after a successful restore.

- **VPS:**
  ```sh
  docker compose stop arco
  docker compose run --rm --no-deps -v /srv/arco-backups:/restore:ro arco \
    arco-data restore "/restore/arco-acme-<UTC>.tar.gz" --confirm acme --purge-epoch "${PURGE_EPOCH:?}"
  docker compose up -d
  ```
- **Render:** maintenance mode on, then
  `scp -s arco-acme-<UTC>.tar.gz arco-acme-<UTC>.tar.gz.sha256 srv-XXXX@ssh.frankfurt.render.com:/app/_local/backups/`,
  then `ssh srv-XXXX@ssh.frankfurt.render.com` and
  `arco-data restore "/app/_local/backups/arco-acme-<UTC>.tar.gz" --confirm acme --purge-epoch "${PURGE_EPOCH:?}"`. Turn maintenance
  mode off, verify, then delete `.arco-pre-restore-*` once the app checks out.

## Offboarding (about 10 minutes)

Agree first what the client receives (the final archive?) and whether Arco keeps any copy.

1. **Final backup** with the app still up: `arco-data backup` → note the path.
2. **Copy it off** with its `.sha256`. VPS: `docker compose cp arco:<path> .` (twice). Render:
   `scp -s srv-XXXX@ssh.frankfurt.render.com:<path> .` (twice). Then on your machine:
   `python3 deploy/pilot/arco_data.py verify ./arco-acme-<UTC>.tar.gz`. Hand it over if agreed.
3. **Stop the app.** VPS: `docker compose stop arco`. Render: maintenance mode (above).
4. **Wipe, dry run then real.**
   - VPS: `docker compose run --rm --no-deps arco arco-data wipe --confirm acme`, then again with `--yes`.
   - Render (SSH): `arco-data wipe --confirm acme`, then again with `--yes`.

   It refuses unless the disk's marker says `acme`, no server holds the disk, and a complete
   backup under 24 h old exists (`--no-backup-check` if the contract says no copy is kept). It
   deletes everything, on-disk backups included, and leaves only `.arco-wiped` (slug, time, file
   count) and the empty lock files.
5. **Destroy the infrastructure.**
   - VPS: `docker compose down -v --rmi local`, delete `.env` and the checkout, delete the VPS
     provider's snapshots/backups of the server and volume. Deleting files does not scrub disk
     blocks: if the contract needs that, destroy the VPS or volume at the provider.
   - Render: Settings → Delete Web Service (this removes its disk). Render's daily snapshots
     taken **before** the wipe still hold client data for up to 7 days, and the docs do not say
     whether deleting the service deletes them: if the contract needs it, ask Render support to
     confirm the disk and its snapshots are gone, and keep their answer.
6. **Revoke and record.** Delete or retain off-box copies according to the client agreement, including any copies in the backup destination. Record any provider-managed expiry date. Revoke the Mistral key; remove the DNS record (and the Render custom
   domain); remove `deploy/pilot/render.<client>.yaml`; remove account keys from the password
   manager. Record date, archive name + SHA-256 and who did it in the client file.

## Troubleshooting

- **`… is not a mounted disk/volume`**: the disk is missing or not at `/app/_local`. Throwaway
  local test only: `ARCO_REQUIRE_PERSISTENT_DISK=0`.
- **`this disk belongs to client 'x'`** / **`refusing to adopt`**: wrong `ARCO_CLIENT`, or a disk
  with someone's files and no marker. Do not edit or delete the marker unless you mean to reassign
  the disk.
- **`another Arco server, restore or wipe is using …`** at start, or **`the Arco server is running
  on this disk`** from `arco-data`: something else holds the disk. VPS: `docker compose ps`; Render:
  wait for the previous deploy to stop.
- **`a restore was interrupted`**: run the same restore again (the previous data is in
  `.arco-pre-restore-*`).
- **JSON error from the hub log at start** (a crash mid-write left a torn last line in
  `live/hub-10000.jsonl`): keep a copy, delete only the incomplete last line, start again.
- **Render deploy never goes live**: no `healthCheckPath` on purpose (the password gate answers
  Render's probe with 401); read the entrypoint message in Logs.
- **Out of memory during imports**: a bigger plan, or `DESPATCH_MAX_CONCURRENT_JOBS=1`.

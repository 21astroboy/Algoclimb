# Deploying AlgoClimb

## First launch

On the VPS, install Docker with Compose and clone the repository:

```bash
git clone https://github.com/21astroboy/Algoclimb.git
cd Algoclimb
cp .env.example .env
```

Set the public URL and a private, permanent teacher key in `.env`:

```dotenv
PUBLIC_URL=https://algoclimb.example.com
TEACHER_KEY=replace-with-your-own-random-key
```

Upload private files from **your computer** to the server's `Algoclimb/secrets/` directory:

```bash
scp ./task-bank.json ./explanations.json user@server:~/Algoclimb/secrets/
```

Explanations are optional. Without a private bank, the public demo is used.
Run `./algoclimb up` on the server, then open `/teacher`.

| Command | Action |
| --- | --- |
| `./algoclimb up` | Build and start; also apply Compose/environment changes |
| `./algoclimb deploy` | Fetch `origin/main`, fast-forward and rebuild |
| `./algoclimb restart` | Restart the current container/process |
| `./algoclimb logs` | Follow application logs |
| `./algoclimb key` | Print the teacher key |
| `./algoclimb status` | Check the service |
| `./algoclimb down` | Stop the service |

A restart **does not rebuild** an image or apply changed Compose environment variables.
After updating code use `deploy`; after editing `.env` use `up`. After replacing only
mounted private bank/explanation files, `restart` is enough.

## HTTPS

Set up a reverse proxy with WebSocket support. For example, Caddy:

```caddyfile
algoclimb.example.com {
    reverse_proxy 127.0.0.1:3000
}
```

When proxying locally, bind the Compose port to loopback in `docker-compose.yml`:

```yaml
ports:
  - "127.0.0.1:${PORT:-3000}:3000"
```

Use `./algoclimb up` to apply the change. The public URL should point to the HTTPS
proxy. Keep the backend port inaccessible from the public network when using a proxy.
For nginx, enable HTTP/1.1 WebSocket upgrade headers and long read/send timeouts.

## Configuration

The default config is `backend/config/config.example.json`. To customize it locally,
copy it to `backend/config/config.json` (ignored by Git). For Docker, explicitly mount
that file with a `docker-compose.override.yml`:

```yaml
services:
  algoclimb:
    volumes:
      - ./backend/config/config.json:/app/backend/config/config.json:ro
```

The working config is excluded from the Docker image. The Compose file passes the
supported environment overrides below; a direct Python launch can additionally use
`CONFIG_PATH` and `RUNTIME_DIR` (default: `backend/data/runtime`).

| Setting | Purpose |
| --- | --- |
| `PUBLIC_URL` | Public address embedded in the QR and join link |
| `PORT` | Published port (default 3000) |
| `TEACHER_KEY` | Permanent key; otherwise a key is generated at startup |
| `QR_ROTATION` | `1` enables rotating join codes; `0` disables; empty uses config |
| `QR_INTERVAL` | Rotation interval in seconds; empty uses config |
| `DOCS` | `1` enables the optional HTTP API documentation |
| `GSHEETS` | `1` enables Google Sheets exports with configured credentials |
| `TASK_BANK_PATH` | Bank path inside the container or direct Python environment |
| `EXPLANATIONS_PATH` | Explanation path inside the container or Python environment |

The existing nickname and QR sign-in flow is unchanged. QR codes gate initial entry;
reconnection currently restores an existing nickname. No extra attendance PIN is implemented.

Useful config sections:

- `demo`: random question selection when no explicit selection is made.
- `activeTasks`: ordered question IDs; empty uses the available bank.
- `timeLimits`: `choice` seconds for choice/blank; `graph` seconds for other types.
  A task's `timeLimit` overrides these values.
- `scoring`: base score, minimum fraction, streak increment and cap.
- `revealMs`: inter-question pause in milliseconds.
- `paramize`: fresh sorting arrays per session when enabled.
- `qrRotation`: enabled flag, interval, grace windows and optional secret.
- `gsheets`: service account, spreadsheet IDs, sheet/column mapping and awarded points.

Google Sheets export is optional. Place the service-account JSON in `secrets/`, share
the configured spreadsheets with its email, and configure `gsheets.streams` and the sheet
mapping. Start with the UI's **Preview**. Sheet names may remain Russian; translation of
the interface does not rename external spreadsheet tabs.

## Backups

`./algoclimb up` and `deploy` also start the `backup` Compose service
(`backend/backup.py daemon`, same image). Without any configuration it:

1. creates an archive every 24 hours in `./backups` on the host (directory mode `700`,
   files `600`);
2. after each new archive runs a **restore drill**: unpacks it into a temporary directory
   inside the backup container, starts the application there on a loopback port, signs in,
   lists the reports and reads the answers of the largest session, then deletes the copy;
3. removes archives older than 30 days and keeps the directory under 2048 MB;
4. records the outcome in `backups/status.json`.

One archive (`algoclimb-backup-<UTC time>.tar.gz`) contains:

| Path | Content |
| --- | --- |
| `runtime/algoclimb.db` | SQLite history and accounts, copied with the SQLite backup API through a read-only connection — never a file copy of a database with an open WAL |
| `runtime/*.json` | Room snapshots and custom questions. They are copied before the database and re-checked afterwards, so the database is never older than a snapshot that refers to it |
| `config/config.json` | The working config, when one is mounted |
| `private/*.json` | The private bank and explanations (`BACKUP_INCLUDE_BANK=0` leaves them out) |
| `manifest.json` | SHA-256 of every file, row counts per table and restore parameters |

Restore parameters list the non-secret environment values (`PUBLIC_URL`, QR settings, paths).
`TEACHER_KEY` is recorded only as "set / not set"; `.env` and the Google service-account file
are **not** in the archive — keep a private copy of them yourself.
Archives contain password hashes, the working config and the private bank: treat them as secrets.

If you mount a custom `config.json` into the application with `docker-compose.override.yml`,
mount it into the `backup` service as well, otherwise it is not archived.

### Settings

Set these in `.env` and apply with `./algoclimb up`. Empty means the default.

| Setting | Default | Purpose |
| --- | --- | --- |
| `BACKUP_HOST_DIR` | `./backups` | Host directory for archives; preferably a separate disk |
| `BACKUP_OFFSITE_DIR` | off | Path inside the container of a mounted independent storage |
| `BACKUP_RPO_HOURS` | `24` | Recovery point objective: accepted age of the last good copy |
| `BACKUP_INTERVAL_HOURS` | = RPO | How often an archive is created |
| `BACKUP_RTO_MINUTES` | `30` | Recovery time objective; a slower drill is reported |
| `BACKUP_VERIFY_INTERVAL_HOURS` | `24` | How often a new archive goes through the restore drill |
| `BACKUP_RETENTION_DAYS` | `30` | Archives older than this are deleted |
| `BACKUP_MAX_MB` | `2048` | Space limit for archives (applies to each storage) |
| `BACKUP_INCLUDE_BANK` | `1` | `0` excludes the private bank and explanations |

With the defaults at most 24 hours of results can be lost if the disk dies. Lower
`BACKUP_RPO_HOURS` for a tighter bound; a copy of a small database takes well under a second.
The last archive that passed a drill is never deleted by retention or the size limit. If the
limit cannot hold a new archive together with that one, the backup **fails** and says so —
raise `BACKUP_MAX_MB` or free the disk.

### Independent storage

A copy on the same VPS does not survive the loss of that VPS. Mount storage that lives
elsewhere (a provider volume, an `sshfs`/`rclone mount` of another machine, preferably an
encrypted one) on the host and pass it to the service:

```yaml
# docker-compose.override.yml
services:
  backup:
    volumes:
      - /mnt/algoclimb-offsite:/app/backups-offsite
```

```dotenv
BACKUP_OFFSITE_DIR=/app/backups-offsite
```

Each finished archive is copied there and re-read to compare checksums; the same retention and
size limit apply. The directory is never created automatically: a missing mount is reported as
a failure instead of silently writing to the local disk. Access rights of the remote storage
itself are your responsibility.

### What the operator sees

```bash
./algoclimb backup-status          # add --json for a machine-readable form
```

```text
AlgoClimb backups: OK
  Last VERIFIED copy:   2026-12-10T03:00:05Z (7.2 h ago) — algoclimb-backup-20261210T030004Z.tar.gz, restored in 2.1 s
  Last successful copy: 2026-12-10T03:00:04Z (7.2 h ago) — algoclimb-backup-20261210T030004Z.tar.gz, 48211 bytes
  Stored: 30 archive(s), 1391844 bytes in /app/backups (limit 2048 MB, retention 30 d)
  Targets: RPO 24 h, RTO 30 min, drill every 24 h
```

The command exits with code `1` and prints `ATTENTION REQUIRED` with `PROBLEM:` lines when:
the last attempt failed (full disk, unavailable or unwritable storage, a size limit that is too
small, a damaged database copy), an attempt started and never finished, the last good copy is
older than the RPO, its archive has disappeared, no archive has passed a drill, the last drill
failed or was slower than the RTO, or the off-site copy failed. The date of the last *verified*
copy stays visible in every case. The same check is the container healthcheck, so
`./algoclimb status` shows `algoclimb-backup` as `unhealthy`; point an external monitor at the
exit code if you want a notification.

A success is recorded only after the archive has been written, flushed, re-read against its
manifest and moved into place. Partial files are removed on any error.

Other commands: `./algoclimb backup` (create an archive now, for example before a deploy),
`./algoclimb backup-verify` (drill the newest archive; `--archive <name>` for a specific one),
`./algoclimb backup-run` (one scheduler pass). Without Docker there is no scheduler process:
add `./algoclimb backup-run` to cron, for example hourly — it does nothing until a copy is due.
In that mode archives go to `backend/data/backups` unless `BACKUP_DIR` is set, and the drill
uses the system temporary directory (`BACKUP_DRILL_DIR` overrides it).

The restore drill reads only the archive. It never opens the production runtime, runs with its
own environment (no production keys, Google Sheets off) and prints neither application output
nor credentials. Sign-in is checked with a probe account created inside the temporary copy.

## Recovery

Nothing restores data automatically, and a deploy rollback must not: an older database would
erase every answer received since the backup. Restore deliberately:

1. Choose the archive — normally the `Last VERIFIED copy` from `./algoclimb backup-status`.
   If the VPS is lost, take the archive from the independent storage onto a new server prepared
   as in [First launch](#first-launch) (`.env` and `secrets/` from your private copies).
2. Stop the application: `./algoclimb down`.
3. Keep what is there now; do not delete it until the restored service has been checked:
   `mv backend/data/runtime backend/data/runtime.before-restore`.
4. Unpack into a private directory and put the runtime in place:

   ```bash
   umask 077
   mkdir restore && tar -xzf backups/algoclimb-backup-<time>.tar.gz -C restore
   mv restore/runtime backend/data/runtime
   ```

   `restore/config/config.json` and `restore/private/*.json` go back to
   `backend/config/config.json` and `secrets/` if those were lost too;
   `restore/manifest.json` lists the environment values the archive was made with.
5. Start: `./algoclimb up`. Check `/healthz`, sign in to `/workspace`, open a report from the
   history and run a practice session before a class.
6. Remove `restore/` and, once satisfied, `backend/data/runtime.before-restore`.

Answers given after the chosen archive was created are not in it; that window is the RPO.

## Health and limits

`GET /healthz` checks that the process responds. Compose includes a healthcheck and autoheal.
An external uptime check is still useful: a deliberately stopped container does not become
unhealthy. The app supports one shared live session per process and **one Uvicorn worker**.
Do not add workers to scale it; they would have independent game states.

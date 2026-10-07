# PostgreSQL backup and restore

This procedure stores independent, full PostgreSQL backups on OneDrive. The
Pi keeps only a bounded working buffer; rclone's `copyto` uploads through a
`crypt` remote, so backup contents and names are encrypted before they leave
the Pi. This is a logical backup, not WAL archiving or point-in-time recovery:
the nominal RPO is 24 hours after a successful daily run.

## Backup format and retention

`scripts/backup_database.py` runs `pg_dump -Fc` against the live database.
PostgreSQL's custom archive is compressed and consistent while writes continue;
each dump is independent and is restored with `pg_restore`. Filenames follow
the requested `eclipsis-backup-YYYY-MM-DD_HHmmss.sql.gz` pattern. Despite that
suffix, the file is a PostgreSQL custom-format archive, not a gzip-compressed
plain SQL script.

The single daily 03:00 UTC snapshot also supplies the weekly/monthly retention
points: a Sunday snapshot is weekly, and the first available snapshot of each
month is monthly. This avoids creating duplicate full dumps at 03:15 and
03:30. One file can satisfy multiple retention classes; it is deleted only
when no class needs it.

| Class | Selection | Retained |
|---|---|---:|
| Daily | Newest successful backups | 7 |
| Weekly | Newest Sunday backups | 4 |
| Monthly | First available backup in each month, across newest months | 12 |

The database role/cluster globals are not part of `pg_dump`; record the
`POSTGRES_USER`/`POSTGRES_DB` settings in your protected recovery notes and
recreate required roles before restoring if they are not already present.

## Install and configure rclone on the laptop

Use a trusted laptop with a browser, `rclone` (version 1.50 or newer; current
release recommended), OpenSSH `ssh`/`scp`, and network access to the Pi. Install
rclone using its official installation instructions. From the repository root,
run:

```bash
bash scripts/setup_rclone_onedrive.sh
```

The helper opens the interactive `rclone config` wizard. Create:

1. `eclipsis-onedrive`, type **OneDrive**. Complete Microsoft's OAuth flow in
   the laptop browser. For a headless prompt, choose to authorize through the
   browser on this laptop and paste the returned authorization when requested.
2. `eclipsis-crypt`, type **crypt**, underlying remote `eclipsis-onedrive:`.
   Keep standard filename encryption enabled and choose strong password and
   salt values.

The helper verifies both remotes, creates the Eclipsis cloud directory, then
copies the rclone config over SSH to `~/.config/rclone/rclone.conf` on the Pi
with private file permissions. It does not display config contents. Protect
the laptop and Pi config files: they contain OAuth credentials and the crypt
key. Keep the crypt password **and salt** in a separate offline password
manager or recovery document, not only on the Pi, and make sure you can access
that document after losing the Pi. Without the password/salt, the cloud backup
cannot be decrypted.

Verify on the Pi without printing configuration values:

```bash
rclone version
rclone about eclipsis-onedrive:
rclone lsd eclipsis-crypt:
```

The rclone config path may be set explicitly in `.env` with `RCLONE_CONFIG`.
Do not commit `.env`, `rclone.conf`, OAuth tokens, the crypt password, or the
crypt salt. Restrict config permissions (`chmod 600`) and protect any copies
of the config as credentials.

## Pi setup

Run the backup script on the Pi host, in the repository checkout. The
PostgreSQL container is published on localhost port `5433` by default, so
host-run `pg_dump` can reach it without installing rclone in the API container.
Install PostgreSQL client tools compatible with the server major version and
the Python runtime requirements (`python-dotenv`, SQLAlchemy and psycopg).

Copy the new settings from `.env.example` to the Pi's ignored `.env`. Set
`DATABASE_URL` to the actual host port and credentials, for example:

```dotenv
DATABASE_URL=postgresql+psycopg://eclipsis:<URL-encoded-password>@127.0.0.1:5433/eclipsis
BACKUP_DIR=/var/tmp/eclipsis-backups
BACKUP_MAX_BYTES=1073741824
BACKUP_MIN_FREE_BYTES=4294967296
BACKUP_DAILY_RETENTION=7
BACKUP_WEEKLY_RETENTION=4
BACKUP_MONTHLY_RETENTION=12
RCLONE_REMOTE=eclipsis-crypt:eclipsis
RCLONE_CONFIG=/home/pi/.config/rclone/rclone.conf
```

Use the real Compose user/password/database/host port. URL-encode reserved
characters in the password. Keep this `.env` private. Ensure the `BACKUP_DIR`
is on the filesystem you intend to use; it is only a working buffer.

The job refuses to start with less than 4 GiB free, checks the free-space floor
while `pg_dump` runs, and aborts if a dump exceeds the 1 GiB default buffer
limit. It uses a non-blocking lock to prevent parallel runs. A failed upload
leaves the dump locally for retry; the next run retries pending dumps before
making another. The local dump is deleted only after `rclone check` confirms
the uploaded copy. Retention runs only after a verified upload, and deletes
only matching Eclipsis backup names through the configured crypt remote; it
never uses `sync`. A stale failed upload can consume the bounded buffer, so
resolve OneDrive/auth/network failures promptly.

Try one run manually before enabling cron:

```bash
cd ~/eclipsis
python3 -m scripts.backup_database
find /var/tmp/eclipsis-backups -maxdepth 1 -type f -printf '%f %s bytes\n'
rclone lsf --files-only eclipsis-crypt:eclipsis
```

The local backup directory should contain no completed dump after success
(only the small lock file remains). The encrypted remote listing may show
obfuscated names. The script logs start/failure/success messages to the
PostgreSQL `logs` table. It stays quiet on successful cron runs and writes a
generic failure alert to standard error; a non-zero exit status indicates
failure, and cron mails that alert when `MAILTO` is configured.

## Cron schedule and alerting

Set the Pi's system timezone-independent schedule to UTC. A single daily job
at 03:00 UTC creates the full backup; Sunday and first-of-month runs are
automatically eligible for weekly/monthly retention. Do not add separate
03:15/03:30 dump jobs: those would create redundant full archives.

Edit the crontab with `crontab -e` and adjust the checkout path, Python path,
and notification address:

```cron
CRON_TZ=UTC
MAILTO=you@example.net
0 3 * * * cd /home/pi/eclipsis && /usr/bin/python3 -m scripts.backup_database
```

Cron sends job output to `MAILTO` on errors/non-empty output, depending on the
system's mail setup. Configure a working local mail relay or another host
monitor if alerts must be delivered. Also check recent events in the protected
application logs table:

```bash
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT timestamp, level, message FROM logs WHERE logger_name LIKE '\''eclipsis.backup%'\'' ORDER BY timestamp DESC LIMIT 20;"'
```

Because the same database being backed up stores those log records, use cron
mail or independent host monitoring as the failure alert path. Do not rely on
database logs alone to report a database outage.

## Restore to a laptop or a separate test container

Perform a restore drill at least monthly, and after changes to PostgreSQL,
rclone, or this process. Use a laptop or separate PostgreSQL test instance,
not the Pi's production database.

1. Install PostgreSQL client tools and rclone on the laptop. Place a protected
   copy of `rclone.conf` there (or configure the two remotes again). The
   `eclipsis-crypt` remote must have the same password and salt as the Pi.
2. Create a new empty test database and configure a private `DATABASE_URL`
   that points to it. The target role must have permission to create schema
   objects.
3. From the repository root, download, decrypt, and restore the latest copy:

   ```bash
   cd /path/to/eclipsis
   export DATABASE_URL='postgresql+psycopg://restore_user:<password>@127.0.0.1:5432/eclipsis_restore_test'
   python3 -m scripts.restore_database
   ```

   To select an older retained backup, pass its exact (decrypted) backup
   filename: `python3 -m scripts.restore_database eclipsis-backup-YYYY-MM-DD_HHmmss.sql.gz`.
   The script reports completion status and elapsed seconds; the temporary
   downloaded archive is removed when the command exits. It does not use
   `--clean` and is intended for an empty test database.
4. Verify the restored objects and data using `psql`:

   ```sql
   \dt
   SELECT COUNT(*) FROM portfolios;
   SELECT COUNT(*) FROM transactions;
   SELECT COUNT(*) FROM instruments;
   SELECT schemaname, sequencename, last_value FROM pg_sequences
     WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
     ORDER BY schemaname, sequencename;
   ```

   Check representative portfolio/transaction rows against expectations,
   confirm the expected foreign keys/indexes, and verify sequences exist and
   are at least as high as their table IDs. Finally, run the application
   health/database check against the test database if practical.
5. Record the backup filename/date, restore result, elapsed time (RTO
   measurement), table/sequence/data checks, PostgreSQL version, and any
   corrective action in your operations log. Remove the test database and
   temporary laptop credentials safely after the drill.

Never test by restoring over production. The actual restore time from this
drill is the measured RTO; there is no assumed RTO guarantee.

## Commands and troubleshooting

```bash
python3 -m scripts.backup_database --help
python3 -m scripts.restore_database --help
```

| Symptom | Check |
|---|---|
| “Not enough free disk space” | Free at least `BACKUP_MIN_FREE_BYTES`; remove unrelated files only after checking them. |
| Dump exceeds buffer limit | Measure the database/dump, allocate a larger safe buffer or move `BACKUP_DIR` to a suitable disk; do not lower the 4 GiB reserve blindly. |
| Upload/authentication fails | Reauthorize the OneDrive remote on the laptop, copy updated config securely, and retry while the local buffer is available. |
| Restore cannot decrypt | Confirm the laptop config uses the matching crypt password and salt; no provider can recover a lost crypt key. |
| Restore reports existing objects | Create a fresh empty test database and retry. |
| No backup listing | Check `RCLONE_REMOTE`, OAuth access, network connectivity, and the rclone config path. |

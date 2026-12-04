# Runbook: backup, restore drill, real restore (M10-1)

Source: ADR-0019 (checkpoint C1, item 3, first bullet) and `docs/IMPLEMENTATION_PLAN.md` row M10-1. Target: a restore from a
dump plus the CAS in **under 30 minutes** on the PC.

The jobs are compose services behind three profiles in `compose.yaml`: `backup`, `restore-drill` and `restore`. Nothing here
changes, stops or restarts a live service. The Python side is `src/ds_agents/ops/backup.py` (`dsa db backup-verify`,
`dsa db restore-verify`).

## What is backed up, and where

Everything lands under `<DS_AGENTS_HOME>\backups` (`DS_AGENTS_HOME_HOST` in compose, `/srv/dsa/backups` in the containers), never
in the repository:

```
backups\
├─ pg\<stamp>\          one sealed backup; <stamp> = YYYYMMDDTHHMMSSZ, the database clock at the snapshot
│   ├─ dsa.dump         pg_dump --format=custom of the `dsa` database
│   ├─ roles.sql        one idempotent CREATE ROLE <name> NOLOGIN per role (names only, never a password)
│   ├─ counts.tsv       the row count of every user table, in the dump's snapshot
│   ├─ migrations.tsv   core.schema_migrations, in the dump's snapshot
│   ├─ stamp.txt, dump.ok
│   └─ manifest.json    format, stamp, the dump's sha256 and size, migrations, table counts, every CAS blob with its size
├─ pg\.incoming\        the dump step's staging folder; never "latest", never restored
└─ cas\sha256\xx\yy\<sha256>   append-only mirror of the live CAS (blobs are write-once; the mirror is never pruned)
```

- The stamp, the row counts, the migrations rows, the role names and the dump all come from one `REPEATABLE READ, READ ONLY`
  transaction: `pg_dump --snapshot` uses the snapshot that transaction exported. So the manifest's counts are the dump's counts,
  even while the stack keeps writing.
- Only a sealed folder (it has `manifest.json`) is a backup. `backup` keeps the newest dated folders (`--keep`, 14 in compose,
  the TRD's figure) and deletes older ones. The CAS mirror is never pruned.
- **Not covered:** the lake volume (`<stack>_projects`), `workspace\`, `.env` and the checkout. The backups sit on the same
  physical disk as the Docker volumes. Copy `backups\` to another disk for protection against a disk failure.

## Before the first run

- Run every command from the live checkout, with the environment the stack was started with. `DSA_VERSION` must name the image the
  stack runs, and that image must contain this work package. The new `dsa/core` services use `pull_policy: never`: they never build
  or pull an image. Check:
  `docker compose -p dsagents --profile backup run --rm backup dsa db backup-verify --help`, which prints the usage and exits 0.
- Compose variables the jobs use (names only): `DSA_PG_ADMIN_PASSWORD`, `DS_AGENTS_HOME_HOST`, `DSA_VERSION`. No other secret
  reaches these containers. The drill server reuses `DSA_PG_ADMIN_PASSWORD` for its own superuser `dsa_drill`.
- Never run `docker compose ... down -v` for any of this: on project `dsagents` it deletes the live `dsa_pg` and `dsa_cas`.
  Remove the drill's volumes by name (below).

## 1. Backup (non-destructive; run it any time)

```bash
time docker compose -p dsagents --profile backup run --rm backup-dump
time docker compose -p dsagents --profile backup run --rm backup
```

Expected output, exit 0 from each:

```
backup-dump: reading dsa_admin@postgres/dsa into /srv/dsa/backups/pg/.incoming
backup-dump: staged; next: run the backup service

sealed <stamp>: dump <bytes> bytes, <n> tables, <m> migrations, <b> CAS blobs (<new> new)
pruned <older stamp>                      (only when more than --keep backups exist)
```

- `backup-dump` reads the live database over `dsa_core` as `dsa_admin`. It does not wait for postgres or restart it.
- `backup` has no database access. It reads the CAS read-only, copies each blob the mirror lacks and hashes it on the way. It then
  writes `manifest.json` and renames `.incoming` to the stamp.
- A different retention: `docker compose -p dsagents --profile backup run --rm backup dsa db backup-verify --keep <n>`.
- `backup` exits 1 with `a backup newer than the database clock (<stamp>) exists under ...` when a dated folder sorts after
  the new stamp (a clock that ran ahead, or a copied-in folder). Retention and `latest` rank folders by name, so move that
  folder out of `backups\pg\`, then run `backup` again. The staged `.incoming` is kept, so you do not need to dump again.

## 2. Restore drill (non-destructive; the C1 acceptance)

The drill restores into a throwaway server, `drill-db`, which has its own volume `dsa_drill_pg` and no published port. It
copies the blobs into a fresh volume, `dsa_drill_cas`. The live database and the live CAS are never touched. `drill-db` shares
`dsa_core` because M7 §8.2 freezes the networks. Its clients name only `drill-db`, and the restore script refuses any database that
already holds `core.schema_migrations`, which the live one always does.

```bash
time docker compose -p dsagents --profile restore-drill run --rm drill-restore     # starts drill-db and waits until it is healthy
time docker compose -p dsagents --profile restore-drill run --rm drill-verify
```

Both default to `latest`, the newest sealed backup. To drill a given backup, append its stamp to both commands, for example
`... run --rm drill-restore 20261130T101500Z`. Append it also when a backup could be sealed between the two commands.

Expected output, exit 0 from each:

```
restore: backup <stamp> into dsa_drill@drill-db/dsa
restore: pg_restore exit 0

backup <stamp>: dump sha256 ok
database: <m> migrations and <n> table counts equal the manifest
cas: <b> blobs copied, 0 already present, <b> files hash to their names
restore-verify ok
```

What each line proves:

| Check | Where |
|---|---|
| pg_restore exits 0, in one transaction with `--exit-on-error` | `drill-restore`'s exit code and its last line |
| the dump is the one the manifest describes | `dump sha256 ok` |
| `core.schema_migrations` equals the manifest's rows (version, name, checksum) | `database:` line |
| every user table's row count equals the manifest's | `database:` line |
| every CAS file's name equals its sha256, and every manifest blob is present with its size | `cas:` line |

On a difference, `drill-verify` prints each problem on stderr, ends with `restore-verify failed: <k> problem(s)` and exits 1.

Clean up after every drill. A second drill on the same volume stops at `already holds core.schema_migrations`.

```bash
docker compose -p dsagents --profile restore-drill rm -s -f drill-db
docker volume rm dsagents_dsa_drill_pg dsagents_dsa_drill_cas
```

### Time budget

| Step | Budget |
|---|---|
| `backup-dump` | 5 min |
| `backup` (first run copies the whole CAS; later runs copy new blobs only) | 5 min |
| `drill-restore` (includes drill-db's first start) | 10 min |
| `drill-verify` (copies and hashes every blob) | 10 min |
| **Total** | **under 30 min** |

If a step exceeds its budget, record the dump size and the blob count and bytes from the manifest in the log below. These are the
two quantities that drive the time.

### Drill log

Filled in by whoever runs the drill, with the `time` figures and the output lines above.

| Date | Backup stamp | Dump size | Blobs | backup-dump | backup | drill-restore | drill-verify | Total | Result |
|---|---|---|---|---|---|---|---|---|---|
| 2026-11-30 | 20261130T021811Z | not recorded | not recorded | not recorded | not recorded | not recorded | not recorded | not recorded | passed (DECISIONS L-167) |

## 3. Real restore (destructive: the owner's go first)

Use this when the live `dsa_pg` or `dsa_cas` volume is lost or corrupt. Everything written after the backup's stamp is lost, and so
is every blob stored after it. Drill the chosen backup first (section 2) unless the drill log already shows it green.

1. Stop the writers (postgres stays up):
   `docker compose -p dsagents stop gateway orchestrator api sandboxd cloudflared`
2. **Only if the database is lost.** Replace the volume with an empty one, then start postgres and wait for `healthy`:

   ```bash
   docker compose -p dsagents rm -s -f postgres
   docker volume rm dsagents_dsa_pg                 # the owner's go; irreversible
   docker compose -p dsagents up -d postgres
   docker compose -p dsagents ps postgres           # until (healthy)
   docker compose -p dsagents --profile restore run --rm restore-db            # or: ... restore-db <stamp>
   ```

   Expected: `restore: backup <stamp> into dsa_admin@postgres/dsa`, then `restore: pg_restore exit 0`, and exit 0. On a
   database that is not empty it refuses with exit 1 and changes nothing.
3. Restore and verify the blobs. Use the same stamp as step 2 when one was given. `restore-cas` never overwrites a blob that is
   already there. So for a corrupt CAS, remove the volume first; compose then creates an empty one:

   ```bash
   docker compose -p dsagents rm -f orchestrator sandboxd api     # only for a corrupt CAS: the volume's holders
   docker volume rm dsagents_dsa_cas                              # only for a corrupt CAS; the owner's go
   docker compose -p dsagents --profile restore run --rm restore-cas           # or: ... restore-cas <stamp>
   ```

   Expected: as in `drill-verify`, with `copied` and `already present` adding up to the manifest's blob count. If only the CAS
   was restored, the database has moved on since the backup, so the `table` lines name the newer rows and the command exits 1.
   In that case only the `blob` and `cas:` lines decide.
4. Only if the database was restored: the restore creates the service roles `NOLOGIN`. Give them their logins again with
   `dsa secrets logins` (it reads the passwords from `.env`, as at setup). Then check the schema:
   `docker compose -p dsagents run --rm migrate` should print `nothing to apply`.
5. Start the stack: `docker compose -p dsagents up -d`, then `docker compose -p dsagents ps` until every service is healthy, and
   check `/status` from Telegram.

Budget: the same as the drill (under 30 minutes), plus the stack's start.

## Not verified before the first live run

These parts were written without running Docker. Only their structure was checked: `tests/ops/test_compose_backup.py` parses
`compose.yaml`, and `tests/ops/test_backup.py` and `tests/ops/test_cli_db_backup.py` cover the Python side on temp folders with a
fake PostgreSQL. The first drill is their test:

- the psql script of `backup-dump`: `\gset`, `\setenv`, `\qecho` and `\o` into the staging folder, and `\!` running pg_dump with
  the exported snapshot;
- `COUNTS_SQL` (`query_to_xml` per table) on the live schema;
- the restore script's role file, applied with `ON_ERROR_STOP`, then `pg_restore --single-transaction` on PostgreSQL 17 with
  pgvector;
- uid 10001 writing to the `backups` bind mount on Docker Desktop;
- `run --rm drill-restore` starting `drill-db` and waiting for its healthcheck.

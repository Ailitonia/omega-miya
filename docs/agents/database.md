# Database Migrations (Alembic)

- Schema versions are managed by Alembic (`alembic.ini`, `alembic/versions/`). Until the 2.0 release (while on the
  `dev-2.0-database-breaking` line) the baseline revision (`69d603c01e0e_init_baseline_20260828`) MAY be edited
  in place for breaking schema changes (see `8ec0c16d`, `db385e29`); editing the baseline does not re-run it on
  databases already stamped at head, so every existing database (including the shared dev/test one) must be rebuilt
  afterwards: `python bot.py --database-downgrade base && python bot.py --database-upgrade-to-head`, or drop and
  re-create the database. After the 2.0 release the baseline is locked - never edit it; add new revisions instead.
- On startup (`src/database/helpers.py`), the bot runs `check_migration_state()` first: safe states (`FRESH`,
  `UPGRADABLE`, `UP_TO_DATE`) proceed to an automatic upgrade to head followed by a post-migration re-check; unsafe
  states (`UNSTAMPED_DATABASE`, `UNKNOWN_REVISION`, `MULTIPLE_*`) abort startup with remediation guidance.
- Manage migrations through the CLI wrappers instead of calling `alembic` directly:
    - `python bot.py --database-check` - show current/head revisions and check for pending upgrades.
    - `python bot.py --database-upgrade-to-head` / `--database-upgrade <rev>` - upgrade the database.
    - `python bot.py --database-downgrade <rev>` - downgrade the database.
    - `python bot.py --database-revision <message>` - autogenerate a new revision after changing `schema.py`.
    - `python bot.py --database-stamp <rev>` - manually mark the database version (e.g. align an unstamped database).

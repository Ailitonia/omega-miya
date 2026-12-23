# Architecture

## Project Overview

Omega-Miya is a multi-platform chatbot built on [NoneBot2](https://github.com/nonebot/nonebot2). It supports OneBot V11,
Telegram, and Console adapters, and uses an async SQLAlchemy ORM layer with Alembic migrations over
MySQL/PostgreSQL/SQLite backends.

- **Language**: Python >= 3.12
- **Entry Point**: `bot.py` - thin launcher that delegates to `src/cli`. Use `python bot.py` (defaults to `--run`
  when invoked without arguments) or `python bot.py --run` to start the bot; the
  `--database-*` commands manage schema migrations (see `docs/agents/database.md`); `--tool-execute
  <module>[:<func>]` runs an entry function of a module under `tools/` (defaults to `main` when `<func>` is omitted).
- **Package Manager**: Poetry (see `pyproject.toml`)
- **Config**: `.env` -> `.env.<ENVIRONMENT>` loaded by NoneBot2/Pydantic

## Main Modules

- `bot.py` - thin launcher; parses CLI arguments via `src/cli` and dispatches to the matching handler.
- `src/cli` - command-line interface.
    - `command.py` - argparse parser definition and the `CliQueryArguments` pydantic model.
    - `handler.py` - command dispatch. `run_bot` sets up logging, calls `nonebot.init()`, registers adapters
      conditionally from config (OneBot V11 / Telegram / Console), and loads `src/service` then `src/plugins`.
- `src/compat.py` - compatibility helpers, e.g. pydantic v2 URL `TypeAdapter`s and reusable `type` aliases.
- `src/exception.py` - `OmegaException` base class and the project exception hierarchy.
- `src/resource.py` - resource path abstraction. Defines `BaseResource` (plus `AnyResource`, `DataResource`,
  `LogFileResource`, `StaticResource`, `TemporaryResource`) and the optional file-hosting `BaseResourceHostProtocol`,
  along with pathvalidate-based, Unicode-preserving filename and directory name sanitization helpers
  `custom_sanitize_filename` / `custom_sanitize_dirname`, with deterministic hashes and UTF-8 byte-length limits.
- `src/database` - database layer.
    - `config.py` - reads `DATABASE` env and builds the SQLAlchemy async URL.
    - `connector.py` - creates `AsyncEngine` and `async_sessionmaker` on import.
    - `schema_base.py` - declarative base with constraint naming conventions.
    - `schema.py` - ORM table models.
    - `model.py` - DAL base classes (`BaseDataAccessLayer`, `BaseDataOutModel`).
        - `types.py` - cross-dialect column type variants (e.g. `IndexInt`).
        - `migrate.py` - Alembic command wrappers and the `check_migration_state()` safety check (`MigrationStatus`).
        - `internal/` - DALs (data access layers) for bot, entity, plugin, sign-in, subscriptions, etc.
        - `helpers.py` - startup hook runs the migration safety check and auto-upgrade (aborts startup on unsafe
          states);
          also provides session context utilities and the `DATABASE_SESSION` dependency. `database_session()` creates an
          exclusive `AsyncSession` per call (no cross-context sharing); to share one transaction, pass the session
          explicitly (DAL constructors accept a `session` argument).
- `src/service` - core services.
    - `omega_base` - core entity and platform abstraction layer, split into three parts:
        - `interface.py` - `OmegaEntityInterface` / `OmegaMatcherInterface`, the unified interfaces for invoking
          platform bot APIs outside Event/Matcher contexts.
        - `internal/` - `OmegaEntity` (DB-backed entity wrapper), the platform adapter registry
          (`ENTITY_TARGET_REGISTER` / `EVENT_DEPEND_REGISTER` over the `BaseEntityTarget` / `BaseEventDepend` base
          classes), online-bot tracking (`get_online_bots`), and custom bot lifecycle events.
        - `middlewares/` - per-platform implementations of those base classes (`console`, `onebot_v11`, `telegram`)
          that adapt nonebot adapters and their events onto the unified interfaces.
    - `omega_processor` - unified event/run pre- and post-processing, organized under `universal/` by concern (plugin
      manager, permission, cooldown, cost, rate limiting, history, statistic, friendship, cancellation).
    - `omega_api` - FastAPI sub-app mounting and HMAC-signed router utilities.
    - `omega_global_cache` - memory + DB-backed cache.
    - `omega_multibot_support` - multi-protocol bot tracking and response de-duplication.
    - `omega_message_context` - message context manager (`manager.py`) plus custom depends for extracting artwork
      data from messages (`custom_depends/`).
    - `omega_file_host` / `omega_short_link` - auxiliary HTTP services (file hosting, short links).
    - `apscheduler` - scheduled-job wrapper.
    - `artwork_proxy` / `artwork_collection` - artwork-site proxy and local collection DB.
    - `onebot_v11_addition_event_patch` / `onebot_v11_self_sent_patch` - adapter behavior patches.
- `src/params` - NoneBot dependency injectors, handlers, rules, and reusable templates.
    - `depends/` - built-in `Annotated` sub-dependencies, split by concern and re-exported via `__init__.py`:
      `dal.py` (one alias per DAL, e.g. `ENTITY_DAL`, wrapping `BaseDataAccessLayer.dal_dependence`),
      `entity.py` (entity/matcher interface aliases `EVENT_*` / `USER_*` built on `OmegaMatcherInterface.depend`),
      `handler.py` (`state_plain_text`). The former `entity_depends/` half-migrated files and the
      `depends_tmp.py` scratchpad were removed; the pre-refactor expanded API (`EVENT_MATCHER_INTERFACE`,
      `get_entity_interface*`, etc.) was intentionally dropped, and downstream callers in `src/plugins/**`
      are migrated separately.
    - `handler.py` / `permission.py` / `rule.py` - reusable handlers, permission checks, and matcher rules.
    - `template/subscription_manager` - reusable subscription-manager template (manager + handlers); the
      command factory (`SubscriptionHandlerFactory`) registers one `on_alconna` matcher per subscription
      type with `Subcommand` command groups and `matcher.prompt()`-driven interaction flows.
- `src/utils` - external API clients and helpers: `bilibili_api`, `pixiv_api`, `weibo_api`, `booru_api`, `openai_api`,
  `nhentai` / `comic18`, `image_searcher`, `image_utils`, `omega_requests` / `omega_common_api`, `crypto`, etc.
- `src/plugins` - business plugins. Naming convention: `omega_*` are core/meta plugins, `onebot_v11_*` are OneBot
  V11-specific, and the rest are platform-agnostic.
- `alembic/` + `alembic.ini` - database migration scripts; the baseline revision policy is described in
  `docs/agents/database.md`.
- `tools/` - standalone utility scripts (artwork downloader, old-version data migration, artwork rating GUI, etc.).
- `tests/` - pytest suite (see `docs/agents/testing.md`): `test_001_database` (migration state check, database init,
  per-table DAL CRUD, DAL execute), `test_002_core` (compat, resource, apscheduler, event patches, omega services,
  `OmegaEntity`, omega_base internals), `test_003_web` (HTTP client layer, external API clients, artwork proxy -
  against the local uvicorn test server), `test_004_utils` (crypto: key derivation, AES/ChaCha20 modes,
  authenticated envelopes), and `test_009_cli` (CLI `--tool-execute` entry, `extra_args` positional parsing and
  pass-through).
- `docs/` - documentation assets and agent guides: `agents/` holds task-specific project guidance; `img/` holds
  images referenced by the README; `reference/` holds curated reference tutorials (see `docs/agents/reference.md`).

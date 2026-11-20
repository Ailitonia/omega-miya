# Reference Documentation

Curated reference material lives under `docs/reference/`; consult the relevant document before working on each area:

- Testing: `k.1.1-pytest_fastapi_tutorial.md` (pytest basics with async FastAPI),
  `k.1.2-nonebot2_testing_tutorial.md` (unit-testing a NoneBot2 + SQLAlchemy project, mirrors this repo's setup),
  `g.1.3-nonebug_tutorial.md` (nonebug usage and best practices).
- Database: `k.2.1-sqlalchemy_async_tutorial.md` (async SQLAlchemy 2.0 patterns),
  `k.2.2-alembic_migration_tutorial.md` (Alembic versioned migrations),
  `k.2.3-nonebot2_alembic_startup_tutorial.md` (startup-time auto-migration, the approach implemented in
  `src/database/helpers.py`).
- Command/message handling: `g.3.1-learning_alconna.md` (nonebot-plugin-alconna source-level notes) and
  `g.3.2-alconna_tutorial.md` (developing plugins on alconna/uniseg, as used across `src/service` and
  `src/plugins`).

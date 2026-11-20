# Omega-Miya AGENTS.md

## Project Overview

Omega-Miya is a multi-platform chatbot built on NoneBot2, with OneBot V11, Telegram, and Console adapters,
async SQLAlchemy, and Alembic migrations over MySQL/PostgreSQL/SQLite.

## Code Style Guidelines

- Python 3.12+ syntax; use type hints throughout.
- Linting (enforced): code must pass `ruff check` (rules configured in `pyproject.toml`) - this is the only
  mandatory style gate.
- Formatting (not enforced): `ruff format` is not used - do not run it over existing code. The codebase follows
  PyCharm's hanging-indent style (double-indent continuation lines), which differs from `ruff format` output;
  match the surrounding code style instead.
- Line length: 120 characters.
- String quotes: single quotes for inline strings.
- Imports: sorted and grouped; `E402` ignored for NoneBot adapter conditional imports.
- Follow existing patterns:
    - Pydantic v2 models.
    - Async SQLAlchemy 2.0.
    - NoneBot2 matcher/dependency patterns.
    - Place plugin business logic in `command.py`, `data_source.py`, `helpers.py`, etc.

## Project Guides

- **Architecture**: Read `docs/agents/architecture.md` for CLI commands, module responsibilities, and
  service/plugin layout.
- **Database**: Read `docs/agents/database.md` before schema or migration work, or when using the database CLI.
  It covers the baseline-revision policy and startup migration safety checks.
- **Testing**: Read `docs/agents/testing.md` before writing or running tests. It covers the shared event loop,
  nonebug flows, database isolation, patching, and local HTTP servers. Tests use the real database configured by
  `.env.test`; never point the test environment at a production database.
- **References**: Read `docs/agents/reference.md` to select the curated guide relevant to testing, database, or
  command/message-handling work.
- **Security**: Read `docs/agents/security.md` when handling secrets, exposed HTTP endpoints, adapter patches,
  or external content. Secrets live in `.env` and must never be committed.

## Agent skills

### Issue tracker

Issues and specs are tracked in GitHub Issues for `Ailitonia/omega-miya` using `gh`. See
`docs/agents/issue-tracker.md`.

### Triage labels

The five canonical triage roles use their default label names. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: a root `GLOSSARY.md` and `docs/adr/`. See `docs/agents/domain.md`.

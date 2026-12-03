# Tasks 00 - Foundation

**Feature**: `001-platform-v1`

- [x] T001 Rebrand package, README, `.env.example`, `DECISIONS.md`, `RUNBOOK.md` for Signal Trader.
- [x] T002 Add `.editorconfig`, `.gitattributes`, `.gitleaks.toml`, license notice and pre-commit hooks.
- [x] T003 Configure ruff, mypy, pytest markers and coverage for the new feature.
- [x] T004 Add `docker/Dockerfile`, `docker/compose.yml`, `docker/compose.dev.yml` and a migration service.
- [x] T005 Add `.github/workflows/ci.yml` with backend, frontend, migration and image jobs.
- [x] T006 Add `Makefile` targets: bootstrap, dev, test, lint, typecheck, build, up, down.
- [x] T007 Add `scripts/gen_master_key.py`, `scripts/seed.py`, `scripts/healthcheck.py`.
- [ ] T008 Verify a clean clone with `uv sync`, `npm ci`, `alembic upgrade head`.

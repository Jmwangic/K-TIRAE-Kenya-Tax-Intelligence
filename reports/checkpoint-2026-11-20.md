# K-TIRAE Project Checkpoint

## Status date

2026-11-20

## Current position

The project remains a synthetic-data prototype. This checkpoint records verification of `main` at commit `3b8427f293399c949306aede43fda027b05090bd` and documents how to reproduce a local setup on another Windows device. It is not approval for production use, real taxpayer data, or automated tax decisions.

## Verification completed

- Local full test suite: **49 passed** on Python 3.13.14; one non-blocking Starlette/AnyIO deprecation warning.
- GitHub Actions CI for the current commit completed successfully: [view run](https://github.com/Jmwangic/K-TIRAE-Kenya-Tax-Intelligence/actions/runs/42035767089).
- Local API smoke tests for `/health`, `/summary`, `/findings`, `/risk-results`, and `/duplicate-invoices` all returned HTTP 200. Health confirmed its database connection.
- Live Render read-only smoke tests for `/health`, `/summary`, `/`, `/findings`, `/risk-results`, `/duplicate-invoices`, `/timing-gaps`, `/sales-mismatches`, `/invoices`, and `/taxpayers/search?q=Northstar` all returned HTTP 200. The summary showed 3 synthetic taxpayers and 4 findings.
- Render's `/admin/session` reports that first-administrator setup is no longer required. No administrator identity or credentials were accessed or recorded.
- Local `main` matched `origin/main`, and the worktree was clean before this checkpoint and documentation update.
- Docker image/build startup remains unverified because Docker Desktop's engine is unavailable in this environment.

## Portability

- The README now documents a fresh Windows setup using Docker Compose for a PostgreSQL 16 database initialized from all five migrations and synthetic seed data.
- The database volume, local administrator account, and generated session/setup secrets are machine-local; they are not saved in Git. A second device should create its own local database and fresh secrets.
- The deployed Render service remains separately accessible for read-only review; its database is not a portable backup of the local development database.

## Outstanding risks and next actions

1. **Database continuity:** the previous checkpoint says the replacement free Render database is scheduled to expire on 2026-11-24. Export and securely retain a backup, then plan and verify a restore drill before expiry.
2. **Docker validation:** run the documented fresh-device Docker Compose setup and tests when Docker Desktop is available.
3. **Domain validation:** have a tax-domain reviewer confirm thresholds, duplicate-invoice scope, and reconciliation matching assumptions before representing them as operational rules.
4. **Deferred hardening:** add coverage for rollback when audit persistence fails, broader input boundaries, browser accessibility/responsiveness, and database recovery.

## Safety boundary

All verification used synthetic test data or read-only public endpoints. A passing test suite and healthy demo do not establish suitability for operational use. Keep human review and synthetic-data safeguards in place.

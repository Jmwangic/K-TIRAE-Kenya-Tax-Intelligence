# KRA Tax Anomaly Detection

First milestone: reconcile eTIMS invoices against customs imports and withholding records in PostgreSQL.

## Delivery plan

The five-week K-TIRAE delivery plan, acceptance criteria, risks, and two-hour checkpoint format are in [PROJECT_PLAN.md](PROJECT_PLAN.md). Weekly reports are stored in [reports/](reports/), using [WEEKLY_REPORT_TEMPLATE.md](WEEKLY_REPORT_TEMPLATE.md).

The repository includes a GitHub Actions workflow that creates or updates a progress-checkpoint issue every two hours in UTC. The reminder does not update repository files or represent completed work. Record actual evidence, test results, blockers, and next actions in the active weekly report.

The tracked project brief is [docs/K-TIRAE-project-brief.docx](docs/K-TIRAE-project-brief.docx). Its implementation notes and change procedure are in [docs/README.md](docs/README.md).

The brief-aligned database extensions are applied by [db/004_brief_compliance.sql](db/004_brief_compliance.sql), [db/005_admin_audit.sql](db/005_admin_audit.sql), and [db/006_executive_accounts.sql](db/006_executive_accounts.sql). They add tax returns, compliance findings, administrator and executive accounts, and append-only change history. Dashboard access requires sign-in. Administrators can search and inspect taxpayer/invoice-level records, edit invoices and case reviews, and view the audit log. Executives receive an aggregate-only portfolio overview; detailed record APIs are administrator-only. Taxpayer self-service accounts are not implemented; dashboard records are synthetic only.

## Scope

This starter slice includes:

- taxpayer, eTIMS invoice, customs import, and withholding tables;
- a reconciliation view using `FULL OUTER JOIN`;
- window-function checks for invoice timing gaps and repeated invoice numbers;
- seed data with one deliberate amount mismatch and one duplicate invoice number.

## Run locally

The simplest reproducible setup on Windows is Docker Desktop plus Python 3.13 or later. Docker Compose starts a local PostgreSQL 16 database and initializes it with all six SQL files in `db/`; the database contains synthetic seed data only.

From a fresh clone, run these commands in PowerShell:

```powershell
docker compose up -d postgres
docker compose exec postgres pg_isready -U kra_app -d kra_anomaly
docker compose exec -T postgres psql -U kra_app -d kra_anomaly -f /docker-entrypoint-initdb.d/006_executive_accounts.sql

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

$env:ADMIN_SESSION_SECRET = (& .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))")
$env:ADMIN_SETUP_TOKEN = (& .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))")
Write-Host "First-administrator setup token: $env:ADMIN_SETUP_TOKEN"
powershell -ExecutionPolicy Bypass -File .\scripts\start_api.ps1
```

Keep this PowerShell window open while the API runs. In a browser, open `http://127.0.0.1:8001` and use the one-time setup form and token to create the first administrator. Keep the token private. These locally generated secrets are not saved to the repository; generate new ones on each device.

Run the test suite after the database is ready:

```powershell
.\.venv\Scripts\python.exe -m pytest -vv -ra --tb=short
```

To stop the API, press Ctrl+C in its window. To stop PostgreSQL without removing its local data volume:

```powershell
docker compose down
```

The Docker volume and any local administrator account stay on that device and are not included in Git. A new device gets its own synthetic database from the migrations and seed data. Never put real taxpayer data, passwords, or generated secrets in the repository.

## API layer

The project also includes a minimal FastAPI service exposing the anomaly results.

Start the API as shown above, then query it:

```powershell
Invoke-WebRequest http://127.0.0.1:8001/health
Invoke-WebRequest http://127.0.0.1:8001/findings
Invoke-WebRequest http://127.0.0.1:8001/duplicate-invoices
```

The seed data is synthetic and must not be used for operational decisions. For local use, set `ADMIN_SESSION_SECRET` and `ADMIN_SETUP_TOKEN` to separate random values of at least 32 characters before starting the API. First-administrator setup is available at the sign-in page only until the initial account is created. Sign in as an administrator to create named administrator accounts or read-only executive accounts; share initial passwords securely. Sign-in roles are determined by the stored account and cannot be selected by the user. Taxpayer sign-in/self-service is not part of this release.

Render generates both secrets as private environment values. Retrieve `ADMIN_SETUP_TOKEN` from the service's environment settings for first-admin setup and keep it private. The session cookie is HTTP-only, SameSite strict, and secure on Render. Audit entries cover changes made through this application; database owners with direct SQL access can still bypass application identity, so restrict database credentials and backups appropriately. The change-history table rejects ordinary update, delete, and truncate operations.

## Share a live demo

The repository includes [render.yaml](render.yaml) and [Dockerfile](Dockerfile) for deploying a reviewable synthetic-data dashboard on Render.

1. Create or sign in to a Render account.
2. Choose **New > Blueprint** and connect `Jmwangic/K-TIRAE-Kenya-Tax-Intelligence`.
3. Deploy the blueprint. It creates a web service and a PostgreSQL database, applies the six SQL migration files at startup, and exposes the dashboard at a public Render URL. Dashboard records still require an administrator or executive login.
4. Share the generated HTTPS URL with reviewers.

The public demo must use synthetic data only. Do not add real taxpayer records, production credentials, or unrestricted production integrations. The free Render database/service may sleep or expire, so use this as an academic review environment rather than an operational deployment.

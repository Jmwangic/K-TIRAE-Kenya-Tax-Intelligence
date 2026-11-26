# Brief Coverage Matrix

| Brief requirement | Repository implementation | Status |
| --- | --- | --- |
| Taxpayer master data | `core.taxpayer` | Complete |
| eTIMS-style invoices | `source.etims_invoice` | Complete |
| Tax returns | `source.tax_return`, seeded by `db/004_brief_compliance.sql` | Complete |
| Sales mismatch | `audit.sales_mismatches`, threshold documented as a prototype assumption | Complete |
| Duplicate invoice detection | `audit.duplicate_invoice_numbers` and `audit.risk_results` | Complete |
| Explainable 0-100 risk score | `audit.risk_results` with points and reasons | Complete |
| Data-quality indicators | `audit.data_quality_findings` | Prototype coverage |
| Dashboard summary metrics | `/summary` includes taxpayers, flagged taxpayers, and sales variance | Complete |
| Taxpayer search | `/taxpayers/search` and dashboard search table show PIN, business, sales, variance, risk, and review status | Complete |
| Case review status/comments | `audit.case_review` and `PATCH /case-reviews/{taxpayer_id}` | Prototype coverage |
| eTIMS invoice correction history | `GET /invoices`, administrator-only `PATCH /invoices/{invoice_id}`, and `audit.admin_change_log` with changed fields and before/after values | Implemented for changes through the application |
| Named administrator sign-in | `core.administrator`, signed HTTP-only session cookie, one-time token-gated first-admin setup | Implemented for application access |
| Role-specific internal dashboard access | Stored administrator/executive accounts; administrator-only detailed record APIs, mutations, and audit; executive aggregate-only overview | Implemented; taxpayer self-service is deferred |
| Administrator change history | `audit.admin_change_log` captures actor and before/after case-review values; database trigger rejects update/delete/truncate | Implemented for changes through the application; privileged direct database edits remain outside attribution |
| Synthetic/anonymised data safeguards | Seed data and source governance documentation | Complete |
| Production KRA integration | Explicitly excluded | Not in scope |

The input VAT check remains a demonstration data-quality indicator and is not presented as official KRA policy.
# Backend verification

## Step 6 — 2026-12-06

- Installed pinned `fsrs==6.3.4`; `pip check` reports no broken requirements.
- Applied `exercises.0004`, `recalls.0001` and `recalls.0002` to the configured local PostgreSQL database. No content backfill was performed.
- `manage.py check`: no issues; migration dry run: no changes detected. Applied migration history verified.
- Full `manage.py test --noinput`: **204 tests, OK**, 6.595 seconds. This includes 48 recall tests plus all 156 existing tests. PostgreSQL constraints/concurrency and controlled clocks are exercised; no paid OpenAI requests.
- The full run exposed a nondeterministic exercise-selection tie; fewer completed evaluations now breaks assignment ties, improving variation.
- New tests cover ratings/aggregation, persisted FSRS steps, lapse counts, rollback/retry, overlapping completions, idempotent creation, history immutability, deletion, timezone/DST boundaries, ownership, request limits and bounded query counts.
- `git diff --check`, Python compilation, dependency consistency and OpenAPI syntax lint: passed.
- `Revio Recalls` collection lint: 8 files, zero errors/warnings. `Recall Auth Smoke`: 7 files, zero errors/warnings. Existing `Revio Practice`: 8 files, zero errors/warnings.
- Live localhost unauthenticated smoke: **7 requests, 7 assertions, 0 failures**, exit 0, with `--no-report-events`. Reports are in `recall-auth/`. This proves authentication only; authenticated workflows are verified in Django API tests.
- Postman CLI sign-in verified on follow-up. Both new collections passed lint again (8 and 7 files, zero errors/warnings). Specification validation reported no issues, but API Governance is unavailable on the current plan (Enterprise required), so governance rules were not evaluated. Context Graph ask `01a24aab-863e-7660-8352-09be21a8670c` completed and reported an empty team graph: no indexed repositories/workspaces, no consumer evidence or citations. Organization-wide compatibility therefore remains unverified. No cloud publication was performed.
- Temporary development server stopped after verification. Local Docker/PostgreSQL was started for migrations/tests.

Rerun the authentication smoke with Django running on port 8765:

```sh
postman collection run 'postman/collections/Recall Auth Smoke' \
  --env-var 'baseUrl=http://127.0.0.1:8765' --no-report-events \
  --output /tmp/revio-recall-auth
```

See [recall integration documentation](../recalls.md) for API examples and manual
workflow verification. Historical replay and notification delivery remain outside this step.

## Step 5 — 2026-12-04

- Configured local PostgreSQL: migration `exercises.0003_reviewsession_reviewsessionexercise_and_more` applied successfully.
- `manage.py check`: no issues.
- `manage.py makemigrations --check --dry-run`: no model changes detected.
- Complete `manage.py test --noinput`: **148 tests, OK**, 4.587 seconds. This includes existing auth/source/knowledge/generation checks and 36 new practice checks. OpenAI requests are mocked. Constraint and thread concurrency tests use PostgreSQL, not SQLite.
- `git diff --check` and Python compile checks: passed.
- OpenAPI syntax lint: no issues. Full Postman governance lint requires login and was not run successfully.
- Both local collections lint: 8 request files each, zero errors/warnings.
- Live localhost unauthenticated smoke: 8 requests, 8 assertions, zero failures, exit 0. Exact run reports are in `practice-auth/`. This verifies authentication only; authenticated workflows are exercised in Django API tests.
- `manage.py evaluate_recall_quality` without opt-in: correctly refused before any provider call. No paid OpenAI integration/quality evaluation was executed.
- Postman cloud init/skill status could not reach identity/skills services (DNS). No workspace binding or artifact publication was completed. Local contracts, saved requests and reports are available without cloud setup.

To rerun the live smoke test, start Django on `127.0.0.1:8765`, then:

```sh
postman collection run 'postman/collections/Practice Auth Smoke' --no-report-events --output /tmp/revio-practice-auth
```

See `docs/practice.md` for authenticated manual integration and optional paid quality checks.

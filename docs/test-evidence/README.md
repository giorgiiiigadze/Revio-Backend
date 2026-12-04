# Step 5 verification — 2026-12-04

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

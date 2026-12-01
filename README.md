# Revio authentication backend

A Django 5.2 LTS / Django REST Framework API for a native SwiftUI client. PostgreSQL is required. Authentication uses Django password hashing and validation, an email-only custom `AbstractUser`, and Simple JWT. No application features or social authentication are included.

## Local setup

Requires Python 3.12+ and PostgreSQL (or Docker Compose).

```sh
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -c 'import secrets; print(secrets.token_urlsafe(64)); print(secrets.token_urlsafe(64))'
```

Copy the two generated values into `DJANGO_SECRET_KEY` and `JWT_SIGNING_KEY` in `.env`. Keep the keys distinct and private. The example database credentials are for local development only.

```sh
docker compose up -d --wait db
python manage.py migrate
python manage.py runserver
```

Alternatively, create a PostgreSQL database and role yourself and set `DATABASE_URL`. The custom user model and its initial migration are already included; do not migrate a default Django user model first. Email addresses are trimmed and lowercased; PostgreSQL also enforces case-insensitive uniqueness.

## API

All requests and responses use JSON. Send `Content-Type: application/json`. Routes include trailing slashes.

| Method | Endpoint | Request / authorization | Success |
| --- | --- | --- | --- |
| POST | `/api/auth/register/` | `email`, `password`; optional `first_name`, `last_name` | 201: user information |
| POST | `/api/auth/login/` | `email`, `password` | 200: `access`, `refresh` |
| POST | `/api/auth/token/refresh/` | `refresh` | 200: new `access`, new `refresh` |
| POST | `/api/auth/logout/` | Bearer access token and `refresh` | 204: empty body |
| GET | `/api/auth/me/` | Bearer access token | 200: user information |

User responses contain `id`, `email`, `first_name`, `last_name`, and `date_joined`. Registration creates an account; call login afterward to obtain tokens. Example login:

```sh
curl -X POST http://127.0.0.1:8000/api/auth/login/ \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"your-password"}'
```

For authenticated requests, send `Authorization: Bearer <access>`. Access tokens last 5 minutes. Refresh tokens last 7 days and rotate on every successful refresh, extending the refresh lifetime. The submitted refresh token is blacklisted. Replace **both** stored tokens after refreshing, and serialize refresh requests in the iOS client. Keep tokens in iOS Keychain and remove them after logout or a terminal refresh failure. Use HTTPS outside local development.

Logout requires a valid access token and the current refresh token for that user. If the access token has expired, refresh first and submit the newly issued pair. Logout revokes only the submitted refresh token; an issued access token remains valid for its remaining 5-minute lifetime. Other device sessions remain active. Invalid, expired, or previously blacklisted logout tokens return 400; unauthenticated logout returns 401.

Validation failures return 400 with field error arrays. Invalid credentials, inactive accounts, and invalid refresh/access tokens return 401. Authentication endpoints return 429 with `Retry-After` when throttled. Login uses a generic invalid-credentials response. Registration reports duplicate email addresses, which reveals whether an account exists.

## Tests and checks

Use a local PostgreSQL role with permission to create a test database. Django creates and destroys `test_<database name>`; never point tests at production credentials.

```sh
python manage.py test
python manage.py check
python manage.py makemigrations --check --dry-run
```

Tests cover all five endpoints, password validation/hashing, email normalization and database uniqueness, inactive accounts, malformed/expired tokens, rotation/replay, logout ownership, permissions, and rate limiting.

## Deployment notes

- Set `DJANGO_DEBUG=False`, configure `DJANGO_ALLOWED_HOSTS`, provide production database credentials and strong secrets. HTTPS redirects and secure cookies are enabled when debug is false. Run `python manage.py check --deploy` with deployment settings.
- Use a production WSGI/ASGI server, configure HTTPS at the reverse proxy, and apply migrations as a release step. If TLS terminates at a proxy, configure Django's proxy HTTPS setting only for a trusted proxy that strips incoming spoofed headers. Configure HSTS once HTTPS works correctly.
- DRF throttles registration to 5/hour, login to 10/minute, refresh and logout to 30/minute. Anonymous throttling uses client IP; authenticated logout uses user ID. The default in-memory cache applies limits per process and is suitable for local development. Configure a shared cache for multiple workers and enforce additional rate limits at the proxy/API gateway. DRF throttles are approximate and do not prevent distributed brute-force attacks.
- `NUM_PROXIES=0` trusts the direct remote address. Set the exact trusted proxy count for your network before deploying; otherwise clients behind the proxy share one limit. Never trust arbitrary forwarded IP headers.
- Schedule `python manage.py flushexpiredtokens` daily to remove expired outstanding/blacklisted tokens.
- Email verification, password reset, and account recovery are outside this initial scope.

Implementation references: [Django custom users](https://docs.djangoproject.com/en/5.2/topics/auth/customizing/), [Simple JWT settings](https://django-rest-framework-simplejwt.readthedocs.io/en/stable/settings.html).

# Revio backend

A Django 5.2 LTS / Django REST Framework API for a native SwiftUI client. PostgreSQL is required. Authentication uses Django password hashing and validation, an email-only custom `AbstractUser`, and Simple JWT. Includes private source materials and a read-only knowledge API. AI processing supports text and learning prompts. Social authentication is outside the current scope.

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

Responses use JSON. Send `Content-Type: application/json` for JSON requests; PDF uploads use multipart form data. Routes include trailing slashes.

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


## Source materials and knowledge

Run `python manage.py migrate` after updating. The root-level `sources` and `knowledge` apps add UUID-based content models; no additional dependencies are required. All endpoints below require `Authorization: Bearer <access>` and trailing slashes.

| Method | Endpoint | Behavior |
| --- | --- | --- |
| POST | `/api/sources/` | Submit material; returns 201 with `pending` status |
| GET | `/api/sources/` | List own materials |
| GET | `/api/sources/{id}/` | Retrieve own material and processing status |
| DELETE | `/api/sources/{id}/` | Delete own material; returns 204 |
| GET | `/api/subjects/` | List own subjects |
| GET | `/api/subjects/{id}/` | Retrieve own subject |
| GET | `/api/subjects/{id}/topics/` | List topics in own subject |
| GET | `/api/topics/{id}/` | Retrieve own topic |
| GET | `/api/topics/{id}/concepts/` | List concepts in own topic |
| GET | `/api/concepts/{id}/` | Retrieve own concept with source IDs |

Lists use pages of 20, with `count`, `next`, `previous`, and `results`; pass `?page=2` for subsequent pages. Foreign or missing resources, including nested list parents, return 404. Missing/invalid JWTs return 401; invalid source inputs return 400. Unsupported methods on registered routes return 405. Topic and concept collection routes are not exposed.

### Submitting sources

Optional `title` is supported for every type. Choose exactly one content input:

- `text` or `prompt`: nonblank `raw_text`.
- `pdf`: multipart `file` with `.pdf` extension, PDF header and end marker, within the configured size limit. MIME type alone is never trusted. These are initial format checks, not a full structural parser or malware scanner.
- `website` or `youtube`: an HTTP or HTTPS `url` (maximum 2048 characters). YouTube sources use the same URL validation; host-specific parsing is deferred.

Incompatible nonempty inputs are rejected. Ownership is assigned from the JWT; client-supplied `user` is ignored. `id`, `status`, `extracted_text`, and timestamps are read-only. Source detail includes a generic sanitized `error_message` for failed processing. Storage paths and URLs are never serialized. Submissions remain pending until the processing endpoint is called.

```sh
curl -X POST http://127.0.0.1:8000/api/sources/ \
  -H 'Authorization: Bearer <access>' \
  -H 'Content-Type: application/json' \
  -d '{"source_type":"text","title":"Algebra notes","raw_text":"An eigenvector keeps its direction under a linear transformation."}'

curl -X POST http://127.0.0.1:8000/api/sources/ \
  -H 'Authorization: Bearer <access>' \
  -F 'source_type=pdf' -F 'file=@lesson.pdf'
```

### Private local storage

Uploads default to `private_uploads/` (gitignored). Set `PRIVATE_SOURCE_ROOT` to change the directory and `SOURCE_MAX_UPLOAD_BYTES` to change the default 10 MiB per-file limit. Files have randomized names and restrictive filesystem permissions (files 0600, created directories 0700). The directory must remain outside any web-server public root. No public media route or download endpoint is provided, even in debug mode. Do not map this directory to static/media hosting. Set a request-body limit at the production proxy as well; serializer validation occurs after multipart upload handling. File deletion runs after database commit, including user cascades.

### Knowledge ownership and relationships

`User → Subject → Topic → Concept`; `User → SourceMaterial`; concepts and source materials have a many-to-many relationship. Deleting a source removes its links without deleting concepts. Deleting a subject or topic cascades to descendants; deleting a user removes their content. Foreign keys are indexed, sources also have a user/creation-time index, and database constraints enforce case-insensitive subject titles per user and topic titles per subject. Concept titles may repeat.

PostgreSQL triggers reject cross-user concept/source links, including reverse additions and direct/bulk through-table writes. Content owners and hierarchy parent IDs are immutable at the database level, preventing later reassignment from invalidating isolation. Titles, descriptions, explanations, and processing fields remain internally editable. A future workflow for moving knowledge would need an explicit migration/service design. Knowledge creation currently happens internally (tests create model records); clients cannot create or modify subjects, topics, or concepts. Extraction, scraping, exercises, and scheduling are outside this step.

The full Django test suite includes source validation/uploads, private storage and deletion, processing-field protection, pagination, relationships and cascades, case-insensitive database uniqueness, cross-user link and reassignment guards, JWT access/isolation, read-only knowledge routes, and the existing authentication regression tests.


## AI knowledge generation (Step 3)

Install the updated `requirements.txt`, then run `python manage.py migrate`.
The `ai` app separates strict Pydantic schemas, prompts, the OpenAI adapter,
library matching, and source processing. The adapter uses the official Python SDK's
Responses `parse` helper with a strict JSON schema and `store=False`.
The example model `gpt-4o-mini` supports Structured Outputs; see the
[OpenAI Structured Outputs guide](https://developers.openai.com/api/docs/guides/structured-outputs).
Model compatibility is a deployment responsibility when changing `OPENAI_MODEL`.
Structured validation cannot guarantee factual correctness.

Set these environment variables in `.env` (never commit the key):

| Variable | Default / purpose |
| --- | --- |
| `OPENAI_API_KEY` | Empty; required to call the provider |
| `OPENAI_MODEL` | Empty in application; `.env.example` suggests `gpt-4o-mini` |
| `AI_REQUEST_TIMEOUT` | 30 seconds per SDK request |
| `AI_MAX_OUTPUT_TOKENS` | 8000 |
| `AI_MAX_RETRIES` | 1 SDK retry after initial attempt; allowed range 0–5 |
| `AI_MAX_SOURCE_LENGTH` | 30000 characters, checked at submission and processing |
| `AI_PROCESSING_LEASE_SECONDS` | 600 seconds; must exceed retry timeout budget plus 60 seconds |
| `AI_PROCESS_RATE` | 10/hour per authenticated user |

All new endpoints require Bearer authentication:

- `POST /api/sources/{id}/process/`: synchronous processing of `text` or `prompt`.
- `GET /api/sources/{id}/knowledge/`: concepts paginated in groups of 20, with their subjects and topics under `results`. Only source-associated concepts appear. Parent lists describe the current concept page.

Processing returns HTTP 200 with a saved summary, for example:

```json
{"source_id":"<uuid>","status":"completed","result":{"subjects_created":1,"subjects_reused":0,"topics_created":1,"topics_reused":0,"concepts_created":3,"concepts_reused":0}}
```

A completed source returns its original summary without another paid request.
An active attempt returns 409. Unsupported types and oversized/empty text return
400; non-educational content or refusals return 422; invalid/incomplete output
returns 502; unavailable configuration/provider or exhausted rate limits return
503; exhausted timeouts return 504. Endpoint throttling returns 429.
Foreign/missing sources return 404; missing authentication returns 401.
Provider failures save only controlled messages; detail responses expose a generic
retry message, never provider errors or prompts.

The lifecycle is pending → processing → completed, or failed. Retry a failed source
with the same POST. If a request is interrupted, wait for its processing lease to
expire and POST again; the new token prevents the abandoned attempt from saving.
No scheduler or worker is required for recovery. Size and unsupported-type failures
are rejected before claiming the source. User-supplied titles are preserved.

External requests run outside database transactions. A short source-row lock claims
the lease. Persistence takes a user-row lock and a source-row lock, then atomically
saves the full validated hierarchy, associations, summary, and completed state.
All writers using this service serialize per user. Existing database uniqueness and
ownership guards remain in place. Arbitrary external code that creates knowledge
must follow the same user-lock convention to preserve concurrency guarantees.

Candidate selection reads bounded sets (200 subjects, 400 topics, 400 concepts),
lexically ranks them and sends at most 20 subjects, 40 topics, and 80 concepts,
with text fields truncated to 1000 characters. Only the source owner's library is
used. Candidate IDs must be supplied and match the resolved parent at persistence.
Titles match with whitespace normalization and case folding. Concepts without an
explicit candidate reference are reused only if both title and explanation match;
existing explanations are preserved. Large libraries can miss semantic matches;
embeddings and advanced search are deferred. Output permits at most 5 subjects,
8 topics per subject, 20 concepts per topic and 60 concepts overall.

### Manual real-provider test

Configure the API key and compatible model, restart the server, and log in for an
access token. These requests send your material to OpenAI and incur provider costs:

```sh
curl -X POST http://127.0.0.1:8000/api/sources/ \
  -H 'Authorization: Bearer <access>' -H 'Content-Type: application/json' \
  -d '{"source_type":"text","raw_text":"Gradient descent minimizes a loss function. The learning rate controls the size of parameter updates. Backpropagation calculates gradients using the chain rule."}'

curl -X POST http://127.0.0.1:8000/api/sources/<source-id>/process/ \
  -H 'Authorization: Bearer <access>'

curl http://127.0.0.1:8000/api/sources/<source-id>/knowledge/ \
  -H 'Authorization: Bearer <access>'
```

Repeat with `source_type` set to `prompt` and `raw_text` set to
`What is a convolutional neural network?`. Submit related notes as another source
to inspect reuse. Repeating a completed process request should return the same
summary. Knowledge endpoints remain read-only. Automated AI tests mock the provider
and do not require an API key, internet access, or paid requests; they do not prove
real provider connectivity. No real AI request was executed during implementation.

Processing remains synchronous: configure server/proxy timeouts for the SDK retry
budget. SDK timeouts apply to network operations, so the lease is a recovery window,
not a strict overall execution deadline. Default DRF cache throttling is per process;
use a shared cache and gateway limits for a multi-worker deployment. Source content
and candidates are untrusted prompt data; schema and ownership checks are enforced
server-side regardless of model behavior. No PDF/URL/YouTube extraction, Celery,
Redis, vector search, exercises, or frontend changes are included.

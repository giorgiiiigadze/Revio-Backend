# Revio backend

A Django 5.2 LTS / Django REST Framework API for a native SwiftUI client. PostgreSQL is required. Authentication uses Django password hashing and validation, an email-only custom `AbstractUser`, and Simple JWT. Includes private source materials, a knowledge API, exercise sessions and concept-level FSRS recall scheduling. AI processing supports text and learning prompts. Social authentication is outside the current scope.

Step 6 automatically schedules recalls when sessions complete without extra AI
calls. See [the recall API and integration guide](docs/recalls.md) for Home/Schedule
responses, rating policy, timezone semantics, retries, migrations and testing.
Historical sessions are not backfilled.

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

Refresh and logout serialize token revocation using a database user-row lock. Concurrent refreshes of one token produce only one successful rotation; subsequent refreshes return 401. A refresh waiting behind a successful logout also returns 401.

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
- Use a production WSGI/ASGI server, configure HTTPS at the reverse proxy, and apply migrations as a release step. If TLS terminates at a proxy, set `TRUST_X_FORWARDED_PROTO=True`, but only for a trusted proxy that replaces any client-supplied `X-Forwarded-Proto`. Without it, every HTTPS request is redirected to itself. Configure HSTS once HTTPS works correctly.
- DRF throttles registration to 5/hour, login to 10/minute, refresh and logout to 30/minute. Anonymous throttling uses client IP; authenticated logout uses user ID. The default in-memory cache applies limits per process and is suitable for local development. Configure a shared cache for multiple workers and enforce additional rate limits at the proxy/API gateway. DRF throttles are approximate and do not prevent distributed brute-force attacks.
- `NUM_PROXIES=0` trusts the direct remote address. Set the `NUM_PROXIES` environment variable to the exact trusted proxy count for your network before deploying; otherwise clients behind the proxy share one limit. Never trust arbitrary forwarded IP headers.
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
| DELETE | `/api/concepts/{id}/` | Delete one owned concept from the library, returns 204 |

Lists use pages of 20, with `count`, `next`, `previous`, and `results`; pass `?page=2` for subsequent pages. Foreign or missing resources, including nested list parents, return 404. Missing/invalid JWTs return 401; invalid source inputs return 400. Unsupported methods on registered routes return 405. Topic and concept collection routes are not exposed.

Deleting a concept removes it from every linked source, deletes its exercises, and clears its current recall schedule. Its topic, subject, sibling concepts, and source materials stay in the library. Existing sessions keep their exercise snapshots and results. The deleted concept's detail and recall history endpoints return 404.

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

Subject responses include a stable `illustration_key`. Concept
responses include their parent subject as `subject` with `id`, `title`, and
`illustration_key`, so a concept about photosynthesis under “Botany” can use
`subject.illustration_key == "biology"`. This also applies to concepts in a source's
knowledge response. Supported keys are `biology`, `chemistry`, `physics`,
`earth_science`, `mathematics`, `computer_science`, `health`, `history`,
`geography`, `social_science`, `business`, `languages`, `literature`, `arts`,
and `other`. Use a default illustration for `other` and unknown keys. The migration
categorizes existing subjects with recognized titles and gives the rest `other`.

`User → Subject → Topic → Concept`; `User → SourceMaterial`; concepts and source materials have a many-to-many relationship. Deleting a source removes its links without deleting concepts. Deleting a subject or topic cascades to descendants; deleting a user removes their content. Foreign keys are indexed, sources also have a user/creation-time index, and database constraints enforce case-insensitive subject titles per user and topic titles per subject. Concept titles may repeat.

PostgreSQL triggers reject cross-user concept/source links, including reverse additions and direct/bulk through-table writes. Content owners and hierarchy parent IDs are immutable at the database level, preventing later reassignment from invalidating isolation. The backend creates subjects, topics, and concepts internally. Clients can read all three and delete individual concepts.

The full Django test suite includes source validation/uploads, private storage and deletion, processing-field protection, pagination, relationships and cascades, case-insensitive database uniqueness, cross-user link and reassignment guards, JWT access/isolation, concept deletion, and authentication regression tests.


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
summary. Automated AI tests mock the provider
and do not require an API key, internet access, or paid requests; they do not prove
real provider connectivity. No real AI request was executed during implementation.

Processing remains synchronous: configure server/proxy timeouts for the SDK retry
budget. SDK timeouts apply to network operations, so the lease is a recovery window,
not a strict overall execution deadline. Default DRF cache throttling is per process;
use a shared cache and gateway limits for a multi-worker deployment. Source content
and candidates are untrusted prompt data; schema and ownership checks are enforced
server-side regardless of model behavior. No PDF/URL/YouTube extraction or vector
search is included.

## Step 4: automatic exercise generation

Source processing now automatically generates exercises after committing knowledge.
Automatic generation creates one each of `multiple_choice`, `flashcard`,
`fill_in_blank`, and `active_recall` per concept by default. Updated clients can
also [receive additional formats](docs/practice.md#additional-exercise-formats), generated in the background.
An Exercise has a UUID, concept foreign key (cascade deletion), type, question,
strict JSON content/answer, explanation, difficulty, timestamps, and a normalized
question hash with a database uniqueness constraint per concept. Ownership follows
Concept → Topic → Subject → User.

The shared `ai.services.llm` Responses API client handles both generation stages,
using separate prompts and Pydantic output schemas. Exercises use batches of up to
`EXERCISE_BATCH_SIZE` concepts (default 3, permitted 1–5), requesting only missing
types. `EXERCISES_PER_TYPE` defaults to 1 (permitted 1–4); supported types are
configured internally in Django settings. Each concept response is limited to 16
exercises, and a source to 60 concepts. Existing questions are sent as bounded
context; concept explanations provide grounding. Source text is never treated as
instructions. No new dependency or credentials are required.

Every complete provider response is validated before its batch is persisted in a
transaction. Invalid batches save nothing. Previously committed batches remain
available after a later failure and are reused on retry. Identical questions are
detected after Unicode normalization, whitespace normalization and case folding.
No semantic similarity engine is used; educational accuracy and near-duplicate
avoidance also depend on the model.

Sources expose read-only `knowledge_generated` and `exercise_status` fields.
`status=completed` means both stages finished. An exercise failure preserves
knowledge and records `exercise_status=failed`; either the existing `/process/`
endpoint or the recovery endpoint resumes exercises without generating knowledge
again. Expired attempts can be reclaimed after `AI_PROCESSING_LEASE_SECONDS`.
Tokens fence stale responses; user-row locks serialize exercise claims across
sources sharing concepts. Only one exercise generation runs per user at a time;
a conflicting request receives 409 and can be retried. If that happens right after
a source's knowledge is saved, the source is marked failed so clients can offer a retry. No database transaction
is held during provider calls. Processing remains synchronous, so large sources
may require a suitably configured HTTP server timeout or retry after interruption.

The migration marks previously completed sources as knowledge-generated and
pending, so their next processing request fills exercises without rebuilding
knowledge. It does not call OpenAI during migration.

### Exercise API

All endpoints require `Authorization: Bearer <access-token>`. Foreign resources
return 404. Retrieval is read-only; no create/update/delete API is provided.

| Method | Endpoint | Behavior |
| --- | --- | --- |
| GET | `/api/concepts/{id}/exercises/` | Paginated concept exercises |
| GET | `/api/sources/{id}/exercises/` | Distinct exercises for source-linked concepts |
| GET | `/api/exercises/{id}/` | One presentation record |
| POST | `/api/sources/{id}/exercises/generate/` | Recover missing exercises after knowledge generation |

Lists use pages of 20 and accept `?page=2`, `?exercise_type=flashcard`, and
`?difficulty=easy` (filters may be combined). Unknown filter values return 400. Presentation records contain only
`id`, `concept_id`, `exercise_type`, `question`, `content`, and `difficulty`.
Correct answers, explanations, reference answers and evaluation criteria are
never serialized. Flashcards and active recall return empty content until future
answer/reveal APIs are implemented.

Recovery accepts an empty body only, requires knowledge generation to have
succeeded (otherwise 409), and is throttled to 10 requests/hour per user using
the existing DRF scoped throttle. A complete collection causes no provider call.
Success returns `source_id`, `status`, and `exercises_created`; provider failures
return sanitized errors. The existing in-memory throttle remains per process;
lease and duplicate protection use PostgreSQL across processes.

### Manual end-to-end test (uses paid OpenAI requests)

Apply migrations with `.venv/bin/python manage.py migrate`, configure the existing
OpenAI key/model, and start `.venv/bin/python manage.py runserver`. Register an
account using the authentication instructions above, then:

```sh
curl -X POST http://127.0.0.1:8000/api/auth/login/ \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"your-password"}'
# Copy the access token from the response.
export ACCESS_TOKEN='paste-access-token'
curl -X POST http://127.0.0.1:8000/api/sources/ \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H 'Content-Type: application/json' \
  -d '{"source_type":"text","raw_text":"Gradient descent updates parameters in the direction opposite the loss gradient to reduce loss. The learning rate controls each update size. Backpropagation uses the chain rule to compute gradients."}'
# Copy the returned source UUID.
export SOURCE_ID='paste-source-uuid'
curl -X POST "http://127.0.0.1:8000/api/sources/$SOURCE_ID/process/" \
  -H "Authorization: Bearer $ACCESS_TOKEN"
curl "http://127.0.0.1:8000/api/sources/$SOURCE_ID/" \
  -H "Authorization: Bearer $ACCESS_TOKEN"
curl "http://127.0.0.1:8000/api/sources/$SOURCE_ID/knowledge/" \
  -H "Authorization: Bearer $ACCESS_TOKEN"
curl "http://127.0.0.1:8000/api/sources/$SOURCE_ID/exercises/" \
  -H "Authorization: Bearer $ACCESS_TOKEN"
# Copy concept/exercise UUIDs to test their retrieval routes as well.
# If knowledge succeeded but exercises failed:
curl -X POST "http://127.0.0.1:8000/api/sources/$SOURCE_ID/exercises/generate/" \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

Verify source status and exercise status are completed, knowledge contains the
expected hierarchy, and each concept has all four exercise types. Confirm that
responses omit answer fields. Running recovery again should report zero created
exercises. Refresh the short-lived access token if needed.

Automated tests use mocked OpenAI responses and no paid calls:
`.venv/bin/python manage.py test --noinput`. They include schema/model validation,
API isolation and confidentiality, pipeline recovery, batch rollback, lease
fencing, cross-source concurrency, and shared SDK failure handling. These tests
do not establish real-provider educational quality or live model compatibility.
Answer submission, reveal, evaluation, scoring, and scheduling remain future work.

### Source grounding and reuse safeguards

Reuse candidates are filtered for meaningful lexical relevance before they are
sent to the model; unrelated library entries are not included as filler. Relevant
concepts bring their topic and subject hierarchy so existing organization can be
reused. Candidate reads remain bounded, so very large libraries may miss a reuse
opportunity rather than providing the entire library as context.

For text sources, the server supplies numbered source passages. Every generated
concept must include an internal `source_evidence` passage ID (such as `passage_1`).
The server resolves that ID against the submitted text and verifies meaningful
term overlap before persisting any knowledge. This avoids rejection due to the
model copying a quotation imperfectly. Exact quotations from older in-flight
responses remain supported. Unknown references and unrelated concepts are rejected. Reused concepts are checked against their stored title and
explanation as well, preventing a relevant-looking generated title from hiding
an unrelated existing record. Grounding failures log only a reason code, never learning content.
Evidence is internal generation metadata and is not
added to API presentation responses. Prompt sources do not require verbatim
quotes, since their purpose is to generate material about a requested topic.

These checks are conservative lexical safeguards, not a semantic proof of truth:
paraphrases or languages with different word boundaries can cause rejection, and
shared terminology can still be ambiguous. A failed grounding check saves no
knowledge from that response and allows the source to be retried. No additional
AI verification calls, embeddings, or paid automated tests are introduced.

### Exercise wording, grounding, and difficulty

Exercise generation now includes `source_type` and a per-concept `source_context`
excerpt from the current text source. Excerpts are chosen by lexical relevance,
kept in source order, and bounded to three passages / 4,000 characters per concept.
Other sources, including other sources linked to the same concept, are not added
to this request. Prompt sources use the generated concept as their teaching scope.
This adds no extra AI calls and keeps source content subject to the same untrusted
input rules as the existing prompts.

The exercise prompt requires claims in questions, expected answers, explanations,
and recall key points to stay within the taught material. Qualitative trends do
not authorize untaught formulas or numerical scaling questions. Scenario questions
must name the changing variable and state relevant fixed conditions. For example,
a source saying that greater mass increases gravity supports asking whether force
becomes stronger; it does not support asking whether force doubles or quadruples.

Difficulty is based on reasoning required: direct recall is easy, a supported
comparison or application is medium, and genuinely multi-step reasoning is hard.
Active recall is not automatically hard. A short introductory source may produce
no hard exercises. The prompt also asks for plausible, mutually exclusive MCQ
options, focused flashcards, and recall questions testing understanding.

New fill-in-the-blank exercises use a short instruction in `question` and exactly
one `{{blank}}` in `content.sentence`. Generation rejects competing placeholders
or repeated blank sentences in the instruction before committing the batch;
existing retrieval remains compatible with older records. Invalid generated
schemas/presentation return a sanitized 502, preserving knowledge for retry.

These controls improve instructions and deterministic presentation checks; they
are not a semantic verifier. Automated tests mock OpenAI, verify bounded source
context, source isolation, batch rejection/recovery, and legacy compatibility.
Live generated content still needs educational review; a prompt change alone
does not prove that every future model response will be accurate or unambiguous.

### Exercise response slots and concept ownership

The exercise provider schema is now built from the server's bounded batch. It
requires a `concepts` object with fixed slots (`concept_1`, `concept_2`, etc.),
each containing exactly the requested exercise-type arrays and exact item counts.
Every object forbids additional fields. Database UUIDs are omitted from the AI
payload and output schema; after validation, the server maps each slot back to
its original owned concept. Response key order does not affect this mapping.
This prevents model-written IDs, omitted concepts, repeated concept rows, and
wrong type counts from becoming ordinary successful structured responses.

The shared Responses API client remains in use, with the same model, timeout,
retry settings, batching, and budget controls. Slot names are stable and do not
embed user or record IDs in generated schemas. Fill-in-the-blank placeholder
syntax is also constrained in the provider schema rather than checked only after
response parsing. Application-level validation, transactions, ownership scoping,
duplicate detection, and retry protection remain in place. Other provider errors
or semantic content mistakes can still occur; these changes do not guarantee
every generated exercise is educationally correct.


## Audit reliability and resource protection updates

Install dependencies (`.venv/bin/pip install -r requirements.txt`), back up the
production database, and run `.venv/bin/python manage.py migrate` during a maintenance
window. No migration was applied to the existing development/application database
by this implementation. Test migrations use disposable PostgreSQL only.

`exercises.0002_exercise_identity` rebuilds question_hash using NFKC normalization,
case folding and whitespace collapse. Identity includes type and question; blanks
also include the sentence, choices include sorted option text (not IDs/order).
Flashcards and recall use their type/question because they have empty public content.
The migration freezes this algorithm, checks collisions before updates and aborts
atomically on conflicts without deleting records. Reverse migration likewise aborts
if newer data cannot fit the old question-only uniqueness constraint. Exercise IDs,
answers and user data are retained. A maintenance window avoids mixing old and new
hash algorithms while workers write.

`sources.0004_source_input_bytes` backfills the byte cost of original raw text, URL
and uploaded file. Legacy files must be accessible; missing/unreadable files stop
migration rather than silently undercounting. This quota measures retained input,
not generated knowledge/extracted text, database overhead, or abandoned files.

Production (`DJANGO_DEBUG=False`) requires `REDIS_URL`, e.g.
`redis://redis:6379/0`. There is no silent local-cache fallback. For development,
`docker compose up -d redis` and `REDIS_URL=redis://127.0.0.1:6379/0` enable shared
limits; without it DEBUG and isolated tests use local memory. Redis failures surface
instead of bypassing limits. Keep Redis private, use TLS/auth for remote deployments,
and use the same cache endpoint and key prefix for every worker.

Defaults (environment configurable):
- `SOURCE_CREATE_RATE=30/hour`: bounds source creation bursts per authenticated user.
- `SOURCE_USER_MAX_BYTES=104857600`: 100 MiB of retained original input per user.
- `SOURCE_USER_MAX_COUNT=1000`: bounds tiny sources that a byte quota alone misses.
- `SOURCE_MAX_UPLOAD_BYTES`: existing 10 MiB per-file validation remains unchanged.
- `AI_EXERCISE_RATE=10/hour` and existing `AI_PROCESS_RATE=10/hour` limit request rates.

These initial limits support small learning libraries while bounding storage; tune
with actual usage. DRF cache throttles are approximate request rate controls, not
transactional financial budgets. They do not guarantee an OpenAI spending ceiling.
Quota excess returns 413 with a deletion/reduction message; throttling returns 429.
API create/delete operations serialize on the owner row. Usage is derived from
committed live source rows, so deletion and rollback cannot leave a separate counter
out of sync. Files are cleaned after failed insertion, and deleted after committed
source deletion. Filesystem operations cannot be atomic with PostgreSQL: a process
or storage failure can leave orphan files; periodically reconcile private storage
against referenced filenames. Non-API imports must populate input_bytes and honor
the same locking/quota policy; direct database writes are administrative bypasses.

Both knowledge and exercise recovery are explicit, including processing sources.
The backend rejects active leases with 409 and reclaims expired ones; no automatic
paid retries were added. SwiftUI shows the server conflict message. Sign-out clears
local credentials immediately, invalidates late requests and performs revocation
asynchronously on a best-effort basis. Offline logout does not guarantee server
revocation. Integration smoke checks now mint access tokens directly, avoiding
OutstandingToken inserts; they still make authenticated GET requests.

## Background exercise generation

Matching, ordering, select-all and multi-blank exercises are generated by a Celery
worker after a source is ready to practice. The worker needs Redis and the same
environment variables as the web server. Locally, set
`REDIS_URL=redis://127.0.0.1:6379/0` in `.env`, then run in separate terminals:

```sh
docker compose up -d --wait redis
python manage.py migrate
python manage.py runserver
celery -A config worker --loglevel=info --concurrency=2
```

In production, run the worker as its own supervised process next to the web server.
`CELERY_BROKER_URL` defaults to `REDIS_URL`; set it to use a separate database or
instance. Without a broker, the learner can still request these exercises. Each
source uses additional paid requests. See [the practice guide](docs/practice.md#additional-exercise-formats).

## Step 5: practice sessions and answer evaluation

Practice sessions now use existing exercises, immutable assignment snapshots,
recoverable answer attempts and stored session summaries. JWT ownership checks,
ordered assignments, deterministic grading, flashcard reveal/self-assessment,
and structured active recall grading are exposed under `/api/practice/sessions/`.
No spaced repetition or scheduling is implemented.

See [Practice API and SwiftUI integration](docs/practice.md) for every endpoint,
request/response examples, scoring denominators, lifecycle, retry behavior,
configuration, manual integration steps, and the explicitly opt-in paid grading
quality harness. The OpenAPI contract is in `postman/specs/practice.openapi.json`.

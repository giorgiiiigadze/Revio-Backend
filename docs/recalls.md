# Recall API and SwiftUI integration

Step 6 uses `fsrs==6.3.4` (MIT, FSRS 6), standard parameters, retention 0.90,
default learning steps (1 and 10 minutes) and relearning step (10 minutes).
Fuzzing is disabled for deterministic scheduling. `FSRS_DESIRED_RETENTION` must
be strictly between 0 and 1; higher retention generally increases review frequency.
No optimizer, scheduling AI requests, notifications or background workers are used.
Existing Redis rate limiting remains unchanged.

## Evidence and transaction policy

One RecallState belongs to each practiced concept through its existing ownership
hierarchy. Generation creates no memory state. A valid first failure starts
learning with Again. Skips, failed/incomplete evaluations and abandonment do not
schedule reviews. Existing completion validation still requires every non-skipped
assignment to have a completed evaluation.

Rating rules for the original formats:

| Evidence | Rating |
| --- | --- |
| Flashcard | Original validated self-assessment; correctness/score remain null |
| Incorrect multiple choice or fill-in-the-blank | Again |
| Correct multiple choice or fill-in-the-blank | Good |
| Incorrect/irrelevant active recall, score 0 | Again |
| Partial active recall, score > 0 and < 0.9 | Hard |
| Correct active recall, score >= 0.9 | Good |

Policy version 2 also accepts deterministic results for matching, ordering,
select-all, and multi-blank. A fully correct result contributes Good, partial
credit contributes Hard, and zero credit contributes Again. A review that uses
one of these results records policy version 2.

The lowest eligible rating wins per concept/session. Easy requires exclusively
Easy flashcard evidence. Contradictions cannot be averaged away. These mappings
are initial product heuristics, not scientifically validated thresholds. Response
time does not affect ratings. Existing evaluated answers are reused.

State stores learning step, difficulty, stability and UTC review/due timestamps
without a duplicate JSON copy. Review count counts committed updates; lapse count
counts Again applied to a prior Review state. Each RecallReview records immutable
before/after snapshots, evidence, library/schema/rating-policy versions and scheduler
configuration. A database uniqueness constraint prevents duplicate session/concept
events. A trigger rejects history updates except detaching deleted states.
Content deletion preserves history snapshots and session results; deleting an
account/session may delete its history.

Completion locks user, session, then concepts/states in UUID order. Completion,
state changes and history commit together. Failure returns sanitized 503, rolls
back completion and preserves already saved answers. Retry the same completion
endpoint. Successful retries return stored results without advancing schedules.
If a session started at or before the concept's last review, skip that concept as
`stale_session`. Other reasons are `concept_deleted` and `no_eligible_evidence`.
Practice results remain available even when scheduling skips a concept.

Retention changes affect future reviews only. Incompatible library/schema versions
fail recoverably; upgrading requires an explicit compatibility migration/adapter.

## API contract

Require `Authorization: Bearer <access>` on every endpoint and JSON for POST.
Ownership mismatches return 404, malformed inputs 400, missing authentication 401,
conflicts 409, throttling 429. Read/create limits default to 120/minute and 30/hour
(`RECALL_READ_RATE`, `RECALL_CREATE_RATE`). Clients cannot write scheduling fields.

| Method | Path | Query/body |
| --- | --- | --- |
| GET | `/api/recalls/summary/` | Optional `timezone`, `subject_id` |
| GET | `/api/recalls/due/` | Optional `subject_id`, `page`; next review <= now |
| GET | `/api/recalls/upcoming/` | Optional `subject_id`, `page`, `timezone`, paired dates; next review > now |
| GET | `/api/recalls/schedule/` | Required `start_date`, `end_date`; optional `subject_id`, `timezone` |
| GET | `/api/concepts/{id}/recall/` | Owned concept state |
| GET | `/api/concepts/{id}/recall/history/` | Optional `page` |
| POST | `/api/recalls/sessions/` | Required UUID `request_id`; optional scope and size |

Lists use `{count,next,previous,results}`, 20 per page. Due/upcoming sort by review
time then concept ID; history sorts newest first. Dates are inclusive local dates,
paired, and at most 93 days; `end_date` must precede year 9999. Invalid IANA zones
return 400. UTC is the fallback; SwiftUI should consistently send its current
IANA zone, e.g. `Asia/Tbilisi`. Timestamps are ISO 8601 and stored in UTC. Local
day boundaries and calendar grouping handle DST.

Counts use distinct concepts:

- Overdue: next review before today's local midnight.
- Due today: next review anywhere in today's local day, including later today.
- Available now: next review <= now, including overdue.
- Upcoming summary: next review from tomorrow's local midnight onward.
- Completed today: distinct concepts with actual review events today.
- Next recall: earliest future next review, or null.

Available-now overlaps overdue/due-today. Completed-today may overlap current due
counts because short learning reviews can become due again today. The upcoming
list includes later today. Calendar counts reflect only currently scheduled next
reviews, not completed reviews or speculative repetitions. Completion moves a
concept's calendar entry. Counts include due concepts lacking usable exercises;
session creation reports those separately. Subject-filtered completion counts
include only concepts still in that subject; unfiltered counts retain deleted ones.

`GET /api/recalls/summary/?timezone=Asia/Tbilisi` example:

```json
{"overdue_count":1,"due_today_count":2,"available_now_count":2,"upcoming_count":1,"next_recall_at":"2026-12-06T12:00:00Z","completed_today_count":1,"timezone":"Asia/Tbilisi"}
```

Due/upcoming item example (inside `results`):

```json
{
  "id":"00000000-0000-4000-8000-000000000001",
  "concept_id":"00000000-0000-4000-8000-000000000002",
  "concept_title":"Learning rate",
  "subject":{"id":"00000000-0000-4000-8000-000000000003","title":"Machine learning"},
  "topic":{"id":"00000000-0000-4000-8000-000000000004","title":"Optimization"},
  "state":"learning","step":1,"difficulty":2.118103970459016,"stability":2.3065,
  "last_reviewed_at":"2026-12-06T10:00:00Z","next_review_at":"2026-12-06T10:10:00Z",
  "last_rating":"good","review_count":1,"lapse_count":0,"scheduler_version":"fsrs-6.3.4"
}
```

Concept state wraps this as `{"status":"scheduled","concept_id":"...","recall_state":{...}}`.
Unpracticed concepts return `{"status":"not_started","concept_id":"...","recall_state":null}`.
History items expose `id`, `session_id`, `concept_id`, `concept_title`, `rating`,
`reviewed_at`, `previous_due_at`, `next_due_at`, `scheduler_version`,
`rating_policy_version`, and `evidence`. Evidence contains attempt/exercise IDs,
exercise type, mapped rating, method, score, correctness, assessment,
self-assessment, misconceptions and evaluated timestamp; no reference answers.
Deleted concepts have no concept endpoint; completion updates remain in their
owning session's results.

`GET /api/recalls/schedule/?start_date=2026-12-07&end_date=2026-12-09&timezone=Asia/Tbilisi`:

```json
{"timezone":"Asia/Tbilisi","days":[{"date":"2026-12-07","recall_count":1},{"date":"2026-12-08","recall_count":0},{"date":"2026-12-09","recall_count":2}]}
```

## Recall session workflow

General POST body:

```json
{"request_id":"00000000-0000-4000-8000-000000000005","size":12}
```

For subject/concept scope add `scope_type: "subject"` or `"concept"` and UUID
`scope_id`. General scope defaults to `"all"` and rejects `scope_id`. Size defaults
to 12, maximum 50 using existing practice settings. Reuse the same request UUID
for network retries: first creation is 201, identical retry 200 with the same session,
changed parameters 409. A deliberate new session needs a new UUID. Different UUIDs
can create overlapping sessions; stale completion protection applies.

Selection prioritizes oldest-due concepts, one existing exercise per concept,
least-recent assignment then assignment count, with fewer completed evaluations
and underused formats breaking ties.
Work examines at most `PRACTICE_CANDIDATE_LIMIT` concepts and four exercise
candidates per concept. Missing/invalid candidates appear in `selection_skips`
with `no_usable_exercises`; smaller sessions are allowed. No selectable exercises
returns 400 and creates no session. These bounds can omit later valid exercises
when earlier candidates are invalid. No exercises are generated during creation.

Response uses [the existing session detail format](practice.md), with
`session_type: "recall"`, `scope_type: "all"`, `scope_id: null` for general recalls,
and `selection_skips: []`. SwiftUI must support the new enum values and nullable
scope ID. Session history now includes `session_type`. Continue to reveal, answer,
skip, resume, abandon and complete via `/api/practice/sessions/{id}/.../`.

POST completion with `{}` preserves every existing metric and adds:

```json
{"recall_updates":[{"concept_id":"00000000-0000-4000-8000-000000000002","concept_title":"Learning rate","rating":"good","next_review_at":"2026-12-06T10:10:00+00:00"}],"recall_skips":[]}
```

503 response:

```json
{"detail":"Recall scheduling could not finish. Your answers are saved; retry session completion."}
```

Refresh Home and Schedule after completion. Use `available_now_count` for Review
Now and local calendar dates for date cells. Never submit frontend-computed review
dates/ratings. Old session results may lack recall arrays; decode them as optional.

## Migration and testing

Run `.venv/bin/python manage.py migrate`. Migrations add schema and the history
trigger only. Old concepts remain not_started until a new session completes.
Old completed sessions return their stored results without backfilling. This phase
includes no historical replay command or client-controlled test clock.

```sh
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/python manage.py test --noinput
postman collection lint 'postman/collections/Revio Recalls' --fail-severity warning
```

Manual integration: authenticate, retrieve existing concepts/exercises, start normal
practice, answer at different performance levels, skip active recall to avoid paid
evaluation if desired, and complete. Inspect updates, state/history, Home summary,
upcoming list and calendar. Repeat completion and verify unchanged history. Good
initial reviews become due in ten minutes: wait, then start a recall using a fresh
request UUID, retry that UUID, complete via existing endpoints, and verify updated
state/history. Alternatively use the automated controlled-clock tests and their
disposable test database. Never move production or personal due dates for testing.

Saved authenticated requests are in `postman/collections/Revio Recalls`; configure
local `bearerToken`, `conceptId`, dates and a fresh `requestId`. `Recall Auth Smoke`
only tests unauthenticated access. OpenAPI is authoritative: synchronize saved
requests when changing `postman/specs/practice.openapi.json`. No credentials are committed.

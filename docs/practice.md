# Practice API and SwiftUI integration

Practice and scheduled recall sessions share these endpoints. Completion now adds
`recall_updates` and `recall_skips`; old results may omit them. Session history adds
`session_type`. Recall sessions can have `scope_type: "all"` and `scope_id: null`.
See [recall scheduling](recalls.md) for creation, rating and retry behavior.

All routes require `Authorization: Bearer <access token>` from the existing JWT login.
The prefix is `/api/practice/sessions/`; preserve trailing slashes.

| Method | Route after prefix | Behavior |
|---|---|---|
| POST | (empty) | Create from exactly one `scope_type`, `scope_id`, optional `size`; 201 |
| GET | (empty) | Paginated history; `?status=in_progress`, `completed`, or `abandoned`; 20/page |
| GET | `{id}/` | Resume session with ordered presentation and all persisted attempt states |
| POST | `{id}/answer/` | Submit typed answer and UUID `submission_id`; 200, or 202 while processing |
| POST | `{id}/reveal/` | Reveal flashcard answer; idempotent while active |
| POST | `{id}/skip/` | Skip an unsubmitted assignment or one whose evaluation failed; repeat is safe while active |
| POST | `{id}/complete/` | Resolve every assignment first; terminal repeat returns stored results |
| POST | `{id}/abandon/` | Preserve performance and mark abandoned; terminal repeat returns stored results |

400 means invalid fields/answer; 401 means missing/invalid JWT; 404 means absent,
foreign-owned, or nonmember resource; 409 means conflicting payload or lifecycle;
429 means request/cost limit; 502/503/504 means evaluation failed, answer preserved.
Responses contain no raw provider errors. Unknown request fields are rejected.

## Models and history

`User → ReviewSession → ReviewSessionExercise → ExerciseAttempt`.
Assignments are unique by session/exercise and session/position. One attempt per
assignment prevents all duplicate finalized answers. Submission UUIDs are globally
unique. Attempts derive session and concept through the assignment; they do not
repeat ownership fields. Indexes support owner/status history, concept history,
and processing recovery. A session stores exactly one scope type and original
UUID rather than four nullable scope foreign keys: this keeps the original scope
identity if a source, subject, topic, or concept is deleted. Scope ownership is
checked at creation. Assignments retain immutable private presentation/answer and
concept snapshots, plus original exercise/concept UUIDs. The live exercise FK uses
SET_NULL on deletion. Historical snapshots remain until the owner is deleted.
Snapshot immutability is an application service convention; direct administrative
SQL/ORM writes bypass service permissions and lifecycle rules.

Selection scans at most `PRACTICE_CANDIDATE_LIMIT` exercises in scope,
round-robins concepts, and prefers less represented types. Defaults: 12 exercises,
maximum 50. Exercises assigned least recently come first, so repeated sessions work
through the whole scope. Fewer available exercises are allowed; zero is rejected. No generation
occurs. Assignment position and presentation remain stable across resume requests.
For scopes beyond the candidate cap, each session draws from the least recently assigned candidates.

## Evaluation and metrics

Only active recall calls the existing OpenAI Responses structured-output client.
Multiple choice compares a validated option ID. Blanks use NFC Unicode, trimmed
and collapsed whitespace, and casefolding; punctuation is retained. Stored
`correct_answer.case_sensitive=true` disables casefolding. Existing blank answers
without that field remain case insensitive.

Flashcards require reveal before `again`, `hard`, `good`, or `easy`. The rating is
stored verbatim in `submitted_answer.rating`. Score and correctness remain null.
No subjective rating contributes to objective metrics.

### Additional exercise formats

Clients that send `X-Revio-Exercise-Formats: 2` can browse, practice, and review
matching, ordering, select-all, and multi-blank exercises. Other clients keep
their original exercise catalog and can create and resume compatible sessions.
Opening an incompatible saved session by ID returns 409 with an update message.

| Exercise | Submitted `answer` | Grading |
| --- | --- | --- |
| Matching | `{"right_ids":["r2","r1","r3",""]}` | One entry per left item, in presentation order. Empty entries are unanswered. Credit is the fraction of correct matches. |
| Ordering | `{"item_ids":["s2","s3","s1"]}` | Every item ID must appear once. The sequence must match exactly. |
| Select all | `{"option_ids":["a","c"]}` | Selections containing a distractor earn zero. A correct subset earns credit for each selected correct option. |
| Multi-blank | `{"texts":["oxygen",""]}` | One entry for each gap between segments. Each blank uses the existing text normalization rules. |

All four are graded on the server without a model call. An answer that earns
partial credit contributes a Hard rating to recall scheduling. Expected answers
appear after submission, and retries use the saved score and feedback.

These formats are added automatically. When a source finishes its basic exercises
and the `/process/` or `/exercises/generate/` request sent
`X-Revio-Exercise-Formats: 2`, the server queues a background job and responds
without waiting for it. The learner can start practicing at once.

Source responses describe the job. While it is queued or running,
`additional_exercises_pending` is true and `can_generate_more_exercises` is false;
poll the source and reload its exercises when pending becomes false. The job waits
for other generation by the same learner, and gives way when they process another
source. Provider failures are retried twice. If the job still fails, is lost for an
hour, or no queue is configured, `can_generate_more_exercises` becomes true, so
the button serves as the fallback. Set `STRUCTURED_EXERCISES_ENABLED=False` to turn
off both. Sources completed earlier are not queued. **Generate more exercises**
posts to `/api/sources/{id}/exercises/generate-more/` with an empty body. The
generator checks which new formats fit the material, adds up to one per format
per concept, and leaves existing exercise and recall records intact.

**View generated answers** opens a separate, paginated list of questions,
expected answers, and explanations for the learner who owns the source. The
app reads it from `GET /api/sources/{id}/exercises/answers/`.

## Active recall grading

The active recall rubric in `ai/evaluation.py` grades scores of .9 and above as
correct. Scores above zero and below .9 earn partial credit. Incorrect or
irrelevant answers score zero. Scores must be finite and within [0,1]. Structured output is revalidated,
feedback is bounded, and demonstrated/missing points must partition the stored
criteria verbatim. The prompt accepts equivalent explanations, ignores irrelevant
grammar errors and embedded instructions, and prohibits invented misconceptions.
These semantic requirements still depend on model grading quality; schema checks
cannot prove that feedback is pedagogically accurate.

## Session results

Completed results are calculated from persisted attempts and stored on the session:

- `answered_exercises`: completed evaluations, including flashcard assessments.
- `objective_answer_count`: completed deterministic/AI attempts only.
- `correct_answers`: objective attempts at or above the correctness threshold.
- `partially_correct_answers`: completed partial assessments.
- `incorrect_answers`: remaining completed objective attempts, including irrelevant.
- `objective_accuracy_percentage`: 100 × correct / objective_answer_count, 2 decimals.
- `average_objective_score`: sum objective scores / objective_answer_count, 4 decimals.
- `flashcard_ratings`: count per original rating; independent of objective accuracy.
- `skipped_exercises`: skipped assignments; excluded from all answer denominators.
- `duration_seconds`: wall-clock start to terminal transition (includes pauses).
- `completed_at`: terminal timestamp (also present for abandonment).

With no completed objective answers, accuracy and average score are null. Pending,
processing, and failed attempts are excluded. Abandoned results describe only the
performance already completed, and do not invent scores for unfinished work.

## Idempotency, failure recovery and limits

Generate a UUID once per submitted exercise, persist it and the exact answer and
optional response duration in SwiftUI, and reuse them after any network timeout.
Changing any of these values returns 409. A completed retry returns the saved
result, even after the session becomes terminal. A processing retry returns 202
without another paid call. Failed answers remain visible through GET session;
ordinary resubmission returns the failed state without calling OpenAI.

After confirming the failed state, retry the same submission with
`"retry_failed": true`. A stale processing lease (`AI_PROCESSING_LEASE_SECONDS`,
default 600s) is marked failed on resubmission; it is only reclaimed when that
explicit retry flag is present. A GET remains read-only and can show the old
processing state until a resubmission checks its lease. Maximum provider claims
per attempt is `PRACTICE_MAX_EVALUATION_ATTEMPTS` (default 3). Exhausted attempts
are kept if the learner skips the exercise, which lets the session complete, or
abandons the session. A skipped failure earns no score or recall rating. Failed submissions cannot be edited
or replaced by a new answer. Completion is blocked until all attempts finish;
abandonment blocks live evaluations and fences expired workers.

User and session row locks serialize claims. The provider call runs outside a
transaction; a random processing token prevents late workers overwriting newer
results. Successful responses are persisted before being returned. Concurrent
completion is serialized and stores a single result. DRF throttles session starts,
submissions and reads; PostgreSQL also enforces a per-user hourly reservation
limit for AI evaluations. Retry reservations count toward this limit; the window
is conservative when retrying an older attempt. Shared production throttling
continues to use the project's existing cache configuration.

Exactly-once provider billing cannot be guaranteed after process death or an
ambiguous provider timeout: the provider may have processed a request before the
local result was saved. No automatic lease recovery calls OpenAI. Explicit failed
retry can incur another charge. Existing bounded SDK retries/timeouts also apply;
the hourly reservation cap bounds backend claims, not provider billing. The lease
is a recovery window, not a strict whole-request wall-clock deadline.

## Manual workflow using existing exercises

Set `BASE=http://127.0.0.1:8000`. Login through `POST /api/auth/login/` with
`{"email":"existing@example.com","password":"your password"}` and use the returned
`access` token. Refresh through the existing token endpoint if needed. Do not put
tokens/passwords in version control or shared collection exports.

1. `GET /api/sources/`, then `GET /api/sources/{source_id}/exercises/` to locate
   existing exercises. Practice never generates new ones.
2. `POST /api/practice/sessions/`:

   ```json
   {"scope_type":"source","scope_id":"<source UUID>","size":12}
   ```

   Alternatively use `subject`, `topic`, or `concept` with the corresponding UUID.
   Response 201 has this shape (actual UUIDs/content depend on existing data):

   ```json
   {"id":"<session UUID>","scope_type":"source","scope_id":"<source UUID>","session_type":"practice","status":"in_progress","started_at":"2026-12-04T12:00:00Z","completed_at":null,"has_started":false,"total_exercises":1,"answered_exercises":0,"skipped_exercises":0,"exercises":[{"id":"<exercise UUID>","concept_id":"<concept UUID>","exercise_type":"multiple_choice","question":"Choose the answer","content":{"options":[{"id":"a","text":"One"},{"id":"b","text":"Two"},{"id":"c","text":"Three"},{"id":"d","text":"Four"}]},"difficulty":"easy","position":0,"skipped_at":null,"revealed_at":null}],"results":{}}
   ```

3. `GET /api/practice/sessions/{session_id}/` recovers the same ordered snapshot.
   The server sets `has_started` after it saves an answer attempt, skip, or flashcard reveal.
   An untouched session stays available for reuse and has `has_started: false`.
4. `POST .../{session_id}/answer/`, using an option ID actually in this assignment:

   ```json
   {"exercise_id":"<choice UUID>","submission_id":"<new UUID>","answer":{"option_id":"b"},"response_time_ms":1200}
   ```

   A successful evaluation has these fields:

   ```json
   {"attempt_id":"<attempt UUID>","submission_id":"<submission UUID>","exercise_id":"<choice UUID>","submitted_answer":{"option_id":"b"},"evaluation_status":"completed","evaluation_method":"deterministic","is_correct":true,"score":1.0,"assessment":"correct","feedback":"Stored educational explanation.","correct_answer":{"option_id":"b"},"explanation":"Stored educational explanation.","response_time_ms":1200,"created_at":"2026-12-04T12:01:00Z","evaluated_at":"2026-12-04T12:01:00Z"}
   ```

5. For a blank, send the same envelope with `"answer":{"text":"your answer"}`.
6. For a flashcard, `POST .../{session_id}/reveal/` with
   `{"exercise_id":"<flashcard UUID>"}` returns `exercise_id`, `correct_answer`
   (`{"text":"stored answer"}`), `explanation`, and `revealed_at`. Then submit
   `{"exercise_id":"<flashcard UUID>","submission_id":"<new UUID>","answer":{"rating":"good"}}`.
   Result has `evaluation_method:"self_assessment"`, `rating:"good"`, null
   `is_correct` and `score`, stored feedback and answer, and the common IDs/timestamps.
7. For active recall, send `"answer":{"text":"your explanation"}`. This step
   **uses paid OpenAI credits**. A successful result has common fields plus
   `assessment`, `demonstrated_key_points`, `missing_key_points`, `misconceptions`,
   `correct_answer` (reference/key points) and `explanation`.
8. Retry the exact envelope to verify the same attempt ID is returned. GET session
   and verify `exercises[].attempt` retains submitted answer, status and results.
9. Skip any remaining unsubmitted assignments with `POST .../{session_id}/skip/`
   and `{"exercise_id":"<exercise UUID>"}`. Response is that ID and `"skipped":true`.
10. `POST .../{session_id}/complete/` with `{}` returns the stored metrics described
    above. Unresolved/processing/failed assignments return 409.
11. GET session to retrieve `results`; GET `/api/practice/sessions/?status=completed`
    for `{count,next,previous,results:[...]}` history. Repeat after app restart.
12. With another user's token, session GET and all actions return 404; history
    excludes the session. Unanswered assignments must have no answer/explanation.

## Verification and optional model quality evaluation

Normal automated tests mock OpenAI and run PostgreSQL constraints/concurrency:

```sh
.venv/bin/python manage.py check
.venv/bin/python manage.py test --noinput
```

The optional dataset includes correct, equivalent, partial, misconception,
incorrect, irrelevant, empty and prompt-injection cases with expected score ranges.
It is independent of normal test discovery. The following first command refuses
to call OpenAI; the second requires configured credentials and explicit paid opt-in:

```sh
.venv/bin/python manage.py evaluate_recall_quality
.venv/bin/python manage.py evaluate_recall_quality --allow-paid
```

The report prints model, prompt hash, per-case assessment/score and pass count.
Review real feedback/semantic quality separately when changing model or rubric;
small examples are a baseline, not proof of grading quality. No live quality run
is part of implementation verification.

The local OpenAPI contract and generated Postman requests are in `postman/`.
Use a private local bearer token and valid IDs to run the manual requests. The
separate `Practice Auth Smoke` collection makes only unauthenticated requests;
its assertions verify 401 responses and never consume OpenAI credits.

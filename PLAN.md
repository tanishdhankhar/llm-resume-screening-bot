# Plan: from prototype to something an HR team could actually run

**Vision:** get this to a state where a real company's HR/recruiting team could deploy it
and review candidates with it — not a demo, a tool they'd trust with real applicants' data
and real hiring decisions.

This plan is grounded in what's actually in the repo today (`app/main.py`,
`app/database/*`, `app/utils/contact_extractor.py`, `config.json`), not a generic
"add auth and tests" checklist. Each item below points at the specific code.

---

## What already works

- Real LLM-backed extraction (Ollama) with retry logic and prompt-level domain
  classification, not just keyword matching.
- A properly normalized SQLAlchemy schema (`app/database/models.py`) — candidates,
  resumes, job postings, applications, with FKs and a uniqueness constraint.
- A reasonably rich skill taxonomy in `config.json` (44 frontend skills, 33 backend,
  36 devops, 33 ml, plus 23 skill aliases) — this is the part that's tedious to build
  and it's already done.
- No secrets or PII are currently tracked in git (`.env`, `*.db`, and `data/resumes/`
  are correctly kept out of version control). Good instinct — keep it that way as the
  checklist below adds more moving parts.

---

## Critical blockers (fix before anyone outside you touches it)

### 1. The database layer is built but not connected — every result is thrown away
`app/database/crud.py`, `app/database/models.py`, and `app/database_routes.py` are a
complete, working persistence layer. But `add_to_main.py` — the file that wires
`db_router` and `init_db()` into `app/main.py` — was never actually applied. Check:
`grep include_router app/main.py` returns nothing. `batch_match` and
`upload_and_match` never touch the database at all.

**Why this blocks HR use:** an HR user runs a batch match, closes the tab, and every
score, ranking, and candidate is gone. There's no history, no way to revisit a
shortlist, no audit trail. This is the single highest-priority fix.

**Fix:** apply `add_to_main.py`'s changes for real, then delete it. Wire
`batch_match`/`upload_and_match` to call `CandidateCRUD`, `ResumeCRUD`,
`JobPostingCRUD`, `ApplicationCRUD` so every match is persisted, not just returned.

### 2. No auth, wide-open CORS — this handles real people's PII
`app.add_middleware(CORSMiddleware, allow_origins=["*"], ...)` and there is no API key,
session, or login anywhere. Anyone who finds the URL can upload resumes or read
candidate data (once #1 is fixed and there's data to read).

**Fix:** minimum bar is an API key check on every route before this ever sees a real
candidate's resume. If multiple recruiters/companies will use it, that becomes real
auth + per-org data isolation — but API-key gating is the non-negotiable floor.

### 3. Blocking HTTP calls inside `async def`, run serially, no concurrency limit
`call_ollama_robust` (`app/main.py:87`) uses `requests.post` — a **synchronous** call —
inside an `async` function, with up to 5 retries and a 300s timeout each. `batch_match`
then calls this **in a plain `for` loop**, one resume at a time, up to 50 files.

**Why this matters for HR specifically:** a 50-resume batch, worst case, serializes to
tens of minutes, and every `requests.post` call blocks the entire event loop while it
runs — so the API can't serve any other request in the meantime, not even a health
check. One slow/stuck resume analysis stalls everyone.

**Fix:** switch to `httpx.AsyncClient`, and run the batch with `asyncio.gather` behind
a `Semaphore` (e.g. 5 concurrent) so 50 resumes don't run strictly sequentially but also
don't hammer Ollama with 50 parallel requests.

### 4. Errors are swallowed silently everywhere
`except: pass` / bare `except:` in `call_ollama_robust` and `ConfigurationManager`.
There's no logging module — only `print()`. If an LLM call fails all 5 retries, or a
PDF fails to parse, the candidate just silently gets a near-empty analysis with no
signal to HR that something went wrong for that specific resume.

**Fix:** replace `print` with Python's `logging` module, replace bare `except:` with
specific exception handling, and surface per-resume failures in the API response
(e.g. `"failed": [{"filename": ..., "reason": "LLM returned no valid JSON after 5 retries"}]`)
instead of dropping them.

### 5. Contact info extraction is dead code, and has a bug
`app/utils/contact_extractor.py` is never imported or called from anywhere in
`app/main.py` — `grep -rn contact_extractor app/` outside its own file returns
nothing. It's also got a real bug: lines 23 and 27 —
```python
linkedin = f"<https://{linkedins>[0]}" if linkedins else None
github = f"<https://{githubs>[0]}" if githubs else None
```
`linkedins>[0]` compares the whole list to `[0]` instead of indexing `linkedins[0]` —
this doesn't even run correctly if called.

**Why this matters:** right now the only "candidate identity" in a match result is
`extract_filename_as_candidate_name`, which just strips `.pdf`/`.docx` and underscores
from whatever the uploader named the file. A resume named `IMG_2384_final_v2.pdf`
becomes a garbage candidate name. HR needs real name/email/phone/LinkedIn pulled from
the resume *text*, not the filename.

**Fix:** fix the two f-strings, wire `extract_contact_info` into
`analyze_resume_with_quality` (or call it alongside), and return real contact fields in
every match result — plus persist them via `CandidateCRUD.get_or_create`.

### 6. No real test suite
`test_db.py` is a 14-line script with `print()` statements and zero `assert`s — it's a
manual smoke check, not a test suite, and it doesn't touch the matching/scoring logic
at all, which is the highest-risk code in the repo (it's what produces the number HR
acts on).

**Fix:** add `pytest` with actual assertions covering: `skills_match` edge cases,
`calculate_project_quality_score`, and `calculate_smart_ranking` against fixed
input/output pairs. These are pure functions — cheap to test, and they're exactly the
logic a company would ask "how do you know this works?" about.

### 7. No README
There's currently nothing describing what this does, how to run it, or its
limitations. A company evaluating this has to read `main.py` cold. This is a same-day
fix and should happen early — see Phase 0.

---

## Phase 0 — repo hygiene (do this first, it's cheap)

- [x] Delete `app/main.py.backup` (an abandoned v3.0 rewrite with a different request
      shape — dead weight, confusing to anyone reading the repo).
- [x] Delete `add_to_main.py` — done as part of Phase 1, once its changes were
      actually applied (superseded, really — `main.py` now wires routes/DB init
      directly rather than via the patch this file described).
- [x] Add `data/`, `logs/`, `resume_screening.db` explicitly to `.gitignore` (was
      already covered by `*.db`, but made explicit).
- [x] Write a real `README.md`: what it does, setup steps (Ollama install + model pull),
      how to run it, and an honest "current limitations" section (no auth yet, no
      persistence yet, local-LLM only).
- [x] Add `requirements.txt` — **this didn't exist at all.** There was no dependency
      manifest anywhere in the repo (no `requirements.txt`, no `pyproject.toml`), so
      nobody could actually `pip install` this from a clean clone. Reconstructed from
      the actual imports in `app/*.py` (fastapi, uvicorn, pydantic, sqlalchemy,
      python-dotenv, requests, pypdf, python-docx).
- [x] Add `.env.example` — also didn't exist. Worth noting: `.env` currently only
      feeds `DATABASE_URL` (`app/database/connection.py`); the LLM provider/model
      settings that look like they'd be env-configurable actually live in
      `config.json` instead. `.env` has `LLM_PROVIDER`, `OLLAMA_MODEL`, etc. keys that
      are set locally but **never read by any code** — dead config, not just dead
      code. Worth consolidating onto one config mechanism in Phase 2.

## Phase 1 — make it correct and connected ✅ done

- [x] Wire the database layer into `batch_match`/`upload_and_match` (item 1). Both
      endpoints now persist `Candidate`/`Resume`/`JobPosting`/`Application` rows via
      the existing CRUD layer; `add_to_main.py` is now redundant and can be deleted
      (its changes are superseded by how `main.py` wires things now — routes are
      registered directly, DB init happens via a `lifespan` handler, not `on_event`).
- [x] Fix blocking I/O + add concurrency (item 3). Switched `call_ollama_robust` from
      `requests` (sync) to `httpx.AsyncClient`; `batch_match` now processes resumes
      concurrently via `asyncio.gather` behind a `Semaphore(5)` instead of one at a
      time in a `for` loop.
- [x] Replace bare `except:`/`print` with logging + surfaced per-file errors (item 4).
      Added `logging` throughout; `batch_match` now returns a `failed` list with a
      reason per resume instead of silently dropping failures. Also fixed a real bug
      found while doing this: `ConfigurationManager` loaded `config.json` via a
      **relative path**, so running the app from any directory other than the repo
      root (e.g. the README's own `cd app && uvicorn main:app`) silently fell back to
      an empty skill database through the bare `except:` — the app would run and
      return 200s with garbage matches, with zero indication anything was wrong. Now
      resolved via an absolute path anchored on `__file__`, and the fallback logs an
      error instead of failing silently.
- [x] Fix and wire in `contact_extractor.py` (item 5). Fixed the broken f-strings and
      wired `extract_contact_info` into both endpoints — match results and persisted
      `Candidate` rows now carry real email/phone/LinkedIn/GitHub/name instead of a
      name guessed from the uploaded filename.
- [x] Add the `pytest` suite for the scoring/matching logic (item 6). 22 tests across
      `tests/test_scoring.py` (skills matching, project quality scoring, the full
      ranking function including the fullstack-folding behavior) and
      `tests/test_contact_extractor.py` (includes a regression test for the f-string
      bug above). All passing — verified by actually running them, not just writing
      them.

**Also found and fixed while implementing this (not in the original list):**
- `python-multipart` was missing from `requirements.txt` — FastAPI raises at
  import time without it for any route using `File(...)`/`UploadFile`, so the app
  as originally scaffolded could not have started with just the deps I'd written
  down in Phase 0. Caught by actually running the test suite, not just reading code.
- `@app.on_event("startup")` is deprecated in the installed FastAPI version; switched
  to the `lifespan` context-manager pattern.

**Verified, not just written:** booted the app in-process (`TestClient`), confirmed
the `lifespan` handler creates the database, and hit `GET /api/db/stats` — the
previously-orphaned DB routes now return real data.

## Phase 2 — make it trustworthy enough for a hiring decision ✅ done

- [x] API-key auth minimum, CORS locked to a real origin (item 2). Added
      `require_api_key` (checks `X-API-Key` against `API_KEY` via
      `secrets.compare_digest`) as a dependency on `/batch_match`,
      `/upload_and_match`, and every `/api/db/*` route. With `API_KEY` unset it's a
      no-op (logs a startup warning) so local dev still works with zero config.
      `CORSMiddleware` now reads `ALLOWED_ORIGINS` from env instead of a hardcoded
      `["*"]`, same unset-is-a-warning-not-a-block pattern.
- [x] Externalize scoring weights to `config.json` under `matching.weights`
      (`skill_match: 0.45, experience_match: 0.15, project_score: 0.40` — the same
      split the code already used, now configurable instead of hardcoded).
      **Found and fixed while doing this:** the project-score component was
      pre-scaled to a 0–40 range before being added to the final score and reported
      that way in `breakdown.project_score`, inconsistent with `skill_match`/
      `experience_match` which are always 0–100. Refactored so all three components
      are 0–100 and the *weight* alone determines their contribution — same default
      output as before, but now actually configurable and internally consistent.
      Covered by `tests/test_auth_and_weights.py`.
- [x] Add an audit trail. `Resume`/`JobPosting` gained `raw_llm_output` (JSON) +
      `llm_model` columns; `Application` gained `weights_used` (a snapshot of the
      weights active when that score was computed, so changing `config.json` later
      doesn't retroactively change what a past score meant).
      **Found and fixed while doing this — this one mattered:** `analyze_resume_with_quality`
      and `analyze_job_deep` both mutate the LLM's response dict *in place*
      (normalizing skill names, forcing ML domains, adding quality scores) — and
      that dict is the same object sitting in `analysis_cache`. Storing it directly
      as the "raw" audit record would have just stored the already-processed
      result, defeating the entire point. Fixed by `copy.deepcopy`-ing the response
      immediately after the LLM call, before any mutation, in both functions.
- [x] Detect and flag empty/near-empty extracted text — this was already done as
      part of Phase 1 (both endpoints return an error instead of silently scoring
      empty text).
- [x] De-dup candidates by contact info. `CandidateCRUD.get_or_create` now falls back
      to matching by phone when no email is present (email still wins when both are
      available). Still not fuzzy — a candidate with a different email *and* phone
      (or neither extracted) still creates a second row; noted in the README's
      current-limitations section rather than claimed as solved.
- [x] Replace/bound the in-memory `analysis_cache`. Now an `OrderedDict` with
      LRU eviction past `MAX_CACHE_ENTRIES` (500) instead of growing unbounded.
      Also added a DB-level check ahead of it: `process_one_resume` and
      `upload_and_match` now check `ResumeCRUD.get_by_hash` *before* calling the
      LLM at all — a resume already analyzed (same file bytes) reuses the stored
      analysis and skips the LLM call entirely, not just skips re-persisting it
      (this was a real gap in the Phase 1 wiring: it persisted per-hash but always
      re-ran the LLM regardless).

**Verified, not just written:** 36 tests passing (14 new: auth unit tests, an
end-to-end `TestClient` check that auth is actually wired onto the routes and not
just correct in isolation, configurable-weights tests, and DB-level CRUD tests for
the phone dedup and audit-field persistence against a real SQLite session). Also
re-ran the in-process boot test with `API_KEY` set: confirmed 401 with no/wrong key,
200 with the correct key, and inspected the SQLite schema directly to confirm the
new `raw_llm_output`/`llm_model`/`weights_used` columns exist on a freshly
initialized database.

## Phase 3 — make it something you can actually hand to a company ✅ done

- [x] Abstract the LLM provider behind an interface. New `app/llm_client.py`:
      `call_llm(provider, prompt, ...)` dispatches to `ollama` (existing httpx path),
      `anthropic` (official `anthropic` SDK), or `openai` (official `openai` SDK).
      Provider SDKs are imported lazily so an Ollama-only deployment doesn't need
      them installed. Each provider function translates its SDK's exceptions into
      `LLMProviderError(retryable: bool)` — a bad API key or invalid model fails
      fast instead of burning through all 5 retries with a 3s sleep between each
      (that was real wasted time before this: an auth failure used to take ~15s to
      report instead of failing on the first attempt).
      `resolve_llm_settings()` lets `LLM_PROVIDER`/`LLM_MODEL`/`OLLAMA_BASE_URL` env
      vars override `config.json` at deploy time — and this is also where the
      `LLM_PROVIDER`/`OLLAMA_BASE_URL`/`OLLAMA_TIMEOUT` env vars flagged as *dead*
      config back in Phase 0 actually got wired up for real. Switching provider via
      env without also setting a model now falls back to that provider's own
      default (`claude-opus-5` / `gpt-4o-mini`) instead of silently reusing
      config.json's Ollama model — a bug I'd have shipped if I'd wired the env
      override naively.
      **Confidence note:** the Anthropic path was written against the current
      Anthropic API skill/docs loaded in-session. The OpenAI path uses the
      well-established `chat.completions` + `response_format: json_object` pattern
      from training knowledge, without a live doc check — flagged in the README as
      the one piece of this phase I'd want verified against a real OpenAI key
      before relying on it.
- [x] Minimal upload + results UI at `/ui` (`app/static/index.html`, served via
      `StaticFiles`). Vanilla HTML/CSS/JS, no build step, no external requests
      besides the API itself. API key field (persisted to `localStorage`), job
      title + description, multi-file upload, a ranked results table with
      contact info and matched skills, and a separate failed-resumes panel. The
      page itself is unauthenticated (it's just static HTML); the `/batch_match`
      call it makes carries whatever API key was entered.
- [x] `Dockerfile` (python:3.11-slim, `uvicorn app.main:app`) + `.dockerignore` +
      `docker-compose.yml` bundling a local Ollama container for a genuinely
      runnable local deployment. README's new "Deployment" section covers both
      single-container (external/hosted LLM) and compose (bundled Ollama) paths,
      plus the volume-mount note for `DATABASE_URL` so the SQLite file survives a
      container restart instead of living in the container's writable layer.
      **Not verified by actually running it** — the Docker daemon wasn't available
      in this environment (`docker info` hung/failed). Reviewed by hand, consistent
      with everything else in the repo, but flagging this honestly rather than
      claiming a build test that didn't happen.
- [x] Per-batch cost/size visibility. `batch_match` now rejects a batch over
      `matching.max_batch_bytes` (default 20MB, `MAX_BATCH_BYTES` env override)
      — checked against raw upload bytes *before* the job-analysis LLM call runs,
      not after (a batch about to be rejected shouldn't still pay for one LLM
      call first — fixed this ordering while implementing it). Successful
      responses include `estimated_input_tokens`, a chars/4 heuristic computed
      from the actual extracted resume text plus the job description — clearly
      documented as a rough estimate, not a real per-provider tokenizer count or
      a dollar figure.

**Verified, not just written:** 48 tests passing (12 new: env-var precedence for
`resolve_llm_settings`, the markdown-fence JSON extraction helper, retryable vs.
non-retryable error handling in the retry loop — mocked, no real provider calls —
and an end-to-end batch test using a real minimal PDF through the full pipeline
with only the LLM calls mocked, confirming the byte-limit guard fires before any
LLM call and that `estimated_input_tokens` shows up on a successful response).
Also booted the app in-process and confirmed `/ui/` and `/ui/index.html` both
serve the page correctly through the `StaticFiles` mount.

---

## What NOT to claim about this project right now

All four original "don't claim" items (persistence, contact extraction, tests,
auth) were closed out in Phases 1–2 and are no longer true — see the README's
"Current limitations" section for what's genuinely still open, which is now
mostly about depth (real per-user auth vs. one shared key, fuzzy dedup, precise
cost tracking) rather than missing features entirely. Two things from this phase
specifically:

- **Don't claim the Docker setup is tested** — it's written and internally
  consistent but wasn't built/run in this environment (no Docker daemon
  available). Build it yourself before deploying from it.
- **Don't claim the OpenAI provider path is verified** — written from stable,
  well-known SDK patterns but not checked against a live API call or a current
  doc reference the way the Anthropic path was. Test it with a real key first.

The honest pitch at this point: an LLM-backed screening tool with persistence, an
audit trail, explainable/configurable scoring, a choice of LLM providers, a usable
UI, and a real deployment path — genuinely something an HR team could pilot, with
the remaining gaps being about hardening (real multi-tenant auth, precise cost
tracking) rather than missing functionality.

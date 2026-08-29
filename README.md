# LLM Resume Screening Bot

A FastAPI service that scores resumes against a job description using an LLM —
Ollama (local, free), Anthropic, or OpenAI. Upload a job description and up to 50
resumes (PDF/DOCX); it extracts skills and projects from each resume, classifies
projects by domain (frontend, backend, ML, devops, fullstack, mobile), and returns
a ranked, weighted, auditable match score per candidate. Includes a minimal web UI
(`/ui`) as well as the raw API.

## How it works

1. `analyze_job_deep` — extracts required skills and detects the job's primary
   domain from the job description (via the LLM, with a keyword-based fallback).
2. `analyze_resume_with_quality` — extracts skills, projects, and years of
   experience from resume text, then classifies each project's domain and scores
   its quality (complexity, scale, stack breadth, originality).
3. `calculate_smart_ranking` — combines skill match (45%), experience match (15%),
   and project quality/relevance (40%) into a single 0–100 score per candidate.
   Weights are configurable — see `config.json` → `matching.weights`.

Skill matching is config-driven: `config.json` holds a per-domain skill taxonomy
(~150 skills across 6 domains) and skill aliases (e.g. "JS" → "javascript") so
matching isn't purely exact-string.

## Setup

1. Install Python dependencies:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env`.
3. Choose an LLM provider (see "LLM providers" below) and configure it.
4. Set `API_KEY` in `.env` before pointing this at real candidate data — every
   endpoint is unauthenticated otherwise (the app logs a warning at startup if
   it's unset, but still runs, for local dev). Also set `ALLOWED_ORIGINS` to your
   frontend's origin rather than leaving CORS open to `*`.

## Running it

```bash
uvicorn app.main:app --reload
```

The API is served at `http://localhost:8000`. Interactive docs (Swagger UI) are at
`http://localhost:8000/docs`. A minimal upload-and-review UI is at
`http://localhost:8000/ui/`.

## LLM providers

Set via `config.json` → `llm.provider` (default `ollama`), or override at
deploy time with the `LLM_PROVIDER` env var (useful for pointing the same Docker
image at a different provider without editing `config.json`). `LLM_MODEL`
similarly overrides `llm.model`, and `OLLAMA_BASE_URL` overrides `llm.base_url`.

- **`ollama`** (default) — free, runs locally, no API key needed.
  ```bash
  ollama pull llama3.2
  ollama serve
  ```
- **`anthropic`** — set `ANTHROPIC_API_KEY` in `.env`. Default model
  `claude-opus-5`.
- **`openai`** — set `OPENAI_API_KEY` in `.env`. Default model `gpt-4o-mini`.

Switching provider without setting a model falls back to that provider's own
default rather than reusing `config.json`'s Ollama model.

> The Anthropic path uses the official `anthropic` SDK and was written against
> current API docs. The OpenAI path uses the official `openai` SDK but — unlike
> the Anthropic path — wasn't checked against a live reference doc while writing
> it; verify it end-to-end before relying on it in production.

## Endpoints

All endpoints require an `X-API-Key` header matching `API_KEY` once it's set (see
Setup above); with `API_KEY` unset they're open, for local dev.

- `POST /upload_and_match` — one resume + a job description, returns a single
  match result. Persists the candidate, resume, job posting, and application.
- `POST /batch_match` — up to 50 resumes + a job description, processed
  concurrently, returns candidates ranked by score (highest first) plus a `failed`
  list for any resume that couldn't be parsed or scored, and an
  `estimated_input_tokens` figure (rough — chars/4, not a real tokenizer count).
  Batches over `matching.max_batch_bytes` (default 20MB, override with
  `MAX_BATCH_BYTES`) are rejected before any LLM call is made.
- `GET /api/db/candidates`, `GET /api/db/candidates/search`, `GET /api/db/jobs`,
  `GET /api/db/applications/{job_id}`, `GET /api/db/stats` — read back what's been
  persisted.

Each match result also includes a `contact` object (email/phone/LinkedIn/GitHub/name
extracted from the resume text), not just a filename-derived guess.

A resume that's already been analyzed (same file bytes, by hash) skips the LLM call
entirely on a repeat submission — its stored analysis is reused directly.

## Explaining a score

Every score is auditable after the fact:
- `Resume.raw_llm_output` / `Resume.llm_model` — the unmodified LLM response used to
  extract that candidate's skills/projects, and which model produced it.
- `JobPosting.raw_llm_output` / `JobPosting.llm_model` — same, for the job's
  extracted requirements.
- `Application.weights_used` — a snapshot of the scoring weights (from
  `config.json`) active when that score was computed, so changing weights later
  doesn't retroactively change what a past score meant.

## Running the tests

```bash
pip install -r requirements.txt  # includes pytest
pytest tests/ -v
```

The test suite covers the scoring/matching logic, contact extraction, auth, the
provider-abstraction retry/error handling, and the batch-size guard — all with the
LLM and a real (in-memory or temp-file) database, no live Ollama/Anthropic/OpenAI
connection required.

## Deployment

**Single container**, pointed at an external Ollama instance or a hosted provider:
```bash
docker build -t resume-screening-bot .
docker run -p 8000:8000 \
  -e API_KEY=your-key \
  -e ALLOWED_ORIGINS=https://your-frontend.example.com \
  -e LLM_PROVIDER=anthropic -e ANTHROPIC_API_KEY=sk-ant-... \
  -e DATABASE_URL=sqlite:////data/resume_screening.db \
  -v resume_data:/data \
  resume-screening-bot
```
Mount a volume and point `DATABASE_URL` at a path inside it (as above), or point
`DATABASE_URL` at a real Postgres/MySQL instance — without one, the SQLite file
lives inside the container's writable layer and is lost when the container is
removed.

**Docker Compose** (bundles a local Ollama container, no API key needed):
```bash
docker compose up -d
docker compose exec ollama ollama pull llama3.2   # once, after first startup
```
Set `API_KEY`/`ALLOWED_ORIGINS` in a `.env` file next to `docker-compose.yml`
before exposing this beyond your own machine.

## Current limitations

This is an early-stage prototype, not a production HR tool yet. Specifically, as of
now:

- **API-key auth is a floor, not real auth.** One shared key gates all endpoints —
  there's no per-user login or per-organization data isolation yet, so this still
  isn't safe to expose to multiple untrusted parties.
- **De-duplication is email/phone-based, not fuzzy.** A candidate resubmitting with
  a different email *and* phone (or neither extracted) still creates a second
  `Candidate` row.
- **Cost visibility is a rough estimate, not billing-grade.** `estimated_input_tokens`
  uses a chars/4 heuristic, not each provider's real tokenizer, and there's no
  actual dollar-cost tracking or per-user spend limits.
- **The OpenAI provider path is unverified** — see the note under "LLM providers".
- **The UI is intentionally minimal** — one page, no auth session (just an API-key
  field), no history/search view for past batches even though the data is
  persisted and reachable via `/api/db/*`.

See [`PLAN.md`](./PLAN.md) for the full roadmap to close these gaps, in priority
order.

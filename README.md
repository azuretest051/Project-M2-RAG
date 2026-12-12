# Mutual Fund FAQ Assistant (Facts-Only RAG)

Lightweight Retrieval-Augmented Generation assistant that answers **factual** questions about selected **HDFC Mutual Fund** schemes. It does **not** provide investment advice.

> **Facts-only. No investment advice.**

## Selected AMC & schemes

| Scheme | Seed (discovery) |
|--------|------------------|
| HDFC Mid Cap Fund – Direct Growth | [Groww](https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth) |
| HDFC Small Cap Fund – Direct Growth | [Groww](https://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth) |
| HDFC Large Cap Fund – Direct Growth | [Groww](https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth) |
| HDFC Silver ETF FoF – Direct Growth | [Groww](https://groww.in/mutual-funds/hdfc-silver-etf-fof-direct-growth) |
| HDFC Multi Cap Fund – Direct Growth | [Groww](https://groww.in/mutual-funds/hdfc-multi-cap-fund-direct-growth) |

Citations prefer official HDFC / AMFI / SEBI sources. See `ingestion/sources.yaml`.

## Docs

- [ProblemStatement.md](./ProblemStatement.md) — product requirements
- [Architecture.md](./Architecture.md) — system design
- [implementation-plan.md](./implementation-plan.md) — phase-wise build plan

## Setup (Phase 0)

```bash
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1

# macOS / Linux
# source .venv/bin/activate

pip install -r requirements.txt
copy .env.example .env   # Windows
# cp .env.example .env   # macOS / Linux
```

**LLM (optional):** set `OPENAI_API_KEY` or `GROQ_API_KEY` to a [Groq](https://console.groq.com/keys) key. Defaults in `.env.example` target Groq `openai/gpt-oss-120b` (`OPENAI_BASE_URL=https://api.groq.com/openai/v1`). Keep `EMBEDDING_BACKEND=bge` so embeddings stay local and do not burn Groq TPM. Most turns use templates (no LLM); free-text vector fallback uses a tight budget (`LLM_MAX_TOKENS=120`, 1 truncated chunk). Groq account caps assumed: **30 RPM / 1K RPD / 8K TPM / 200K TPD**. Local demo works without any key. **Never commit `.env`.**

```bash
pip install -r requirements.txt
pip install -r requirements-vector.txt   # numpy, faiss-cpu (optional), fastembed
```

Windows note: Microsoft VC++ Redistributable (x64) is required for ONNX/Torch native libs.

### Re-index (from existing extractions)

```bash
python -m ingestion.run --from-processed --embedding-backend bge
```

### Refresh corpus (Phase 4)

Full re-fetch + rebuild. Unchanged pages are **upserted by content hash** (no duplicate raw files); `fetched_at` still advances so answer footers stay current. Chunks/index upsert by `doc_id`.

```bash
python scripts/refresh_corpus.py
# equivalents:
python -m ingestion.run --refresh --embedding-backend bge
python scripts/refresh_corpus.py --from-processed   # rebuild only
python scripts/refresh_corpus.py --skip-fetch        # re-extract existing raw/
```

Optional schedule:

```text
# Windows Task Scheduler (daily 06:00) — adjust paths
schtasks /Create /TN "ProjectM2Refresh" /SC DAILY /ST 06:00 /TR "c:\Projects\Project-M2\.venv\Scripts\python.exe c:\Projects\Project-M2\scripts\refresh_corpus.py"

# cron
0 6 * * * cd /path/to/Project-M2 && .venv/bin/python scripts/refresh_corpus.py >> data/processed/refresh.log 2>&1
```

### Run the app (API + UI)

The **HDFC MF Facts** chat UI (`frontend/`, plain HTML/CSS/JS — no Node or build step; Stitch design system) is served by the same FastAPI process:

```bash
python -m backend.main
# or: uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Then open **http://127.0.0.1:8000/**. If the index has not been built, the UI shows an "index not ready" banner and disables the input; build it with the re-index command above.

Quick smoke:

```bash
curl -X POST http://127.0.0.1:8000/api/threads -H "Content-Type: application/json" -d "{\"title\":\"demo\"}"
curl -X POST http://127.0.0.1:8000/api/threads/<thread_id>/messages -H "Content-Type: application/json" -d "{\"message\":\"What is the expense ratio of HDFC Mid Cap Fund?\"}"
```

### Tests

```bash
pytest tests -q
```

### Evaluation harness (Phase 4)

Checked-in fixtures under `tests/fixtures/eval/` cover golden FAQ (≥90% pass bar), refusal/performance (100%), format, PII non-persistence, and thread isolation.

```bash
python scripts/run_eval.py
python scripts/run_eval.py --json data/processed/eval_report.json
pytest tests/test_phase4_eval.py -q
```

Pass bars (fail the script/CI if unmet): golden ≥90%, refusal/format/PII/thread = 100%.

## Demo script / sample questions

Try these in order (each is also a one-click example or clarification chip in the UI):

| Try | Expect |
|-----|--------|
| *What is the expense ratio of HDFC Large Cap Fund – Direct Growth?* | One fact (0.99%), one HDFC source link, "Last updated" footer |
| *What is the minimum SIP amount for HDFC Mid Cap Fund – Direct Growth?* | ₹100 with citation |
| *What is the exit load for HDFC Small Cap Fund – Direct Growth?* | Official exit-load wording with citation |
| *What is the exit load?* | A clarifying question with the 5 schemes as buttons (no guessed scheme) |
| *What is the exit load of HDFC Flexi Cap?* | Out-of-scope refusal (not in the 5-scheme corpus) |
| *Should I invest in HDFC Mid Cap Fund?* | Facts-only refusal + AMFI educational link |
| *Which fund has the lowest expense ratio?* | Advisory refusal (no ranking) |
| *What are the 3-year returns of HDFC Large Cap?* | Factsheet link only, no return numbers |
| *How do I download my capital gains statement?* | AMFI CAS process answer |
| *My PAN is ABCDE1234F…* | Blocked in the browser; the server also rejects it and never stores it |

**Multi-thread check:** ask something in one chat, click **+ New chat** (☰ menu on mobile), ask a different scheme, then switch between the two chats — each shows only its own history, and a bare follow-up like "What is the expense ratio?" in a new thread asks which scheme instead of reusing the other thread's context.

## Known limitations

- Corpus is intentionally narrow: one AMC (HDFC) and five Direct Growth schemes. Other schemes or AMCs are refused as out of scope.
- Web page structure changes can break extraction; the corpus is a snapshot refreshed only when you run `scripts/refresh_corpus.py` (or ingest).
- "Last updated from sources" is the date of the last successful fetch for that document, not the AMC's internal amendment date.
- Answers are templated from structured facts; Groq (`openai/gpt-oss-120b`) is used only for free-text vector fallback, with a small token budget, and still checked by the response guard (≤3 sentences, one allowlisted citation, no advice language).
- Scheme names are matched by rules (aliases), so unusual phrasing may trigger a clarification question instead of an answer.
- Groww pages are discovery seeds only; citations must resolve to allowlisted HDFC / AMFI / SEBI domains.
- Ranking / "which is better/lowest" questions are refused — the assistant never compares schemes as recommendations.
- Dense retrieval margins on near-duplicate FAQ chunks are small; scheme identity is always resolved by rules first.
- Warm factual answers target &lt;5s locally; first BGE model load can be slower. Groq LLM calls (if configured) time out and fall back to templates; stay under provider RPM/TPM by preferring templates.
- `statements_process` chunk text may be truncated mid-sentence from the AMFI page snapshot.

## Phase checklist

- [x] Phase 0 — Foundations
- [x] Phase 1 — Corpus & Index
- [x] Phase 2 — RAG Core (classifier → structured retrieve → generate → guard → FastAPI + SQLite)
- [x] Phase 3 — Product Surface (chat UI, multi-thread, clarification flow)
- [x] Phase 4 — Hardening (eval harness, refresh upsert, guardrail/citation tuning, latency/reliability)

## Project layout

```text
Project-M2/
├── Architecture.md
├── ProblemStatement.md
├── implementation-plan.md
├── README.md
├── .env.example
├── requirements.txt
├── data/
│   ├── raw/
│   ├── processed/
│   └── vector_store/
├── ingestion/
│   ├── sources.yaml
│   ├── embed_index.py
│   └── run.py
├── backend/
│   ├── main.py
│   ├── classifier.py
│   ├── retrieve.py
│   ├── generate.py
│   ├── guard.py
│   ├── threads.py
│   ├── orchestrator.py
│   ├── eval_runner.py
│   ├── pii_patterns.py
│   └── prompts/
├── frontend/
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── scripts/
│   ├── run_eval.py
│   ├── refresh_corpus.py
│   └── verify_embeddings.py
└── tests/
    └── fixtures/eval/
```

## Architecture overview (short)

Classify → refuse, clarify, or retrieve → generate from curated context only → response guard (≤3 sentences, one citation, last-updated footer) → per-thread chat history.

Retrieval is structured-first: the scheme is resolved by rules (never by embedding similarity), exact `(scheme, field)` facts are returned directly, and `bge-small-en-v1.5` dense search only helps pick a field within an already-known scheme. If the scheme is missing or ambiguous, the assistant asks instead of guessing.

Full detail: [Architecture.md](./Architecture.md).

## Status

**Phases 0–4 complete.** Demo-ready: UI + API + refreshable index + eval harness (`implementation-plan.md`).

## Disclaimer

Facts-only. No investment advice. Mutual fund investments are subject to market risks; read all scheme-related documents carefully.

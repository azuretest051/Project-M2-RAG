# Implementation Plan: Mutual Fund FAQ Assistant (Facts-Only RAG)

This plan turns [Architecture.md](./Architecture.md) into a phase-wise build sequence. Each phase has goals, concrete tasks, deliverables, and exit criteria. Do not start a phase until the previous phase’s exit criteria pass.

**Selected AMC:** HDFC Mutual Fund  
**Corpus:** 5 Direct Growth schemes (Mid Cap, Small Cap, Large Cap, Silver ETF FoF, Multi Cap)  
**Stack baseline (from Architecture):** Python + FastAPI backend, Chroma/FAISS vector store, SQLite threads, minimal Next.js or Streamlit UI

---

## Phase Map

| Phase | Name | Outcome |
|-------|------|---------|
| 0 | Foundations | Repo skeleton, source allowlist, templates, env |
| 1 | Corpus & Index | Ingested facts + vector index with provenance |
| 2 | RAG Core | Classifier → retrieve → generate → guard API |
| 3 | Product Surface | Minimal UI + multi-thread chat + README |
| 4 | Hardening | Eval harness, refresh job, guardrail polish |

```text
Phase 0 ──► Phase 1 ──► Phase 2 ──► Phase 3 ──► Phase 4
  skeleton    corpus       API chat     UI/threads    eval/refresh
```

---

## Phase 0 — Foundations

**Goal:** Project skeleton and compliance contracts ready before any scraping or LLM calls.

### Tasks

1. **Repo layout**
   - Create folders per Architecture §10: `data/`, `ingestion/`, `backend/`, `frontend/`, `tests/`
   - Add `.gitignore` (`.env`, `data/raw/`, `data/vector_store/`, `__pycache__/`, etc.)
   - Add `.env.example` with placeholders: `OPENAI_API_KEY` (or chosen LLM), embedding model name, vector path

2. **Source allowlist (`ingestion/sources.yaml`)**
   - List 5 Groww seed URLs as discovery entry points
   - Map each scheme → preferred official citation targets (HDFC AMC scheme/factsheet URLs where available)
   - Add AMFI / SEBI educational URLs for refusal responses
   - Document source policy: answers cite official sources, not blogs

3. **Response contracts**
   - Draft factual system prompt (max 3 sentences, one citation, last-updated footer)
   - Draft refusal template (facts-only + educational link)
   - Draft performance template (factsheet link only, no return math)
   - Store under `backend/prompts/`

4. **PII patterns (stub)**
   - Define regex list for PAN, Aadhaar, account-like numbers, OTP, email, phone
   - Document: rejected inputs must not be persisted

5. **Dependency baseline**
   - Initialize Python project (`requirements.txt` or `pyproject.toml`)
   - Pin core libs tentatively: FastAPI, uvicorn, httpx, beautifulsoup4, chromadb/faiss, openai (or chosen SDK), pydantic, pytest

### Deliverables

- [x] Repo skeleton matching Architecture layout
- [x] `ingestion/sources.yaml`
- [x] Prompt / refusal / performance templates
- [x] `.env.example` + `.gitignore`
- [x] Short `CONTRIBUTING` note or Phase 0 checklist in README stub (optional)

### Exit criteria

- Sources and templates reviewed against Problem Statement constraints
- Project installs cleanly (`pip install -r requirements.txt` or equivalent)
- No API keys committed

### Depends on

- [ProblemStatement.md](./ProblemStatement.md), [Architecture.md](./Architecture.md)

---

## Phase 1 — Corpus & Index

**Goal:** Build a curated, provenance-rich corpus and searchable index for the 5 HDFC schemes.

### Tasks

1. **Fetcher (`ingestion/fetch.py`)**
   - Fetch seed pages (and linked official pages where mapped)
   - Respectful rate limiting + clear User-Agent
   - Save raw HTML/PDF under `data/raw/` with timestamped filenames
   - Record `fetched_at` per document

2. **Extractor (`ingestion/extract.py`)**
   - Clean HTML → text; strip nav/boilerplate
   - Extract scheme name and canonical/official `source_url`
   - Pull FAQ fields where present:
     - expense ratio
     - exit load
     - minimum SIP
     - ELSS lock-in (if applicable; else N/A)
     - riskometer
     - benchmark
     - statement / capital-gains download process notes (if on help pages)

3. **Structured facts store + chunking strategy**
   - Write `data/processed/facts.json` from `extractions.jsonl` with schema from Architecture §6.3
   - Every row includes `source_url` + `fetched_at`
   - **Build rules (from processed-corpus research):**
     - Prefer `role=official_scheme_page` for all scheme FAQ fields (5/5 schemes already complete there)
     - Use Groww `role=seed` only as fill-in if an official field is missing — never as `source_url` for citation
     - Expense ratio must come from structured Direct TER (`terDirecct` / extracted `expense_ratio`), **not** cleaned page text (visible HTML often shows Regular TER, e.g. Mid Cap cleaned text “1.30” vs Direct fact `0.73%`)
     - Lock-in: store explicit `Not applicable` for these non-ELSS schemes
     - Process facts: prefer AMFI CAS page notes; keep HDFC homepage note only as secondary/AMC pointer
     - Skip `factsheets_index` as a fact row (no FAQ fields; ~54 words of chrome only)
   - **Chunking strategy (drives Task 4 implementation):** see detailed rules below — facts-first, not page-sliding-window

4. **Chunker (`ingestion/chunk.py`) — facts-first field chunks**

   **Research snapshot (`data/processed`, 13 docs):**

   | Source role | Count | Cleaned size | FAQ fields | Index? |
   |-------------|------:|--------------|------------|--------|
   | `official_scheme_page` | 5 | ~600–1200 words | 6/6 core fields each | Structured fields only (not full page) |
   | `seed` (Groww) | 5 | ~2700–3300 words | 6/6 (matches official numbers) | No — discovery only |
   | `process_doc` | 2 | ~380–1450 words | `statements_process` | Yes — AMFI primary |
   | `factsheets_index` | 1 | ~54 words | none | Optional single PERFORMANCE pointer only |

   Field value sizes (official): `expense_ratio`/`min_sip`/`riskometer`/`lock_in` are 1–2 tokens raw; `benchmark` ~4–10; `exit_load` ~47–60; AMFI process note ~165 tokens (capped).

   **Do not:**
   - Sliding-window / naive split of cleaned Groww or full official pages (noise, returns tables, CTAs, Regular-TER display)
   - Index seed pages into the vector store
   - Emit bare values like `"0.73%"` without scheme + field labels (unretrievable)

   **Do (primary path — ~35–40 chunks expected):**
   - Emit **one chunk per `(scheme_id, field_type)`** from `facts.json`
   - Template short values into natural-language retrieval text (~40–120 tokens), e.g.  
     `HDFC Mid Cap Fund - Direct Growth (hdfc-mid-cap-fund-direct-growth): expense ratio (Direct plan TER) is 0.73%.`
   - Keep **one primary fact per chunk**; include `scheme_name` + `scheme_id` in `text` for retrieval robustness
   - `exit_load`: one chunk with the full official wording (already ≤ ~60 tokens; no split needed)
   - `statements_process`: 1–2 chunks from AMFI note (split only if > ~180 tokens: overview vs CAMS/KFin/MF Central portals)
   - Optional: one **factsheet pointer** chunk (`field_type=factsheet_link`) for PERFORMANCE routing — cite factsheets index URL, no return numbers
   - Metadata on every chunk: `doc_id`, `scheme_id`, `scheme_name`, `field_type`, `text`, `source_url`, `fetched_at`, `amc`
   - Target band remains ~50–200 tokens; most FAQ chunks will land ~40–80 after templating
   - Save to `data/processed/chunks.jsonl`

   **Secondary path (only if a core field is missing from facts):**
   - Targeted extract from official cleaned text around that field label — never from Groww cleaned text
   - Still attach official `source_url` + `fetched_at`

5. **Embed & index (`ingestion/embed_index.py`)**
   - Embed chunks with chosen embedding model
   - Upsert into Chroma/FAISS under `data/vector_store/`
   - Persist provenance metadata on every vector

6. **Ingest CLI**
   - Single command: e.g. `python -m ingestion.run` (fetch → extract → chunk → index)
   - Log counts: pages fetched, facts extracted, chunks indexed

7. **Smoke checks**
   - Manual query: retrieve “expense ratio” for one scheme → correct chunk + URL
   - Confirm all 5 schemes present in index

### Deliverables

- [x] `data/raw/` snapshots
- [x] `data/processed/facts.json` (+ chunks)
- [x] Populated vector store with provenance
- [x] Reproducible ingest command
- [x] Brief ingest log / notes on any missing fields

### Exit criteria

- All 5 schemes indexed with at least the core FAQ fields available (or explicitly marked missing)
- Every chunk has `source_url` and `fetched_at`
- Top-k retrieval smoke test returns scheme-relevant chunks for 3 sample queries

### Depends on

- Phase 0 complete; API keys available for embeddings (if cloud)

### Risks & mitigations

| Risk | Mitigation |
|------|------------|
| Page structure changes / blocked scrape | Prefer stable AMC factsheet fields; allow manual JSON override for facts |
| Groww ≠ official source | Cite mapped official URL; use Groww only as seed; do not index seed chunks |
| Missing ELSS lock-in on non-ELSS funds | Store explicit “not applicable” fact rather than hallucinating |
| Cleaned official HTML shows Regular TER | Chunk expense ratio only from structured Direct TER / `facts.json`, never from page text near “TER” |
| Tiny raw field values (e.g. `₹100`) | Template into scheme-labeled sentences before embed |

---

## Phase 2 — RAG Core

**Goal:** Working backend that classifies, retrieves, generates, and guards answers for a single thread.

### Corpus snapshot (drives retrieval strategy)

Current `data/processed/chunks.jsonl` (Phase 1 complete):

| Metric | Value |
|--------|------:|
| Chunks | **32** |
| Schemes × core FAQ fields | 5 × 6 = 30 |
| Process / performance pointers | `statements_process` (1) + `factsheet_link` (1) |
| Typical FAQ chunk length | ~18–40 words (templated scheme + field + value) |
| Longest chunks | `exit_load` (~50–80 words); `statements_process` (~170 words) |
| Metadata on every chunk | `scheme_id`, `field_type`, `source_url`, `fetched_at`, `amc` |

**Implication:** this is a tiny, highly structured FAQ index—not a long-document corpus. Cross-scheme chunks for the same `field_type` often share near-identical wording (e.g. all `min_sip` = ₹100, most `riskometer` = Very High). Dense retrieval alone can mis-attribute the right field to the wrong scheme unless `scheme_id` / `field_type` filters (or the structured-fact shortcut) run first.

### Embedding model decision

| Option | Use? | Why |
|--------|------|-----|
| **`BAAI/bge-small-en-v1.5`** (local) | **Yes — default local embedder** | 384-d, fast, matches Architecture §9; enough semantic signal for ~32 short labeled FAQ chunks; low RAM/CPU for demo |
| `BAAI/bge-large-en-v1.5` | **No** | Overkill: heavier (~1GB+), slower query embed, no meaningful gain on this corpus size/structure; scheme confusion is a metadata problem, not a capacity problem |
| `text-embedding-3-small` (OpenAI) | Optional cloud path | Already in `.env.example`; fine if API key is available—same quality tier as bge-small for this use case |
| `local-hash-384` | Dev/smoke only | Already used in Phase 1 ingest smoke; **not** for demo answers |

**Do not adopt bge-large** unless corpus later expands to noisy long pages or multi-AMC docs. The store has been re-indexed with `bge-small-en-v1.5` (see index snapshot below).

### Index snapshot (`data/vector_store/`) — what retrieval actually has to work with

| Property | Value |
|----------|-------|
| Embedder | `BAAI/bge-small-en-v1.5` via FastEmbed (ONNX), 384-d, L2-normalized |
| Index | Brute-force cosine (inner product) over `embeddings.npy` (`index_backend=numpy`; FAISS optional, not required for 32 vectors) |
| Files | `embeddings.npy` (32×384), `chunks_meta.jsonl` (row `i` ↔ `vector_id=i`), `manifest.json` |
| Embedded text | The templated `text` field only: `"<scheme_name> (<scheme_id>). FAQ field: <label>. The <label> is <value>."` — metadata (`source_url`, `fetched_at`, `value`) is **not** embedded, only stored alongside |
| Query embedding | Must use the BGE query instruction prefix (`is_query=True`); documents are embedded without it |
| Global rows | `statements_process` and `factsheet_link` have `scheme_id = null` (AMFI / HDFC factsheet index URLs) |

**Measured behavior (cosine, top hits on this index):**

| Query type | Example | Observed result | Takeaway |
|------------|---------|-----------------|----------|
| Scheme + field named | “HDFC small cap benchmark index” | Correct chunk at **0.87**; next-best wrong-scheme/wrong-field chunk ~0.81 | Works, but margin is small |
| Field only, no scheme | “What is the exit load?” | All 4 equity-scheme `exit_load` chunks at **0.71–0.72** (spread ≈ 0.01) | Dense search **cannot** pick a scheme; it only identifies the field |
| Scheme only, field named loosely | “lock-in for HDFC Mid Cap” | Right scheme 0.784 vs other schemes’ `lock_in` 0.746–0.752 | Scheme signal is weak (≈ 0.03–0.04 margin) |
| Unknown scheme | “HDFC Flexi Cap exit load” | Returns Large/Small/Multi/Mid `exit_load` at **0.78–0.79** | Confidently wrong — dense score does **not** signal “scheme not in corpus” |
| Process query | “How do I get my capital gains statement” | `statements_process` 0.735, next 0.60 | Clear gap; safe |
| Off-topic | “What is the weather today” | Best hit **0.47** | Low score is a usable out-of-scope signal |
| Comparative / ranking | “Which fund has lowest expense ratio” | Four `expense_ratio` chunks at 0.69–0.72 | Must be refused by the classifier before retrieval (no ranking) |

**Implication for strategy:** BGE reliably encodes the **field** (`field_type`) but only weakly encodes the **scheme** — and the 5 schemes’ chunks are near-duplicates apart from the name and value. Therefore **scheme identity must be resolved deterministically (alias/regex on the 5 allowlisted names), never by dense similarity.** Dense search is only a tiebreaker for *field* disambiguation *within an already-resolved scheme* (or within a field across schemes when the user clearly asks about all).

Known index caveats to track: `statements_process` chunk text is truncated mid-sentence at ~170 words (the CAS note is cut off after “transact across all t…”); its `amc` metadata says `HDFC` though the source is AMFI.

### Tasks

1. **PII scanner**
   - Implement validators from Phase 0 patterns
   - On hit: return hard reject; **do not** write raw message to store/logs

2. **Query classifier (`backend/classifier.py`)**
   - Intents: `FACTUAL` | `ADVISORY` | `PERFORMANCE` | `OUT_OF_SCOPE` | `PII`
   - Start with rules/keywords; optional light LLM classify later
   - Also extract soft entities when present: `scheme_id` (from the 5 allowlisted schemes) + `field_type` (expense_ratio, exit_load, min_sip, lock_in, riskometer, benchmark, statements_process)
   - Unit tests for advisory vs factual examples from Problem Statement

3. **Retriever (`backend/retrieve.py`) — deterministic scheme, structured-first, dense only for field**

   Design rule (from the index snapshot): **scheme is resolved by rules; dense search resolves the field at most.** Never let embedding similarity choose between schemes, and never treat a dense score as proof that the asked scheme exists.

   **Step 0 — Scheme resolution (before any path)**
   - Match the query against alias lists for the 5 allowlisted schemes (e.g. “mid cap”, “small cap”, “large cap”, “silver”, “multi cap”, plus full names / `scheme_id`)
   - If the query names an HDFC (or other) scheme **not** in the allowlist (e.g. “Flexi Cap”) → `OUT_OF_SCOPE` with the allowlist-based refusal; **do not** fall through to dense search (it returns a wrong scheme at ~0.79)
   - If a scheme is mentioned multiple times / multiple schemes named → treat as multi-scheme (see Path E), not a single-scheme answer

   **Path A — structured exact hit (preferred, no embedding call)**
   - `scheme_id` + `field_type` resolved → return that single `(scheme_id, field_type)` chunk and its `value`
   - Answer value is copied from the chunk `value`, not generated

   **Path B — process**
   - `field_type=statements_process` or process-like query (“download statement”, “capital gains report”, “CAS”) → return the global AMFI process chunk (`scheme_id=null`)
   - Dense gap is large here (0.735 vs ~0.60), so a dense confirm is safe but not required

   **Path C — PERFORMANCE intent**
   - Return the `factsheet_link` chunk / fixed factsheet URL; do not RAG over returns

   **Path D — filtered dense (scheme known, field unknown or fuzzy)**
   - Candidate set = all chunks with the resolved `scheme_id` (≤ 6 rows; exclude global rows unless intent is process/performance)
   - Embed the query with the **same model as the index** (`bge-small-en-v1.5`, `is_query=True` prefix) and rank **within the candidate set only**
   - top-k **3**; accept the top hit as the answer chunk only if score ≥ `RETRIEVAL_MIN_SCORE` **and** margin over 2nd ≥ `RETRIEVAL_MIN_MARGIN` (start with ~0.60 / ~0.05 — a bare “HDFC small cap” ranks `min_sip` first by only 0.035, which must not count as an answer — then tune against the Phase 4 golden set); otherwise ask a clarifying question listing the available fields
   - Example: “how much does the fund charge every year” + “Mid Cap” → candidates narrowed to Mid Cap rows, dense picks `expense_ratio`

   **Path E — field known, scheme missing or multiple schemes**
   - Single-fact answers must not guess a scheme. Dense scores here are near-ties (e.g. “What is the exit load?” → 0.710–0.724 across 4 schemes)
   - Return a **clarification response** (no answer, no citation required): ask which of the 5 schemes, listing them
   - Exception: if the field value is genuinely identical across all schemes **and** the answer is explicitly scheme-agnostic (e.g. min SIP ₹100), still prefer clarification — one citation per answer must point at a specific scheme page
   - Multiple named schemes (“Mid Cap vs Small Cap expense ratio”): either return one chunk per scheme (max 2–3 sentences, still one citation → cite the first scheme’s URL and note the second in text) or refuse as comparative if phrased as “which is better/lower”; pick one behavior and cover it in tests

   **Path F — no scheme, no field (generic or off-topic)**
   - Run unfiltered dense search over all 32 chunks; if top score < `RETRIEVAL_OUT_OF_SCOPE_SCORE` (~0.55; weather-style queries top out ≈ 0.47) → `OUT_OF_SCOPE`
   - Otherwise return clarification (same as Path E); never answer from an unfiltered top-1

   **Invariants (assert in code and tests)**
   - A factual answer’s chunk always has the resolved `scheme_id` (or is a global process/factsheet row for those intents)
   - Retriever output includes `path` (`structured | process | factsheet | vector | clarify | empty`), `score`, and `margin` for logging (no raw PII)
   - Comparative / ranking queries (“lowest expense ratio”, “which fund is better”) are stopped by the classifier before retrieval — retrieval never ranks schemes
   - Query embedding backend/model must match `manifest.json` (`embedding_model`); mismatch → health check fails
   - Brute-force search over `embeddings.npy` is fine at 32 vectors; no FAISS/Chroma dependency required for correctness

4. **Generator (`backend/generate.py`)**
   - Facts-only system prompt + retrieved context only
   - No free-form use of model world knowledge for numbers
   - Prefer copying the fact `value` into a ≤3-sentence template when Path A hits (minimize LLM drift on TER / SIP / load)
   - Templates for refusal and performance paths (skip LLM or use fixed copy)

5. **Response guard (`backend/guard.py`)**
   - Enforce ≤ 3 sentences
   - Enforce exactly one `http(s)` citation (inject top source if missing)
   - Append `Last updated from sources: <date>` from chunk `fetched_at`
   - Ban advisory language (buy/sell/better/recommend/should invest) → convert to refusal
   - One regenerate retry on format failure, then safe fallback

6. **Orchestrator + API (`backend/main.py`)**
   - Implement endpoints:
     - `POST /api/threads`
     - `GET /api/threads`
     - `GET /api/threads/{id}/messages`
     - `POST /api/threads/{id}/messages`
     - `GET /api/health`
   - Flow: PII → classify → route → (retrieve → generate → guard) → persist → respond
   - Match request/response JSON contracts (Architecture §11)
   - Health: report index ready + embedding model id (must match manifest)

7. **Thread store (single-thread first)**
   - SQLite tables `threads`, `messages`
   - Persist role, content, citation_url, source_date, intent

8. **Re-embed for demo quality (Phase 2 prerequisite)**
   - Rebuild `data/vector_store/` with `bge-small-en-v1.5` (or OpenAI small) — replace hash embedder before factual API tests
   - Keep backend/query embed path identical to ingest

9. **API tests**
   - Factual happy path (Path A: expense ratio for one named scheme)
   - Cross-scheme trap: same field asked for Mid Cap vs Small Cap → correct `source_url` / value each time
   - Retrieval strategy cases: field-only query (“What is the exit load?”) → clarification, not a guessed scheme; unlisted scheme (“HDFC Flexi Cap exit load”) → out-of-scope; fuzzy field + known scheme → Path D picks the right field within that scheme; weather-style query → out-of-scope
   - Advisory refusal includes educational link
   - Performance → factsheet-only
   - Guard rejects advice-like draft
   - Health returns index readiness

### Deliverables

- [x] FastAPI app with full orchestration path
- [x] Classifier, retrieve, generate, guard modules
- [x] SQLite thread persistence (usable for one or many threads at API level)
- [x] Vector store re-indexed with **bge-small-en** (or OpenAI small)—not hash, not bge-large
- [x] Pytest suite for classifier + guard + sample RAG calls

### Exit criteria

- [x] Curl/Postman can create a thread and get a compliant factual answer
- [x] Advisory query never returns a recommendation
- [x] Every success response has one citation + last-updated footer
- [x] PII sample is rejected and absent from DB
- [x] Named-scheme FAQ answers do not cite a different scheme’s URL

### Depends on

- Phase 1 chunks available locally (`data/processed/chunks.jsonl`, 32 rows)
- Semantic embedding model configured (bge-small local **or** OpenAI small)—hash embedder insufficient for demo

---

## Phase 3 — Product Surface

**Goal:** Minimal user-facing chatbot with multi-thread support and project README.

### Tasks

1. **Minimal UI**
   - Welcome message
   - Visible disclaimer: **"Facts-only. No investment advice."**
   - Three clickable example questions (Architecture §4.1)
   - Chat input + message list with clickable citation links
   - Show last-updated footer on assistant messages
   - Client-side PII warning (defense in depth)

2. **Multi-thread UX**
   - New thread / list threads / switch thread
   - Load only selected thread history
   - Verify no cross-thread context leakage (manual + test)

3. **Wire UI → API**
   - Use thread endpoints from Phase 2
   - Handle refusal / performance / error states clearly
   - Handle the **clarification** state from retrieval Paths E/F (field asked but scheme missing/ambiguous): render the clarifying question with the 5 scheme names as clickable quick-reply chips that resubmit the question with the chosen scheme; this response has no citation/footer and must not be styled as an answer
   - Loading and empty states

4. **README (deliverable)**
   - Setup instructions (env, ingest, run API, run UI)
   - Selected AMC and schemes table
   - Architecture overview (link to Architecture.md + short RAG summary)
   - Known limitations (from Architecture §16)
   - Disclaimer snippet

5. **Polish**
   - Health check gating (“index not ready” message if needed)
   - Basic responsive layout for desktop/mobile

### Deliverables

- [x] Working frontend (dependency-free HTML/CSS/JS in `frontend/`, served by FastAPI at `/`)
- [x] Multi-thread chat verified (`tests/test_phase3.py` + manual browser check)
- [x] Complete README.md
- [x] Demo script / sample questions list (README)

### Exit criteria

- [x] Fresh user can run README steps and ask an example question successfully
- [x] Disclaimer always visible
- [x] Two parallel threads keep separate histories
- [x] UI never encourages advice-seeking beyond stating facts-only scope

### Depends on

- Phase 2 API stable

---

## Phase 4 — Hardening

**Goal:** Measurable quality, refreshability, and production-demo readiness.

### Tasks

1. **Evaluation harness (`tests/` + scripts)**
   - **Golden FAQ set:** fact type × scheme (expense ratio, exit load, min SIP, lock-in, riskometer, benchmark, statements process)
   - **Refusal set:** “Should I invest…?”, “Which fund is better?”
   - **Format set:** sentence count, one URL, footer date
   - **PII set:** rejection + non-persistence
   - **Thread isolation set:** no cross-talk
   - Report pass rate; fail CI/local script under threshold

2. **Re-ingest / refresh job**
   - Documented command to re-fetch and rebuild index
   - Upsert by `doc_id` / content hash to avoid stale duplicates
   - Footer dates update after refresh
   - Optional simple schedule notes (cron / Task Scheduler)

3. **Guardrail & citation tuning**
   - Fix false refusals / false allows from eval failures
   - Prefer structured-fact answers for core FAQ fields
   - Ensure citations resolve to allowlisted official URLs
   - Log intent, retrieval hit rate, guard failures (no PII)

4. **Latency & reliability pass**
   - Aim for &lt; 5s warm factual answers
   - Timeout/error handling on LLM and vector store
   - Idempotent thread message handling where practical

5. **Final documentation pass**
   - Update README with refresh steps and eval how-to
   - Record known gaps (missing fields, source caveats)

### Deliverables

- [x] Eval scripts + checked-in golden/refusal fixtures (`tests/fixtures/eval/`, `scripts/run_eval.py`, `backend/eval_runner.py`)
- [x] Refresh/re-ingest command documented and working (`scripts/refresh_corpus.py`, `python -m ingestion.run --refresh`; content-hash upsert)
- [x] Tuned classifier/guard based on eval results (ranking refusals; allowlisted citations; structured ops logs)
- [x] Final README + limitations accurate

### Exit criteria

- [x] Golden FAQ and refusal suites meet agreed pass bar (≥90% golden, 100% refusal)
- [x] Format/PII/thread tests pass
- [x] Re-ingest updates `fetched_at` and remains queryable (unchanged bodies reuse raw files; footers refresh)
- [x] Demo-ready: UI + API + fresh index

### Depends on

- Phase 3 complete

---

## Cross-Phase Checklist (Always On)

Apply in every phase:

- [ ] No investment advice in prompts, UI copy, or sample answers
- [ ] No PAN/Aadhaar/account/OTP/email/phone stored
- [ ] Secrets only in `.env` (never committed)
- [ ] Citations from allowlisted / official sources only
- [ ] Keep the system lightweight—avoid multi-agent complexity

---

## Suggested Milestones & Ordering of Work

| Milestone | Phases | Demoable result |
|-----------|--------|-----------------|
| M1 | 0–1 | “We can retrieve expense ratio chunks with source URLs” |
| M2 | 2 | “API answers facts and refuses advice with citation footer” |
| M3 | 3 | “Browser chat with threads + disclaimer + README” |
| M4 | 4 | “Eval report + refreshable corpus + demo-ready” |

Recommended build order inside Phase 2 (critical path):

```text
Re-embed (bge-small) → PII scan → Classifier (+ scheme/field extract)
  → Structured-fact lookup → Filtered vector fallback → Generate → Guard → API → Tests
```

Recommended build order inside Phase 3:

```text
Single-thread UI → Wire API → Disclaimer/examples → Multi-thread switcher → README
```

---

## Acceptance Mapping to Problem Statement

| Requirement | Phase that locks it in |
|-------------|------------------------|
| Facts-only FAQ for HDFC schemes | 1–2 |
| Max 3 sentences + one citation + last-updated footer | 2 (guard), 4 (eval) |
| Refuse advisory queries + educational link | 2, 4 |
| Performance → factsheet link only | 2, 4 |
| Minimal UI: welcome, 3 examples, disclaimer | 3 |
| Multi-thread support | 2 (API), 3 (UX) |
| README with setup, AMC, architecture, limitations | 3–4 |
| Privacy constraints | 0 (patterns), 2 (enforce), 4 (tests) |

---

## Out of Scope (Do Not Build)

- Personalized portfolio advice or KYC flows
- Return calculation / fund ranking features
- Broad multi-AMC corpus beyond the 5 schemes (unless explicitly expanded later)
- User accounts, payments, or production multi-tenant SaaS hardening beyond demo needs

---

## Definition of Done (Project)

The project is done when:

1. Ingest + index for all 5 HDFC schemes works via one command  
2. Chat UI supports multiple threads with visible facts-only disclaimer  
3. Factual answers are short, source-backed, and dated  
4. Advisory and PII inputs are refused correctly  
5. README enables a clean local setup  
6. Eval harness documents quality against golden/refusal sets  

Reference docs: [ProblemStatement.md](./ProblemStatement.md) · [Architecture.md](./Architecture.md)

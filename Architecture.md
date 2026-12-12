# Architecture: Mutual Fund FAQ Assistant (Facts-Only RAG)

## 1. Purpose

This document defines the system architecture for a **lightweight, facts-only Retrieval-Augmented Generation (RAG)** assistant that answers verifiable mutual fund FAQ queries for selected HDFC schemes.

Design priorities:

1. **Accuracy over intelligence** — retrieve and restate facts; never invent or advise
2. **Compliance** — refuse advisory/opinion queries; cite one official source per answer
3. **Transparency** — short answers, single citation, last-updated footer
4. **Privacy** — no PII collection (PAN, Aadhaar, account numbers, OTP, email, phone)
5. **Simplicity** — minimal UI, clear pipeline, easy to run locally

---

## 2. System Overview

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                         Client (Minimal Chat UI)                         │
│  Welcome · 3 example questions · Disclaimer · Multi-thread chat panel   │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │ HTTP / WebSocket
┌───────────────────────────────▼─────────────────────────────────────────┐
│                         API Gateway / Backend                            │
│  Thread Manager · Query Classifier · RAG Orchestrator · Response Guard │
└───────┬─────────────────┬─────────────────┬─────────────────────────────┘
        │                 │                 │
        ▼                 ▼                 ▼
┌───────────────┐ ┌───────────────┐ ┌──────────────────┐
│ Thread Store  │ │ Vector Store  │ │ LLM (generation) │
│ (sessions)    │ │ (embeddings)  │ │ facts-only prompt│
└───────────────┘ └───────▲───────┘ └──────────────────┘
                          │
                  ┌───────┴────────┐
                  │ Ingestion Job  │
                  │ scrape→chunk→  │
                  │ embed→index    │
                  └───────▲────────┘
                          │
                  ┌───────┴────────────────────────────┐
                  │ Curated Corpus (official sources)  │
                  │ AMC / scheme pages · factsheets    │
                  │ AMFI / SEBI educational links      │
                  └────────────────────────────────────┘
```

**Selected AMC:** HDFC Mutual Fund  
**Seed scheme pages (corpus entry points):**

| Scheme | URL |
|--------|-----|
| HDFC Mid Cap Fund – Direct Growth | https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth |
| HDFC Small Cap Fund – Direct Growth | https://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth |
| HDFC Large Cap Fund – Direct Growth | https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth |
| HDFC Silver ETF FoF – Direct Growth | https://groww.in/mutual-funds/hdfc-silver-etf-fof-direct-growth |
| HDFC Multi Cap Fund – Direct Growth | https://groww.in/mutual-funds/hdfc-multi-cap-fund-direct-growth |

> **Source policy:** Prefer AMC/AMFI/SEBI primary documents. Groww scheme URLs are **seed entry points** for discovering scheme identifiers and linking to official factsheets / AMC pages. Third-party blogs and aggregator editorial content are out of scope for grounding answers.

---

## 3. Design Principles

| Principle | Implication |
|-----------|-------------|
| Facts-only | Generation may only use retrieved chunks; no model “knowledge” for financial claims |
| Single citation | Exactly one source URL per successful answer |
| Bounded output | Max **3 sentences** + citation + `Last updated from sources: <date>` |
| Hard refusal | Advisory / comparison / recommendation queries never reach free-form generation |
| No PII | Inputs are scanned and rejected if sensitive identifiers appear |
| Thread isolation | Each chat thread has independent history and context |
| Lightweight | Local-friendly stack; small corpus; no heavy multi-agent setup |

---

## 4. High-Level Components

### 4.1 Frontend (Minimal Chat UI)

Responsibilities:

- Show welcome message and visible disclaimer: **"Facts-only. No investment advice."**
- Show **three example questions** (click-to-ask)
- Create / switch / list chat threads
- Render assistant messages with citation link and last-updated footer
- Block client-side submission of obvious PII patterns (defense in depth)

Example questions (suggested):

1. What is the expense ratio of HDFC Large Cap Fund – Direct Growth?
2. What is the minimum SIP amount for HDFC Mid Cap Fund – Direct Growth?
3. What is the exit load for HDFC Small Cap Fund – Direct Growth?

### 4.2 API / Orchestration Layer

Endpoints (suggested):

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/api/threads` | Create a new chat thread |
| `GET` | `/api/threads` | List threads |
| `GET` | `/api/threads/{id}/messages` | Fetch thread history |
| `POST` | `/api/threads/{id}/messages` | Send user query; return assistant reply |
| `GET` | `/api/health` | Liveness / index readiness |

Orchestration steps per message:

1. PII scan → reject if sensitive data present  
2. Intent classification → `FACTUAL` \| `ADVISORY` \| `PERFORMANCE` \| `OUT_OF_SCOPE` \| `PII`  
3. Route:
   - `ADVISORY` / `OUT_OF_SCOPE` → refusal template + AMFI/SEBI educational link  
   - `PERFORMANCE` → factsheet-link-only response (no return calculations)  
   - `FACTUAL` → RAG retrieve → generate → response guard  
4. Persist messages to the thread store  
5. Return structured response payload

### 4.3 Query Classifier

Lightweight classifier before retrieval (rules + optional small LLM call):

| Intent | Examples | Action |
|--------|----------|--------|
| `FACTUAL` | expense ratio, exit load, SIP min, lock-in, riskometer, benchmark, statement download process | RAG pipeline |
| `ADVISORY` | “Should I invest?”, “Which fund is better?” | Refuse + educational link |
| `PERFORMANCE` | “What are the 5-year returns?” | Link to official factsheet only |
| `OUT_OF_SCOPE` | unrelated topics, other AMCs not in corpus | Polite scope refusal |
| `PII` | PAN / Aadhaar / account / OTP / phone / email | Hard reject; do not store content |

### 4.4 Ingestion Pipeline (Offline / Batch)

```text
Seed URLs → Fetch pages → Extract text + metadata
        → Normalize / clean → Chunk → Embed → Upsert vector store
        → Record source_url + fetched_at (+ optional content_hash)
```

Pipeline modules:

1. **Fetcher** — HTTP fetch with respectful rate limits and user-agent  
2. **Extractor** — HTML → clean text; capture title, scheme name, canonical URL  
3. **Normalizer** — strip nav/boilerplate; keep factual fields (ratios, loads, SIP, risk, benchmark)  
4. **Chunker** — small, field-aware chunks (see §6)  
5. **Embedder** — embedding model → dense vectors  
6. **Indexer** — upsert into vector DB with metadata  
7. **Provenance store** — map `doc_id` → `source_url`, `fetched_at`, `scheme_id`

Re-ingestion strategy:

- Manual or scheduled refresh (e.g., daily/weekly)
- On refresh, update `fetched_at` used in response footers
- Prefer overwrite by `doc_id` / content hash to avoid stale duplicates

### 4.5 Retrieval Layer

- Embed user query with the same embedding model used at index time
- Similarity search (top-k, typically **k = 3–5**)
- Optional metadata filters: `scheme_id`, `field_type` (expense_ratio, exit_load, …)
- Optional hybrid retrieval later (BM25 + dense) if keyword precision is weak
- Return ranked chunks with `source_url` and `fetched_at`

### 4.6 Generation Layer

LLM generates answers **only** from retrieved context under a strict system prompt:

- Max 3 sentences
- No advice, opinions, comparisons, or return calculations
- If context insufficient → say so and point to official source
- Emit exactly one citation URL from retrieved metadata
- Append footer: `Last updated from sources: <YYYY-MM-DD>`

### 4.7 Response Guard (Post-Processor)

Deterministic checks before returning to the user:

| Check | Failure behavior |
|-------|------------------|
| Sentence count ≤ 3 | Truncate / regenerate once |
| Exactly one `http(s)` citation | Inject top retrieved `source_url` or refuse |
| Footer present with date | Append max `fetched_at` from used chunks |
| Banned phrases (buy/sell/better/recommend/should invest) | Convert to refusal |
| No fabricated numbers not present in context | Prefer template answer from structured fields when available |

### 4.8 Thread Manager

- UUID thread IDs
- Isolated message lists per thread
- Optional short conversational context (last N turns) **only for disambiguation** (e.g., “that fund” → last mentioned scheme)
- Never use other threads’ history
- Store only chat text needed for UX; never store PII payloads

---

## 5. End-to-End Request Flow

```mermaid
sequenceDiagram
    participant U as User
    participant UI as Chat UI
    participant API as Orchestrator
    participant C as Classifier
    participant V as Vector Store
    participant LLM as LLM
    participant G as Response Guard
    participant T as Thread Store

    U->>UI: Ask question (thread)
    UI->>API: POST /threads/{id}/messages
    API->>API: PII scan
    alt PII detected
        API-->>UI: Hard reject (do not store raw PII)
    else Clean
        API->>C: Classify intent
        alt Advisory / OOS
            C-->>API: REFUSE
            API->>T: Save refusal turn
            API-->>UI: Refusal + educational link
        else Performance
            C-->>API: FACTSHEET_ONLY
            API-->>UI: Official factsheet link
        else Factual
            API->>V: Embed + top-k retrieve
            V-->>API: Chunks + source metadata
            API->>LLM: Prompt(context, query)
            LLM-->>API: Draft answer
            API->>G: Validate format/compliance
            G-->>API: Final answer
            API->>T: Persist messages
            API-->>UI: Answer + citation + last updated
        end
    end
```

---

## 6. Corpus & Chunking Strategy

### 6.1 Document Types

| Type | Content | Citation target |
|------|---------|-----------------|
| Scheme fact fields | Expense ratio, exit load, min SIP, riskometer, benchmark, lock-in | Official scheme / factsheet URL |
| Process docs | How to download statements / capital gains reports | Official AMC help / AMFI–SEBI page |
| Educational links | Investor education for refusals | AMFI / SEBI resource |

### 6.2 Chunk Design

Prefer **field-aware chunks** over large narrative blobs:

```json
{
  "doc_id": "hdfc-large-cap-direct-growth::expense_ratio",
  "scheme_id": "hdfc-large-cap-fund-direct-growth",
  "scheme_name": "HDFC Large Cap Fund - Direct Growth",
  "field_type": "expense_ratio",
  "text": "Expense ratio (Direct Growth): 0.XX% as stated on the source page.",
  "source_url": "https://...",
  "fetched_at": "2026-11-28",
  "amc": "HDFC"
}
```

Guidelines:

- One primary fact per chunk when possible (improves citation precision)
- Keep chunk text short (roughly 50–200 tokens)
- Always attach `source_url` + `fetched_at`
- Include scheme identifiers in text for retrieval robustness

### 6.3 Structured Fact Store (Optional but Recommended)

Alongside vectors, maintain a small structured table/JSON for high-precision FAQ fields:

| scheme_id | expense_ratio | exit_load | min_sip | riskometer | benchmark | lock_in | source_url | fetched_at |
|-----------|---------------|-----------|---------|------------|-----------|---------|------------|------------|

Routing rule:

- If classifier detects a known field + scheme → answer from structured store (still cite source)
- Else → dense retrieval RAG fallback

This hybrid approach improves accuracy for the core FAQ set listed in the problem statement.

---

## 7. Prompting Contracts

### 7.1 System Prompt (Factual Path)

Conceptual contract (implementation-specific wording may vary):

- You are a facts-only mutual fund FAQ assistant.
- Use **only** the provided context. If missing, say you don’t have that fact.
- Do **not** give investment advice, opinions, comparisons, or return calculations.
- Answer in **at most 3 sentences**.
- Include **exactly one** source URL from context.
- End with: `Last updated from sources: YYYY-MM-DD`

### 7.2 Refusal Template

```text
I can only answer facts about mutual fund schemes from official sources, and I can’t provide investment advice or fund recommendations.
For guidance on how to evaluate funds yourself, see: <AMFI_or_SEBI_educational_URL>
Last updated from sources: <date>
```

### 7.3 Performance Template

```text
I don’t calculate or compare returns. Please refer to the official factsheet for performance data: <official_factsheet_URL>
Last updated from sources: <date>
```

---

## 8. Multi-Thread Chat Architecture

```text
Thread A ── messages[] ── independent retrieval context
Thread B ── messages[] ── independent retrieval context
Thread C ── messages[] ── independent retrieval context
```

Requirements:

- Creating a thread never shares memory with others
- Switching threads loads only that thread’s messages
- Retrieval is **query-centric** (plus light co-reference from the same thread)
- Concurrent requests across threads are isolated at the API layer (no global chat state)

Storage options:

- **Dev / lightweight:** SQLite or JSON files per thread
- **Production-ready:** Postgres (`threads`, `messages` tables)

Suggested schema:

```text
threads(id, title, created_at, updated_at)
messages(id, thread_id, role, content, citation_url, source_date, created_at)
```

---

## 9. Suggested Tech Stack (Lightweight)

| Layer | Recommendation | Rationale |
|-------|----------------|-----------|
| Frontend | Next.js or Streamlit / Gradio | Minimal chat UI quickly |
| Backend API | FastAPI (Python) or Next.js route handlers | Simple RAG orchestration |
| Embeddings | `text-embedding-3-small` or local `bge-small-en-v1.5` (**not** bge-large) | 32 short FAQ chunks; small model is enough; large adds cost with no retrieval gain |
| Vector store | Chroma / FAISS / Qdrant (local) | Lightweight local indexing |
| LLM | GPT-4.1-mini / Claude Haiku / local Llama | Short factual answers; keep cost low |
| Thread store | SQLite → Postgres | Start simple |
| Ingestion | Python scripts + BeautifulSoup / Playwright if needed | Controlled corpus build |
| Config | `.env` for API keys only | No secrets in repo |

> Stack may be adjusted; architecture contracts (classifier → retrieve → generate → guard) should remain stable.

---

## 10. Repository Layout (Suggested)

```text
Project-M2/
├── Architecture.md
├── ProblemStatement.md
├── README.md
├── .env.example
├── data/
│   ├── raw/                  # fetched HTML / PDFs
│   ├── processed/            # cleaned text + structured facts JSON
│   └── vector_store/         # persisted embeddings index
├── ingestion/
│   ├── fetch.py
│   ├── extract.py
│   ├── chunk.py
│   ├── embed_index.py
│   └── sources.yaml          # seed URLs + official source map
├── backend/
│   ├── main.py               # API entry
│   ├── classifier.py
│   ├── retrieve.py
│   ├── generate.py
│   ├── guard.py
│   ├── threads.py
│   └── prompts/
├── frontend/                 # minimal chat UI
└── tests/
    ├── test_classifier.py
    ├── test_guard.py
    └── test_rag_facts.py
```

---

## 11. Data Contracts

### 11.1 Chat Request

```json
{
  "message": "What is the exit load for HDFC Mid Cap Fund Direct Growth?"
}
```

### 11.2 Chat Response (Success)

```json
{
  "thread_id": "8f2c...",
  "role": "assistant",
  "content": "The exit load for HDFC Mid Cap Fund - Direct Growth is X% if redeemed within Y period, as per the scheme details. Source: https://example-official-url\nLast updated from sources: 2026-11-28",
  "citation_url": "https://example-official-url",
  "source_date": "2026-11-28",
  "intent": "FACTUAL"
}
```

### 11.3 Chat Response (Refusal)

```json
{
  "thread_id": "8f2c...",
  "role": "assistant",
  "content": "I can only answer facts... See: https://www.amfiindia.com/...\nLast updated from sources: 2026-11-28",
  "citation_url": "https://www.amfiindia.com/...",
  "source_date": "2026-11-28",
  "intent": "ADVISORY"
}
```

---

## 12. Security, Privacy & Compliance

### 12.1 Privacy Controls

- Regex / validator rejects PAN, Aadhaar, account numbers, OTP-like codes, emails, phone numbers
- Rejected inputs are **not written** to thread storage or logs in raw form
- No user account system required for MVP (anonymous threads)

### 12.2 Content Compliance

| Rule | Enforcement point |
|------|-------------------|
| No investment advice | Classifier + prompt + guard |
| No performance comparisons / return math | Classifier (`PERFORMANCE`) + guard |
| Official sources only | Ingestion allowlist + citation from metadata |
| Max 3 sentences | Guard |
| Exactly one citation | Guard |
| Disclaimer always visible | UI |

### 12.3 Secrets

- API keys via environment variables
- Never commit `.env`
- No secrets in client bundles

---

## 13. Non-Functional Requirements

| Area | Target |
|------|--------|
| Latency | Prefer < 5s per factual answer on warm index |
| Corpus size | Small (5 schemes + process/education pages) |
| Availability | Single-node local/demo deployment sufficient for MVP |
| Observability | Log intent, retrieval hit rate, guard failures (no PII) |
| Refresh | Documented re-ingest command; footer date reflects last fetch |

---

## 14. Evaluation & Success Mapping

| Success criterion | How architecture supports it |
|-------------------|------------------------------|
| Accurate factual retrieval | Field-aware chunks + optional structured fact store + top-k grounding |
| Facts-only responses | Classifier + constrained prompt + response guard |
| Valid source citations | Mandatory `source_url` metadata; guard enforces one link |
| Proper advisory refusal | Dedicated refusal path with AMFI/SEBI educational link |
| Clean minimal UI | Welcome, 3 examples, persistent disclaimer, thread switcher |
| Multi-thread support | Thread manager with isolated message stores |

Suggested test packs:

1. **Golden FAQ set** — one question per required fact type × each scheme  
2. **Refusal set** — advisory / comparison prompts must never answer with recommendations  
3. **Format set** — assert ≤3 sentences, one URL, footer date  
4. **PII set** — ensure rejection and non-persistence  
5. **Thread isolation** — context from thread A must not leak into thread B  

---

## 15. Implementation Phases

### Phase 0 — Foundations

- Finalize source allowlist (Groww seeds → official AMC/AMFI/SEBI targets)
- Create `sources.yaml` and project skeleton
- Define response/refusal templates

### Phase 1 — Corpus & Index

- Ingest 5 HDFC scheme pages + fact fields
- Build structured facts JSON
- Create vector index with provenance metadata

### Phase 2 — RAG Core

- Classifier
- Retrieve + generate
- Response guard
- Single-thread API chat

### Phase 3 — Product Surface

- Minimal UI (welcome, examples, disclaimer)
- Multi-thread support
- README (setup, AMC/schemes, architecture summary, limitations)

### Phase 4 — Hardening

- Evaluation harness
- Re-ingest/refresh job
- Guardrail tuning and citation quality pass

---

## 16. Known Architectural Limitations

- Corpus is intentionally narrow (one AMC, five schemes); questions outside it must refuse or declare missing context
- Web page structure changes can break extraction; prefer stable official factsheet fields where possible
- LLM generation can still drift; the **response guard** and structured-fact shortcut are mandatory mitigations
- “Last updated” reflects **last successful fetch**, not necessarily AMC’s internal amendment timestamp
- Groww pages are seeds/reference UX context; grounding citations should resolve to official sources whenever available
- No personalized portfolio analysis by design

---

## 17. Architecture Decision Records (ADR Summary)

| Decision | Choice | Why |
|----------|--------|-----|
| RAG over pure LLM | Retrieval-grounded answers | Prevent hallucinations on scheme facts |
| Pre-RAG classifier | Rules (+ light LLM) | Reliable refusal / performance handling |
| Field-aware chunks + structured facts | Hybrid | Higher precision for FAQ fields |
| Post-generation guard | Deterministic validation | Enforce 3-sentence / 1-citation / no-advice contract |
| Thread-scoped memory only | Isolated stores | Multi-conversation support without cross-talk |
| Minimal UI | Welcome + 3 examples + disclaimer | Meet UX scope without product bloat |

---

## 18. Summary

The system is a **compliance-first, lightweight RAG pipeline**: classify → (refuse | factsheet-link | retrieve-generate-guard) → persist per thread. A curated HDFC corpus, provenance-rich chunks, and strict output contracts ensure users receive short, source-backed mutual fund facts—never advice.

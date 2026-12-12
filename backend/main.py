"""FastAPI entrypoint for the facts-only Mutual Fund FAQ assistant."""

from __future__ import annotations

from typing import Any

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.config import get_settings
from backend.orchestrator import handle_user_message
from backend.retrieve import index_ready
from backend.threads import get_thread_store, message_to_dict, thread_to_dict

app = FastAPI(
    title="Mutual Fund FAQ Assistant",
    description="Facts-only RAG API for selected HDFC Mutual Fund schemes.",
    version="0.4.0",
)

# Same-origin by default (UI is served from this app); allow local dev origins too.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"


class CreateThreadRequest(BaseModel):
    title: str | None = None


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1)
    client_message_id: str | None = Field(
        default=None,
        description="Optional idempotency key; retries with the same id reuse the prior reply.",
    )


class ChatResponseModel(BaseModel):
    thread_id: str
    role: str
    content: str
    citation_url: str | None = None
    source_date: str | None = None
    intent: str
    rejected: bool | None = None
    pii_categories: list[str] | None = None
    clarify_kind: str | None = None
    clarify_options: list[dict[str, str]] | None = None
    latency_ms: float | None = None
    client_message_id: str | None = None


@app.get("/api/health")
def health() -> dict[str, Any]:
    settings = get_settings()
    ready, info = index_ready(settings)
    return {
        "status": "ok" if ready else "degraded",
        "index_ready": ready,
        "embedding_backend": info.get("embedding_backend"),
        "embedding_model": info.get("embedding_model"),
        "chunk_count": info.get("chunk_count"),
        "vector_dir": info.get("vector_dir"),
    }


@app.post("/api/threads")
def create_thread(body: CreateThreadRequest | None = None) -> dict[str, Any]:
    store = get_thread_store()
    title = body.title if body else None
    thread = store.create_thread(title=title)
    return thread_to_dict(thread)


@app.get("/api/threads")
def list_threads() -> dict[str, Any]:
    store = get_thread_store()
    threads = [thread_to_dict(t) for t in store.list_threads()]
    return {"threads": threads}


@app.get("/api/threads/{thread_id}/messages")
def get_messages(thread_id: str) -> dict[str, Any]:
    store = get_thread_store()
    if store.get_thread(thread_id) is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    messages = [message_to_dict(m) for m in store.list_messages(thread_id)]
    return {"thread_id": thread_id, "messages": messages}


@app.post("/api/threads/{thread_id}/messages", response_model=ChatResponseModel)
def post_message(thread_id: str, body: ChatRequest) -> dict[str, Any]:
    store = get_thread_store()
    if store.get_thread(thread_id) is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    try:
        result = handle_user_message(
            thread_id,
            body.message,
            store=store,
            client_message_id=body.client_message_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        # Vector/LLM failures should not crash the API; return a safe refusal-shaped error.
        raise HTTPException(
            status_code=503,
            detail=f"Temporary failure answering message ({type(exc).__name__})",
        ) from exc
    return result.to_dict()


# --- Phase 3: serve the minimal chat UI (registered last so /api/* wins) ---
if (FRONTEND_DIR / "index.html").is_file():
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "index.html")


def run() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "backend.main:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=False,
    )


if __name__ == "__main__":
    run()

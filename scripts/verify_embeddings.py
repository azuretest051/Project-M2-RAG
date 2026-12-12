"""Show stored embeddings and check that sample questions retrieve the right chunks.

Usage (from repo root):

    python scripts/verify_embeddings.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np

from ingestion.embed_index import embed_texts, load_vector_store, search

# Questions asked the same way the vector fallback embeds them.
# expect_scheme / expect_field must be the top-1 hit.
QUESTIONS: list[dict[str, str | None]] = [
    {
        "question": "What is the expense ratio of HDFC Mid Cap Fund Direct Growth?",
        "expect_scheme": "hdfc-mid-cap-fund-direct-growth",
        "expect_field": "expense_ratio",
    },
    {
        "question": "What is the exit load for HDFC Small Cap Fund?",
        "expect_scheme": "hdfc-small-cap-fund-direct-growth",
        "expect_field": "exit_load",
    },
    {
        "question": "Minimum SIP amount for HDFC Large Cap Fund Direct Growth",
        "expect_scheme": "hdfc-large-cap-fund-direct-growth",
        "expect_field": "min_sip",
    },
    {
        "question": "What benchmark does HDFC Multi Cap Fund use?",
        "expect_scheme": "hdfc-multi-cap-fund-direct-growth",
        "expect_field": "benchmark",
    },
    {
        "question": "Riskometer of HDFC Silver ETF FoF",
        "expect_scheme": "hdfc-silver-etf-fof-direct-growth",
        "expect_field": "riskometer",
    },
    {
        "question": "How do I download a consolidated account statement or capital gains report?",
        "expect_scheme": None,
        "expect_field": "statements_process",
    },
]


def _preview(vector: np.ndarray, n: int = 8) -> str:
    vals = ", ".join(f"{v:+.4f}" for v in vector[:n])
    return f"[{vals}, ...]"


def _show_stored(matrix: np.ndarray, meta: list[dict], manifest: dict) -> None:
    print("=" * 72)
    print("STORED EMBEDDINGS")
    print("=" * 72)
    print(
        f"backend={manifest.get('embedding_backend')}  "
        f"model={manifest.get('embedding_model')}  "
        f"shape={tuple(matrix.shape)}  "
        f"index={manifest.get('index_backend')}"
    )
    print()
    # One short FAQ chunk, one longer exit-load chunk, and the process note.
    wanted = {"expense_ratio", "exit_load", "statements_process"}
    shown = 0
    for i, chunk in enumerate(meta):
        if chunk.get("field_type") not in wanted:
            continue
        if chunk.get("field_type") == "expense_ratio" and "mid-cap" not in str(chunk.get("scheme_id")):
            continue
        if chunk.get("field_type") == "exit_load" and "small-cap" not in str(chunk.get("scheme_id")):
            continue
        vec = matrix[i]
        norm = float(np.linalg.norm(vec))
        print(f"[{i}] {chunk.get('doc_id')}")
        print(f"    scheme={chunk.get('scheme_id')}  field={chunk.get('field_type')}")
        print(f"    text={str(chunk.get('text') or '')[:140]}")
        print(f"    dim={vec.shape[0]}  l2_norm={norm:.4f}  preview={_preview(vec)}")
        print()
        shown += 1
        if shown >= 3:
            break

    norms = np.linalg.norm(matrix, axis=1)
    print(
        f"All {len(norms)} vectors: l2 min={norms.min():.4f}  "
        f"mean={norms.mean():.4f}  max={norms.max():.4f}"
    )
    print("(BGE vectors are L2-normalized, so norms should sit near 1.0.)")
    print()


def _self_check(matrix: np.ndarray, meta: list[dict], manifest: dict) -> bool:
    """Re-embed a few stored texts and confirm they match the saved vectors."""
    print("=" * 72)
    print("SELF-CHECK  (re-embed chunk text, compare to stored vector)")
    print("=" * 72)
    picks = [0, 1, len(meta) - 1]
    texts = [str(meta[i].get("text") or "") for i in picks]
    fresh, backend, model = embed_texts(
        texts,
        backend=str(manifest.get("embedding_backend") or "bge"),
        model=manifest.get("embedding_model"),
        is_query=False,
    )
    print(f"re-embedded with {backend}/{model}")
    ok = True
    for row, idx in enumerate(picks):
        score = float(np.dot(fresh[row], matrix[idx]))
        passed = score > 0.99
        ok = ok and passed
        mark = "PASS" if passed else "FAIL"
        print(f"  {mark}  cosine={score:.4f}  {meta[idx].get('doc_id')}")
    print()
    return ok


def _ask(matrix: np.ndarray, meta: list[dict], manifest: dict) -> bool:
    print("=" * 72)
    print("QUESTIONS  (embed the question, cosine-search the index)")
    print("=" * 72)
    backend = str(manifest.get("embedding_backend") or "bge")
    model = manifest.get("embedding_model")
    all_ok = True

    for item in QUESTIONS:
        question = str(item["question"])
        expect_scheme = item["expect_scheme"]
        expect_field = str(item["expect_field"])

        q_vec, _, _ = embed_texts(
            [question],
            backend=backend,
            model=model,
            is_query=True,
        )
        hits = search(question, top_k=3, backend=backend, model=model)
        top = hits[0] if hits else {}
        scheme_ok = expect_scheme is None or top.get("scheme_id") == expect_scheme
        field_ok = top.get("field_type") == expect_field
        passed = bool(hits) and scheme_ok and field_ok
        all_ok = all_ok and passed

        print(f"Q: {question}")
        print(f"   query embedding preview={_preview(q_vec[0])}  l2={float(np.linalg.norm(q_vec[0])):.4f}")
        print(
            f"   expect scheme={expect_scheme or '(any)'}  field={expect_field}  "
            f"-> {'PASS' if passed else 'FAIL'}"
        )
        for rank, hit in enumerate(hits, start=1):
            marker = "*" if rank == 1 else " "
            print(
                f"   {marker}{rank}. score={hit.get('score'):.4f}  "
                f"field={hit.get('field_type')}  scheme={hit.get('scheme_id')}"
            )
            value = str(hit.get("value") or "")[:110].replace("\n", " ")
            print(f"      value={value}")
        print()

    return all_ok


def main() -> int:
    index, meta, manifest = load_vector_store()
    matrix = np.asarray(index.matrix, dtype=np.float32)
    if matrix.shape[0] != len(meta):
        print(f"FAIL  embeddings rows ({matrix.shape[0]}) != chunks ({len(meta)})")
        return 1

    _show_stored(matrix, meta, manifest)
    self_ok = _self_check(matrix, meta, manifest)
    ask_ok = _ask(matrix, meta, manifest)

    print("=" * 72)
    if self_ok and ask_ok:
        print("RESULT  PASS  stored embeddings match the model, and questions hit the right facts")
        return 0
    print("RESULT  FAIL  see PASS/FAIL lines above")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

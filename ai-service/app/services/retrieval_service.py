import re
from typing import Any
from app.database import get_connection, normalize_workspace_id

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "what", "how", "are", "was",
    "were", "have", "has", "about", "into", "over", "show", "give", "tell", "last",
    "از", "به", "در", "با", "برای", "که", "این", "آن", "است", "را", "های", "می", "شود",
}


def _tokenize(query: str) -> list[str]:
    tokens = re.findall(r"[A-Za-z0-9_\u0600-\u06FF]+", query.lower())
    filtered = [t for t in tokens if len(t) >= 2 and t not in STOPWORDS]
    return filtered or [t for t in tokens if len(t) >= 1]


def search_knowledge_chunks(
    query: str,
    workspace_id: str | None = None,
    top_k: int = 4,
) -> list[dict[str, Any]]:
    ws = normalize_workspace_id(workspace_id)
    tokens = _tokenize(query)
    if not tokens:
        return []

    # Build a safe FTS5 OR query so multi-word natural language questions rank by BM25
    fts_query = " OR ".join(f'"{t}"' for t in tokens[:12])

    conn = get_connection(read_only=False)
    try:
        rows = conn.execute(
            """
            SELECT
                c.id AS chunk_id,
                c.filename,
                c.chunk_index,
                c.content,
                bm25(_meta_kb_chunks_fts) AS bm25_score
            FROM _meta_kb_chunks_fts
            JOIN _meta_kb_chunks c ON c.id = CAST(_meta_kb_chunks_fts.chunk_id AS INTEGER)
            WHERE _meta_kb_chunks_fts MATCH ?
              AND _meta_kb_chunks_fts.workspace_id = ?
              AND c.workspace_id = ?
            ORDER BY bm25_score ASC
            LIMIT ?
            """,
            (fts_query, ws, ws, top_k),
        ).fetchall()

        if rows:
            return [
                {
                    "chunk_id": r["chunk_id"],
                    "filename": r["filename"],
                    "chunk_index": r["chunk_index"],
                    "content": r["content"],
                    "score": round(abs(float(r["bm25_score"])), 4),
                    "match_method": "fts5_bm25",
                }
                for r in rows
            ]

        # Fallback: lightweight substring overlap for partial tokens/morphology
        all_chunks = conn.execute(
            """
            SELECT id AS chunk_id, filename, chunk_index, content
            FROM _meta_kb_chunks
            WHERE workspace_id = ?
            """,
            (ws,),
        ).fetchall()

        scored: list[tuple[int, dict[str, Any]]] = []
        for row in all_chunks:
            text_lower = row["content"].lower()
            hits = sum(1 for t in tokens if t in text_lower)
            if hits > 0:
                scored.append(
                    (
                        hits,
                        {
                            "chunk_id": row["chunk_id"],
                            "filename": row["filename"],
                            "chunk_index": row["chunk_index"],
                            "content": row["content"],
                            "score": float(hits),
                            "match_method": "keyword_fallback",
                        },
                    )
                )
        scored.sort(key=lambda item: item[0], reverse=True)
        return [item[1] for item in scored[:top_k]]
    finally:
        conn.close()

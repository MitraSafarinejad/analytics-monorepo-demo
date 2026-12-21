import re
from typing import Any
from app.database import get_connection, normalize_workspace_id
from app.text_normalization import normalize_search_text

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "what", "how", "are", "was",
    "were", "have", "has", "about", "into", "over", "show", "give", "tell", "last",
    "از", "به", "در", "با", "برای", "که", "این", "آن", "است", "را", "های", "ها", "می", "شود",
}


def _tokenize(query: str) -> list[str]:
    tokens = re.findall(r"[^\W_]+", normalize_search_text(query))
    for index, token in enumerate(tokens):
        for suffix in ("های", "ها"):
            if token.endswith(suffix) and len(token) - len(suffix) >= 3:
                tokens[index] = token[:-len(suffix)]
                break
    filtered = [t for t in tokens if len(t) >= 2 and t not in STOPWORDS]
    return list(dict.fromkeys(filtered or [t for t in tokens if t not in STOPWORDS]))[:12]


def search_knowledge_chunks(
    query: str,
    workspace_id: str | None = None,
    top_k: int = 4,
) -> list[dict[str, Any]]:
    ws = normalize_workspace_id(workspace_id)
    top_k = min(max(top_k, 1), 8)
    tokens = _tokenize(query)
    if not tokens:
        return []

    # Build a safe FTS5 OR query so multi-word natural language questions rank by BM25
    fts_query = " OR ".join(f'"{t}"' for t in tokens[:12])

    conn = get_connection(read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT
                c.id AS chunk_id,
                c.document_id,
                c.filename,
                c.chunk_index,
                c.content,
                bm25(_meta_kb_chunks_fts) AS bm25_score
            FROM _meta_kb_chunks_fts
            JOIN _meta_kb_chunks c ON c.id = CAST(_meta_kb_chunks_fts.chunk_id AS INTEGER)
            WHERE _meta_kb_chunks_fts MATCH ?
              AND _meta_kb_chunks_fts.workspace_id = ?
              AND c.workspace_id = ?
            ORDER BY bm25_score ASC, c.id ASC
            LIMIT ?
            """,
            (fts_query, ws, ws, top_k * 8),
        ).fetchall()

        if rows:
            return _rank_passages(rows, tokens, top_k, fts=True)

        # Fallback: lightweight substring overlap for partial tokens/morphology
        all_chunks = conn.execute(
            """
            SELECT id AS chunk_id, document_id, filename, chunk_index, content
            FROM _meta_kb_chunks
            WHERE workspace_id = ?
            """,
            (ws,),
        )
        return _rank_passages(all_chunks, tokens, top_k, fts=False)
    finally:
        conn.close()


def _rank_passages(rows, tokens: list[str], top_k: int, fts: bool) -> list[dict[str, Any]]:
    ranked: list[tuple[tuple[int, float], dict[str, Any], str]] = []
    for row in rows:
        normalized = normalize_search_text(row["content"])
        terms = set(re.findall(r"[^\W_]+", normalized))
        hits = sum(token in terms if fts else token in normalized for token in tokens)
        if not hits:
            continue
        score = abs(float(row["bm25_score"])) if fts else float(hits)
        if any(item[2] == normalized for item in ranked):
            continue
        passage = {
            "chunk_id": row["chunk_id"], "document_id": row["document_id"],
            "filename": row["filename"], "chunk_index": row["chunk_index"],
            "source": f'{row["filename"]}#chunk={row["chunk_index"] + 1}',
            "content": row["content"], "score": round(score, 4),
            "match_method": "fts5_bm25" if fts else "keyword_fallback",
        }
        ranked.append(((hits, score), passage, normalized))
        ranked.sort(key=lambda item: item[0], reverse=True)
        del ranked[top_k:]
    if not ranked:
        return []
    # Prefer strong multi-term matches over isolated incidental terms.
    minimum_hits = 2 if ranked[0][0][0] >= 3 else 1
    return [passage for (hits, _), passage, _ in ranked if hits >= minimum_hits]

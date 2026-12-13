from typing import Any
from app.services.ingestion_service import list_kb_documents
from app.services.retrieval_service import search_knowledge_chunks


def search_knowledge_base(
    query: str,
    workspace_id: str = "default",
    top_k: int = 4,
) -> dict[str, Any]:
    docs = list_kb_documents(workspace_id)
    if not docs:
        return {
            "status": "empty",
            "message": "No Knowledge Base documents have been uploaded in this workspace.",
            "passages": [],
            "available_documents": [],
        }

    passages = search_knowledge_chunks(query=query, workspace_id=workspace_id, top_k=top_k)
    return {
        "status": "success",
        "query": query,
        "match_count": len(passages),
        "available_documents": [d["filename"] for d in docs],
        "passages": passages,
        "message": (
            f"Found {len(passages)} relevant passage(s)."
            if passages
            else "No matching passages found for this query; try broader keywords."
        ),
    }
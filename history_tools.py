"""Chat-history tool for the Noggit Red assistant."""

from mistralai import agents

import chat_store


@agents.tool(model_access="direct")
async def search_chat_history(query: str) -> dict[str, object]:
    """Search ALL past conversations with this user, across every chat ever saved.

    Use it when the user refers to earlier requests, previous chats, files or
    results discussed before ("как в прошлый раз", "тот же файл", "что я просил
    ранее"). Returns excerpts of matching messages with the chat title.
    """
    results = chat_store.search_history(query)
    if not results:
        return {"found": 0, "note": "No past messages match this query."}
    return {"found": len(results), "results": results}

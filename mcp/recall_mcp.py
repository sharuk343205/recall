# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.4,<3", "httpx>=0.27"]
# ///
"""
Lets an AI assistant search and add to your ReCall notes over MCP.

A thin client of the ReCall API, so the backend must be running. It is a separate
script with its own dependencies: `uv run mcp/recall_mcp.py`. See mcp/README.md.
"""
import os

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

API_URL = os.environ.get("RECALL_API_URL", "http://localhost:8000").rstrip("/")
API_KEY = os.environ.get("RECALL_API_KEY", "")

server = MCPServer(
    "recall",
    instructions=(
        "ReCall holds the user's own notes and quizzes them on what they learned. Search it when "
        "a question may touch something they studied. Save only when they ask you to."
    ),
)


async def _call(method: str, path: str, **kwargs):
    headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}
    try:
        # Saving waits for the AI to extract facts, which can take a while on long text.
        async with httpx.AsyncClient(base_url=API_URL, headers=headers, timeout=180) as client:
            response = await client.request(method, path, **kwargs)
    except httpx.ConnectError:
        raise ToolError(f"ReCall is not running at {API_URL}. Start the backend first.")
    if response.status_code == 401:
        raise ToolError("ReCall refused the API key. Set RECALL_API_KEY to the backend's API_KEY.")
    if response.is_error:
        raise ToolError(f"ReCall answered {response.status_code}: {response.text[:300]}")
    return response.json()


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
async def search_notes(query: str, limit: int = 5) -> dict:
    """Search the user's notes. Returns an answer with the notes and dates it came from."""
    return await _call("POST", "/api/knowledge/search", json={"query": query, "limit": limit})


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
async def questions_due(limit: int = 10) -> dict:
    """The user's review questions for today. They answer and rate them in the ReCall app."""
    return await _call("GET", "/api/reviews/daily", params={"limit": limit})


@server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False))
async def save_note(
    text: str, why_it_matters: str | None = None, source_url: str | None = None,
    tags: list[str] | None = None,
) -> dict:
    """
    Save something the user asked to remember. ReCall extracts the facts, skips ones it
    already has and writes review questions. Pass their words, not a summary.
    """
    return await _call("POST", "/api/captures/", json={
        "raw_text": text, "source_type": "text", "why_it_matters": why_it_matters,
        "source_url": source_url, "tags": tags or [],
    })


if __name__ == "__main__":
    server.run()

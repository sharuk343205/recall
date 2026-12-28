# ReCall for AI assistants (MCP)

`recall_mcp.py` lets an assistant such as Claude search your notes, see what is due
today and save a note when you ask it to. It talks to the ReCall API, so the backend
must be running. You need [uv](https://docs.astral.sh/uv/); it installs the two
dependencies on first use, apart from the backend's own.

Claude Code:

```bash
claude mcp add recall -- uv run /full/path/to/recall/mcp/recall_mcp.py
```

Claude Desktop and most other apps, in their MCP settings:

```json
{
  "mcpServers": {
    "recall": {
      "command": "uv",
      "args": ["run", "/full/path/to/recall/mcp/recall_mcp.py"]
    }
  }
}
```

If the backend has an `API_KEY`, add `"env": { "RECALL_API_KEY": "..." }` (or
`-e RECALL_API_KEY=...` for Claude Code). `RECALL_API_URL` changes the address from
`http://localhost:8000`.

What the assistant finds is sent to that assistant's provider, like anything else in
the conversation.

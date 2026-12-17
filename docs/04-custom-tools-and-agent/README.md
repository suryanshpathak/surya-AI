# Topic 4: Custom Tools & LangGraph Agent Loop

**Surya AI** is a **tool-calling LangGraph agent** with 10 built-in user-scoped tools, real-time streaming, personas, and safe execution guards.

---

## Step 1 — Built-In Custom Tools (`app/tools.py`)

All tools are registered in `CUSTOM_TOOLS` inside [../../app/tools.py](../../app/tools.py):

| Tool | Purpose |
| :--- | :--- |
| `search_my_documents` | Searches the logged-in user's private uploaded knowledge base (`DocumentStore` hybrid vector + BM25) |
| `web_search` | Searches live web results using `ddgs` |
| `fetch_webpage` | Fetches and extracts webpage text with `beautifulsoup4` while blocking private/loopback/link-local IPs (SSRF guard) |
| `run_python_code` | Runs short Python calculation/verification scripts in an isolated subprocess with a timeout |
| `remember_user_fact` | Saves important user preferences/facts to `MemoryStore` for future chats |
| `save_note` | Saves a named note scoped to the current user (`NoteStore` / `user_notes` table, with `data/notes/` fallback) |
| `read_note` | Reads a user's saved note by title |
| `list_notes` | Lists all notes owned by the active user |
| `calculate` | Safely evaluates arithmetic expressions via Python `ast` |
| `get_current_datetime` | Returns the current UTC/local date and time |

## Step 2 — Context Isolation & Agent Graph (`app/agent.py`)

In [../../app/agent.py](../../app/agent.py), `ProjectAgent._compile_graph()` runs a stateful LangGraph `StateGraph`:
1. `START -> agent` runs the selected tier's bound LLM (`surya-mini`, `surya-core`, or `surya-ultra`) over trimmed conversation history.
2. `tools_condition -> tools`: When the model requests tool calls, `call_tools()` sets Python `contextvars` (`active_user_id`, `active_doc_store`, `active_memory_store`, `active_note_store`) so every tool only sees the authenticated user's data.
3. Loops back to `agent` until the final answer is produced.

`ProjectAgent.stream_chat()` executes the graph via `stream_mode=["messages", "updates"]` so the UI shows live tool execution badges (`Searching knowledge base...`, `Searching the web...`, etc.) and token-by-token text deltas over SSE.

## Next Topic

Proceed to [Topic 5: FastAPI Backend & Surya AI Web Chat UI](../05-api-and-web-ui/README.md).

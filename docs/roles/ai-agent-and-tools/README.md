# Role: LangGraph Agent & Tool Executor (`app/agent.py`, `app/tools.py`)

## Core Files
- [../../../app/agent.py](../../../app/agent.py)
- [../../../app/tools.py](../../../app/tools.py)

## Responsibilities
- **Graph Execution**: `ProjectAgent` runs a stateful LangGraph loop (`START -> agent -> tools_condition -> ToolNode -> agent`).
- **Model Routing & Personas**: Routes each turn to the user's selected Surya model (`surya-mini`, `surya-core`, `surya-ultra`), applies the chosen `PERSONAS` style (`default`, `coder`, `tutor`, `writer`, `analyst`), and trims history to that model's `max_context_messages`.
- **Real-Time Streaming**: `stream_chat()` emits live tool status updates and token deltas over SSE, and `rewind_last_turn()` supports Edit & Regenerate.
- **User-Scoped Tool Execution**: Sets `active_user_id`, `active_doc_store`, `active_memory_store`, and `active_note_store` inside `call_tools()` so notes, RAG documents, and cross-chat memories remain strictly isolated per user.
- **Tools Owned**: `search_my_documents`, `web_search`, `fetch_webpage`, `run_python_code`, `remember_user_fact`, `save_note`, `read_note`, `list_notes`, `calculate`, `get_current_datetime`.

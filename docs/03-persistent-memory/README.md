# Topic 3: Persistent SQLite Chat Memory

Unlike basic chatbots that forget everything when you close the terminal, this project saves every conversation thread in SQLite (`data/chat_history.db`).

---

## Step 1 — How Memory Is Stored

Memory has two parts inside [../../app/memory.py](../../app/memory.py):

1. **LangGraph `SqliteSaver` (`create_sqlite_checkpointer`)**:
   - Automatically saves the full `AgentState` (`messages` + `system_prompt`) keyed by `thread_id` (your `session_id`).
   - Survives server restarts—reopen the same `session_id` and the AI remembers every earlier turn.
2. **`SessionStore` (`chat_sessions` table)**:
   - Stores human-readable metadata (`session_id`, `title`, `topic`, `updated_at`) so the sidebar UI and `GET /api/sessions` can list all conversations quickly.

## Step 2 — How Sessions Map to Topics

When you send a message via `ProjectAgent.chat(session_id, message, topic)`:
- Passing the **same `session_id`** continues that conversation on the same topic.
- Passing a **new `session_id`** starts a clean, isolated conversation.
- Calling `SessionStore.delete_session(session_id)` removes both the session row and its LangGraph checkpoints.

## Step 3 — Inspecting or Resetting Memory

- To reset a single chat, click `x` next to it in the Web UI or call `DELETE /api/sessions/{session_id}`.
- To wipe all saved chat history locally, stop the server and delete `data/chat_history.db` (it will be recreated automatically on next run).

## Next Topic

Proceed to [Topic 4: Custom Tools & LangGraph Agent Loop](../04-custom-tools-and-agent/README.md).

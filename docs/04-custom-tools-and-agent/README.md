# Topic 4: Custom Tools & LangGraph Agent Loop

Your AI is not just a text-only wrapper—it is a **tool-calling LangGraph agent** that can run Python functions when needed.

---

## Step 1 — Built-In Custom Tools

Defined in [../../app/tools.py](../../app/tools.py):

| Tool | Purpose |
| :--- | :--- |
| `get_current_datetime` | Returns the current local date and time |
| `calculate` | Safely evaluates arithmetic expressions using Python `ast` |
| `save_note` | Saves a named text note inside `data/notes/` |
| `read_note` | Reads a saved note by title |
| `list_notes` | Lists all saved note titles |

## Step 2 — How the Agent Loop Works

In [../../app/agent.py](../../app/agent.py), `ProjectAgent._compile_graph()` builds a LangGraph `StateGraph`:

```text
START ──► agent (Gemini + bound tools)
            │
            ├──[tool call requested]──► tools (ToolNode) ──► agent
            │
            └──[final answer ready]───► END
```

1. `agent` sends `SystemMessage` + conversation history to Gemini.
2. If Gemini asks to call a tool (e.g., `calculate("12 * (4 + 3)")` or `save_note(...)`), `tools_condition` routes to `ToolNode(CUSTOM_TOOLS)`.
3. The tool result is added back to `messages` and sent back to `agent` so Gemini writes a natural final answer.

## Step 3 — Adding Your Own Project Tool

1. Open [../../app/tools.py](../../app/tools.py).
2. Write a new function decorated with `@tool` and a clear docstring (Gemini reads the docstring and type hints to know when and how to call it):
   ```python
   @tool
   def lookup_order_status(order_id: str) -> str:
       """Look up the shipping status for a customer order ID."""
       # Replace with your real database or API call
       return f"Order {order_id} is currently in transit."
   ```
3. Add `lookup_order_status` to `CUSTOM_TOOLS` at the bottom of `app/tools.py`.
4. Restart the server—your AI can now call it automatically!

## Next Topic

Proceed to [Topic 5: FastAPI Backend & Web Chat UI](../05-api-and-web-ui/README.md).

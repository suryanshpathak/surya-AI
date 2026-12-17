# Topic 2: Gemini LLM & Topic-Focused Prompts

This guide explains how your custom AI connects to Gemini and stays focused on the same topic across follow-up replies.

---

## Step 1 — Choosing and Swapping the Model

In [../../app/config.py](../../app/config.py), `Settings.gemini_model` reads `GEMINI_MODEL` from `.env` (defaulting to `gemini-3.5-flash-lite`).

To switch models, update `.env` without changing Python code:

```env
GEMINI_MODEL=gemini-3.5-flash-lite
```

And in [../../app/agent.py](../../app/agent.py), `ProjectAgent.__init__` initializes:

```python
base_llm = ChatGoogleGenerativeAI(
    model=settings.gemini_model,
    api_key=settings.google_api_key or None,
)
```

## Step 2 — How Topic Continuity Works

There are two layers keeping replies on the same topic:

1. **System Instruction (`build_system_prompt`)**:
   - When `topic` is empty, `DEFAULT_SYSTEM_PROMPT` tells the AI to maintain continuity with conversation history and answer follow-ups in context.
   - When `topic` is provided (e.g., `"Python backend"`), `build_system_prompt(topic)` adds a strict instruction telling the AI to keep replies grounded in that topic and steer off-topic questions back to it.
2. **Dynamic System Message Injection**:
   In `ProjectAgent._compile_graph()`, `SystemMessage` is prepended right before invoking the model:
   ```python
   system_msg = SystemMessage(content=state.get("system_prompt") or build_system_prompt())
   reply = self._llm_with_tools.invoke([system_msg, *state["messages"]])
   ```
   Because `system_msg` is injected dynamically instead of stored inside `messages`, you can change the persona or topic at any time without breaking saved history.

## Step 3 — Customizing the Personality for Your Project

Edit `DEFAULT_SYSTEM_PROMPT` in [../../app/config.py](../../app/config.py) to give your LLM a custom identity, tone, or domain rules (for example: customer support bot, coding tutor, or project assistant).

## Next Topic

Proceed to [Topic 3: Persistent SQLite Chat Memory](../03-persistent-memory/README.md).

# Topic 2: LLM Engine, Personas & Topic-Focused Prompts

This guide explains how **Surya AI** wires its decoupled model tiers, selects personas, and keeps replies focused on the same topic across follow-up turns.

---

## Step 1 — Model Tiers & Swappable Engine Configuration

Surya AI exposes three original product tiers in [../../app/models.py](../../app/models.py):
- `surya-mini` (**Surya Mini**, `free`)
- `surya-core` (**Surya Core**, `plus`)
- `surya-ultra` (**Surya Ultra**, `pro`)

In [../../app/config.py](../../app/config.py), `Settings.model_engines` reads `GEMINI_MODEL` (default `gemini-3.5-flash-lite`) plus optional per-tier overrides (`SURYA_MINI_ENGINE`, `SURYA_CORE_ENGINE`, `SURYA_ULTRA_ENGINE`) from `.env`, so you can point any Surya tier at another engine without exposing provider names in the UI or changing Python code.

In [../../app/agent.py](../../app/agent.py), `ProjectAgent._get_llm_for_model(model_id)` binds `CUSTOM_TOOLS` per tier and applies that tier's `temperature`.

## Step 2 — Built-In Personas & System Prompt Construction

[../../app/config.py](../../app/config.py) defines `DEFAULT_SYSTEM_PROMPT` (identifying the assistant as **Surya AI**, supporting clean Markdown and LaTeX `$...$` / `$$...$$` math) and five selectable `PERSONAS`:
- `default` — **Balanced**
- `coder` — **Coder** (senior software engineer focus, edge cases, tests)
- `tutor` — **Study Tutor** (step-by-step explanations and analogies)
- `writer` — **Writer** (editorial headings and structured prose)
- `analyst` — **Analyst** (structured tables, pros/cons, next actions)

`build_system_prompt(topic="", persona="default", user_memories=None)` combines:
1. `DEFAULT_SYSTEM_PROMPT`
2. Selected persona instructions (`PERSONAS`)
3. Active user memories saved across chats (`user_memories`)
4. Topic-lock guidance when a non-empty `topic` is supplied so follow-up answers stay anchored to that subject.

## Step 3 — Dynamic Context Trimming & System Injection

Inside `ProjectAgent._compile_graph()` ([../../app/agent.py](../../app/agent.py)):
1. History is trimmed dynamically to each model tier's `max_context_messages` (`12` for Mini, `30` for Core, `60` for Ultra) while preserving complete tool-call/tool-result sequences.
2. `SystemMessage` is prepended at runtime right before invoking the model rather than baked into saved checkpoint messages, allowing topic, persona, or memories to update seamlessly without corrupting chat history.

## Next Topic

Proceed to [Topic 3: Persistent Chat & Database Storage (PostgreSQL / SQLite)](../03-persistent-memory/README.md).

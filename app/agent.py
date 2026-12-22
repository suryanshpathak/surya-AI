import logging
import re
import time
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import uuid4

logger = logging.getLogger("surya.agent")
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from app.config import Settings, build_system_prompt
from app.db import create_checkpointer
from app.memory import (
    FeedbackStore,
    GemStore,
    MemoryStore,
    NoteStore,
    ProjectStore,
    ReminderStore,
    SessionStore,
    ShareStore,
    UsageStore,
)
from app.generators import GeneratedFileStore
from app.models import DEFAULT_MODEL_ID, SURYA_MODELS, get_model_spec
from app.rag import DocumentStore
from app.tools import (
    CUSTOM_TOOLS,
    active_api_key,
    active_cf_account_id,
    active_cf_api_token,
    active_cf_image_edit_model,
    active_cf_image_model,
    active_daily_image_limit,
    active_doc_store,
    active_file_store,
    active_generated_files,
    active_image_model,
    active_input_images,
    active_memory_store,
    active_note_store,
    active_user_id,
)


class AgentState(MessagesState):
    """LangGraph state carrying conversation messages, user_id, model_id, and active topic prompt."""

    system_prompt: str
    user_id: str
    model_id: str


def extract_text(content: Any, include_image_marker: bool = False) -> str:
    """Normalize LangChain message content (string or multimodal blocks) into plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        has_image = False
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if "text" in item:
                    parts.append(str(item["text"]))
                elif item.get("type") == "image_url":
                    has_image = True
        text = "".join(parts)
        if include_image_marker and has_image:
            return f"[Image attached]\n{text}".strip()
        return text
    return str(content)


def _trim_messages(messages: list[BaseMessage], max_messages: int) -> list[BaseMessage]:
    """Keep the most recent `max_messages` starting cleanly at a HumanMessage boundary."""
    if len(messages) <= max_messages:
        return messages
    sliced = messages[-max_messages:]
    for idx, msg in enumerate(sliced):
        if isinstance(msg, HumanMessage):
            return sliced[idx:]
    return sliced


def _build_human_message(text: str, images: list[dict[str, str]] | None = None) -> HumanMessage:
    if not images:
        return HumanMessage(content=text)
    blocks: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for img in images:
        mime = img.get("mime_type", "image/png")
        b64 = img.get("data", "")
        if b64:
            blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    return HumanMessage(content=blocks)


def _extract_latest_images(messages: list[BaseMessage]) -> list[dict[str, str]]:
    """Find images attached to the most recent HumanMessage that included image(s)."""
    for msg in reversed(messages):
        if not isinstance(msg, HumanMessage) or not isinstance(msg.content, list):
            continue
        found: list[dict[str, str]] = []
        for block in msg.content:
            if not isinstance(block, dict) or block.get("type") != "image_url":
                continue
            img_obj = block.get("image_url") or {}
            url = img_obj.get("url", "") if isinstance(img_obj, dict) else str(img_obj)
            if url.startswith("data:") and ";base64," in url:
                header, b64_data = url.split(";base64,", 1)
                mime = header[5:] or "image/jpeg"
                if b64_data:
                    found.append({"mime_type": mime, "data": b64_data})
        if found:
            return found
    return []


def _extract_usage(msg: BaseMessage | None) -> dict[str, int]:
    meta = getattr(msg, "usage_metadata", None) if msg is not None else None
    if not isinstance(meta, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    return {
        "prompt_tokens": int(meta.get("input_tokens", 0) or 0),
        "completion_tokens": int(meta.get("output_tokens", 0) or 0),
        "total_tokens": int(meta.get("total_tokens", 0) or 0),
    }


def _make_smart_title(message: str, topic: str = "") -> str:
    """Create a clean, readable session title without extra API latency."""
    if topic.strip():
        return topic.strip()[:56]
    line = (message or "").strip().splitlines()[0].strip() if (message or "").strip() else ""
    if not line:
        return "New Chat"
    cleaned = re.sub(
        r"^(?:hey\s+surya|hi\s+surya|please|can\s+you\s+please|can\s+you|could\s+you\s+please|"
        r"could\s+you|help\s+me\s+to|help\s+me|i\s+want\s+you\s+to|i\s+need\s+you\s+to|tell\s+me\s+about|"
        r"give\s+me|write\s+me)\s+",
        "",
        line,
        flags=re.IGNORECASE,
    ).strip(" ?!.,:-")
    if not cleaned:
        cleaned = line.strip(" ?!.,:-")
    title = cleaned[:52].rstrip()
    if len(cleaned) > 52 and " " in title:
        title = title.rsplit(" ", 1)[0]
    return (title[:1].upper() + title[1:]) if title else "New Chat"


def _is_retryable_llm_error(exc: Exception) -> bool:
    """Return True for transient overload/rate-limit/model-unavailable API errors."""
    msg = str(exc).lower()
    markers = (
        "503",
        "unavailable",
        "high demand",
        "overloaded",
        "temporarily",
        "429",
        "resource_exhausted",
        "quota",
        "500",
        "504",
        "deadline_exceeded",
        "timed out",
        "timeout",
    )
    return any(m in msg for m in markers)


def _is_model_missing_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return ("404" in msg or "not_found" in msg or "not found" in msg) and "model" in msg


class ProjectAgent:
    """Persistent, streaming, multimodal, tool-enabled Surya AI agent."""

    def __init__(self, settings: Settings, llm: Any | None = None) -> None:
        self.settings = settings
        db_url = settings.database_url
        self.sessions = SessionStore(settings.db_path, database_url=db_url)
        self.memories = MemoryStore(settings.db_path, database_url=db_url)
        self.notes = NoteStore(settings.db_path, database_url=db_url)
        self.documents = DocumentStore(settings.db_path, database_url=db_url)
        self.files = GeneratedFileStore(settings.db_path, database_url=db_url)
        self.usage = UsageStore(settings.db_path, database_url=db_url)
        self._turn_files: dict[str, list[dict]] = {}
        self.shares = ShareStore(settings.db_path, database_url=db_url)
        self.feedback = FeedbackStore(settings.db_path, database_url=db_url)
        self.gems = GemStore(settings.db_path, database_url=db_url)
        self.projects = ProjectStore(settings.db_path, database_url=db_url)
        self.reminders = ReminderStore(settings.db_path, database_url=db_url)
        self._checkpointer, self._ckpt_conn = create_checkpointer(settings.db_path, database_url=db_url)

        self._llms_with_tools: dict[str, Any] = {}
        self._llm_candidates: dict[str, list[tuple[str, Any]]] = {}
        for mid in SURYA_MODELS:
            engine = settings.model_engines.get(mid, settings.gemini_model)
            if llm is not None:
                bound = llm.bind_tools(CUSTOM_TOOLS) if hasattr(llm, "bind_tools") else llm
                self._llms_with_tools[mid] = bound
                self._llm_candidates[mid] = [("custom", bound)]
                continue

            ordered_engines: list[str] = []
            for name in (engine, *settings.fallback_models):
                clean = (name or "").strip()
                if clean and clean not in ordered_engines:
                    ordered_engines.append(clean)

            candidates: list[tuple[str, Any]] = []
            for eng in ordered_engines:
                base_llm = ChatGoogleGenerativeAI(
                    model=eng,
                    api_key=settings.google_api_key or None,
                    max_retries=1,
                )
                bound = base_llm.bind_tools(CUSTOM_TOOLS) if hasattr(base_llm, "bind_tools") else base_llm
                candidates.append((eng, bound))
            self._llm_candidates[mid] = candidates
            self._llms_with_tools[mid] = candidates[0][1]
        self._graph: CompiledStateGraph = self._compile_graph()

    def _invoke_with_fallback(self, model_id: str, messages: list[BaseMessage]) -> BaseMessage:
        candidates = self._llm_candidates.get(model_id) or self._llm_candidates[DEFAULT_MODEL_ID]
        last_exc: Exception | None = None
        all_overload = True
        all_quota = True
        tried_summary: list[str] = []

        for idx, (eng_name, runner) in enumerate(candidates):
            attempts = 2 if idx == 0 else 1
            for attempt in range(attempts):
                try:
                    return runner.invoke(messages)
                except Exception as exc:
                    last_exc = exc
                    msg_low = str(exc).lower()
                    is_quota = "429" in msg_low or "resource_exhausted" in msg_low or "quota" in msg_low
                    is_overload = any(
                        m in msg_low
                        for m in ("503", "unavailable", "high demand", "overloaded", "500", "504", "timeout", "timed out")
                    )
                    retryable = _is_retryable_llm_error(exc)
                    missing = _is_model_missing_error(exc)
                    logger.warning(
                        "LLM call failed for model=%s attempt=%d/%d: %s",
                        eng_name,
                        attempt + 1,
                        attempts,
                        str(exc)[:220],
                    )
                    if not (retryable or missing):
                        raise
                    if not is_overload:
                        all_overload = False
                    if not is_quota:
                        all_quota = False
                    if retryable and attempt + 1 < attempts:
                        time.sleep(0.8 * (attempt + 1))
                        continue
                    code = "429" if is_quota else ("503" if is_overload else ("404" if missing else "err"))
                    tried_summary.append(f"{eng_name} ({code})")
                    break

        tried_str = ", ".join(tried_summary)
        if all_quota and last_exc is not None:
            raise RuntimeError(
                f"Gemini API rate limit/quota reached across models [{tried_str}]. "
                "Please wait a moment or check your Google AI Studio quota."
            ) from last_exc
        if all_overload and last_exc is not None:
            raise RuntimeError(
                f"Surya AI models are temporarily experiencing high demand [{tried_str}]. "
                "Please wait a few seconds and try again."
            ) from last_exc
        if last_exc is not None:
            raise RuntimeError(
                f"Could not get a response from Gemini models [{tried_str}]. "
                f"Last error: {str(last_exc)[:180]}"
            ) from last_exc
        raise RuntimeError("No language model is configured.")

    def _compile_graph(self) -> CompiledStateGraph:
        tool_node = ToolNode(CUSTOM_TOOLS)

        def call_model(state: AgentState) -> dict:
            spec = get_model_spec(state.get("model_id"))
            system_msg = SystemMessage(
                content=state.get("system_prompt") or build_system_prompt(model_name=spec.display_name)
            )
            windowed = _trim_messages(list(state["messages"]), spec.max_context_messages)
            reply = self._invoke_with_fallback(spec.model_id, [system_msg, *windowed])
            return {"messages": [reply]}

        def call_tools(state: AgentState, config: RunnableConfig) -> dict:
            cfg = (config or {}).get("configurable", {})
            run_id = cfg.get("turn_run_id", "")
            img_limit = cfg.get("daily_image_limit")
            sink = self._turn_files.get(run_id)
            input_imgs = _extract_latest_images(list(state.get("messages", [])))
            with self._tool_context(
                state.get("user_id", ""),
                generated_sink=sink,
                input_images=input_imgs,
                daily_image_limit=img_limit,
            ):
                return tool_node.invoke(state)

        builder = StateGraph(AgentState)
        builder.add_node("agent", call_model)
        builder.add_node("tools", call_tools)
        builder.add_edge(START, "agent")
        builder.add_conditional_edges("agent", tools_condition)
        builder.add_edge("tools", "agent")
        return builder.compile(checkpointer=self._checkpointer)

    @contextmanager
    def _tool_context(
        self,
        user_id: str,
        generated_sink: list[dict] | None = None,
        input_images: list[dict[str, str]] | None = None,
        daily_image_limit: int | None = None,
    ) -> Iterator[None]:
        t_uid = active_user_id.set(user_id or "shared")
        t_doc = active_doc_store.set(self.documents)
        t_mem = active_memory_store.set(self.memories)
        t_note = active_note_store.set(self.notes)
        t_file = active_file_store.set(self.files)
        t_sink = active_generated_files.set(generated_sink)
        t_key = active_api_key.set(self.settings.google_api_key)
        t_img_model = active_image_model.set(self.settings.image_model)
        t_img_limit = active_daily_image_limit.set(
            int(daily_image_limit) if daily_image_limit else self.settings.daily_image_limit
        )
        t_cf_acc = active_cf_account_id.set(self.settings.cf_account_id)
        t_cf_tok = active_cf_api_token.set(self.settings.cf_api_token)
        t_cf_mod = active_cf_image_model.set(self.settings.cf_image_model)
        t_cf_edit = active_cf_image_edit_model.set(self.settings.cf_image_edit_model)
        t_imgs = active_input_images.set(input_images or [])
        try:
            yield
        finally:
            active_user_id.reset(t_uid)
            active_doc_store.reset(t_doc)
            active_memory_store.reset(t_mem)
            active_note_store.reset(t_note)
            active_file_store.reset(t_file)
            active_generated_files.reset(t_sink)
            active_api_key.reset(t_key)
            active_image_model.reset(t_img_model)
            active_daily_image_limit.reset(t_img_limit)
            active_cf_account_id.reset(t_cf_acc)
            active_cf_api_token.reset(t_cf_tok)
            active_cf_image_model.reset(t_cf_mod)
            active_cf_image_edit_model.reset(t_cf_edit)
            active_input_images.reset(t_imgs)

    @staticmethod
    def _append_missing_file_links(reply: str, generated: list[dict]) -> str:
        additions: list[str] = []
        for f in generated:
            url = f.get("url", "")
            if not url or url in reply:
                continue
            fname = f.get("filename", "file")
            if str(f.get("mime_type", "")).startswith("image/"):
                additions.append(f"![{fname}]({url})\n[Download {fname}]({url})")
            else:
                additions.append(f"[Download {fname}]({url})")
        if not additions:
            return reply
        base = reply.strip()
        extra = "\n\n".join(additions)
        return f"{base}\n\n{extra}" if base else extra

    def _build_state_input(
        self,
        message: str,
        topic: str,
        user_id: str,
        images: list[dict[str, str]] | None = None,
        model_id: str = DEFAULT_MODEL_ID,
        persona: str = "default",
        mode: str = "chat",
        gem_id: str = "",
        language: str = "en",
    ) -> dict[str, Any]:
        spec = get_model_spec(model_id)
        memories = [m["fact"] for m in self.memories.list_memories(user_id)] if user_id else []
        documents = self.documents.list_documents(user_id) if user_id else []
        gem = self.gems.get_gem(user_id, gem_id) if (user_id and gem_id) else None
        effective_mode = mode
        if gem and (not mode or mode == "chat") and gem.get("default_mode"):
            effective_mode = gem["default_mode"]
        system_prompt = build_system_prompt(
            topic=topic,
            memories=memories,
            documents=documents,
            model_name=spec.display_name,
            persona=persona,
            mode=effective_mode,
            gem_name=gem["name"] if gem else "",
            gem_instructions=gem["instructions"] if gem else "",
            language=language,
        )
        return {
            "messages": [_build_human_message(message, images)],
            "system_prompt": system_prompt,
            "user_id": user_id,
            "model_id": spec.model_id,
        }

    def chat(
        self,
        session_id: str,
        message: str,
        topic: str = "",
        user_id: str = "",
        images: list[dict[str, str]] | None = None,
        model_id: str = DEFAULT_MODEL_ID,
        persona: str = "default",
        mode: str = "chat",
        gem_id: str = "",
        daily_image_limit: int | None = None,
        language: str = "en",
    ) -> str:
        """Send a user message in a persisted session and return the assistant reply."""
        clean_topic = topic.strip()
        payload = self._build_state_input(
            message,
            clean_topic,
            user_id,
            images,
            model_id=model_id,
            persona=persona,
            mode=mode,
            gem_id=gem_id,
            language=language,
        )

        run_id = uuid4().hex
        generated: list[dict] = []
        self._turn_files[run_id] = generated
        try:
            result = self._graph.invoke(
                payload,
                config={
                    "configurable": {
                        "thread_id": session_id,
                        "turn_run_id": run_id,
                        "daily_image_limit": daily_image_limit,
                    }
                },
            )
        finally:
            self._turn_files.pop(run_id, None)

        title = _make_smart_title(message, clean_topic)
        self.sessions.upsert_session(
            session_id=session_id,
            title=title,
            topic=clean_topic,
            user_id=user_id,
        )

        reply_msg = result["messages"][-1]
        usage = _extract_usage(reply_msg)
        if user_id:
            self.usage.log_usage(user_id=user_id, session_id=session_id, mode=mode, **usage)
        return self._append_missing_file_links(extract_text(reply_msg.content), generated)

    def stream_chat(
        self,
        session_id: str,
        message: str,
        topic: str = "",
        user_id: str = "",
        images: list[dict[str, str]] | None = None,
        model_id: str = DEFAULT_MODEL_ID,
        persona: str = "default",
        mode: str = "chat",
        gem_id: str = "",
        daily_image_limit: int | None = None,
        language: str = "en",
    ) -> Iterator[dict[str, Any]]:
        """Stream tool status updates and token deltas from the LangGraph agent."""
        clean_topic = topic.strip()
        payload = self._build_state_input(
            message,
            clean_topic,
            user_id,
            images,
            model_id=model_id,
            persona=persona,
            mode=mode,
            gem_id=gem_id,
            language=language,
        )

        accumulated: list[str] = []
        usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        seen_tools: set[str] = set()
        run_id = uuid4().hex
        generated: list[dict] = []
        emitted_file_ids: set[str] = set()
        self._turn_files[run_id] = generated
        try:
            for chunk, metadata in self._graph.stream(
                payload,
                config={
                    "configurable": {
                        "thread_id": session_id,
                        "turn_run_id": run_id,
                        "daily_image_limit": daily_image_limit,
                    }
                },
                stream_mode="messages",
            ):
                node = metadata.get("langgraph_node") if isinstance(metadata, dict) else ""
                if isinstance(chunk, (AIMessageChunk, AIMessage)) and node == "agent":
                    for tc in getattr(chunk, "tool_calls", []) or []:
                        name = tc.get("name")
                        if name and name not in seen_tools:
                            seen_tools.add(name)
                            yield {"type": "status", "text": f"Using tool: {name}..."}

                    delta = extract_text(chunk.content)
                    if delta:
                        accumulated.append(delta)
                        yield {"type": "delta", "text": delta}

                    u = _extract_usage(chunk)
                    if u["total_tokens"] > 0:
                        usage_totals = u
                elif isinstance(chunk, ToolMessage):
                    seen_tools.clear()
                    for g in generated:
                        fid = g.get("file_id")
                        if fid and fid not in emitted_file_ids:
                            emitted_file_ids.add(fid)
                            yield {"type": "file", "file": g}
        finally:
            self._turn_files.pop(run_id, None)

        full_reply = "".join(accumulated).strip()
        if not full_reply:
            history = self.get_history(session_id)
            if history and history[-1]["role"] == "assistant":
                full_reply = history[-1]["content"]
        full_reply = self._append_missing_file_links(full_reply, generated)

        title = _make_smart_title(message, clean_topic)
        self.sessions.upsert_session(
            session_id=session_id,
            title=title,
            topic=clean_topic,
            user_id=user_id,
        )
        if user_id:
            self.usage.log_usage(user_id=user_id, session_id=session_id, mode=mode, **usage_totals)

        yield {
            "type": "done",
            "session_id": session_id,
            "topic": clean_topic,
            "reply": full_reply,
            "files": generated,
            "usage": usage_totals,
        }

    def rewind_last_turn(self, session_id: str) -> str | None:
        """Remove messages from the last HumanMessage onward and return its text."""
        config = {"configurable": {"thread_id": session_id}}
        snapshot = self._graph.get_state(config)
        messages: list[BaseMessage] = list(snapshot.values.get("messages", [])) if snapshot and snapshot.values else []
        last_human_idx = None
        for idx in range(len(messages) - 1, -1, -1):
            if isinstance(messages[idx], HumanMessage):
                last_human_idx = idx
                break
        if last_human_idx is None:
            return None

        last_prompt = extract_text(messages[last_human_idx].content)
        removals = [RemoveMessage(id=m.id) for m in messages[last_human_idx:] if getattr(m, "id", None)]
        if removals:
            self._graph.update_state(config, {"messages": removals}, as_node="tools")
        return last_prompt

    def get_history(self, session_id: str) -> list[dict[str, Any]]:
        """Return persisted human/assistant message history, preserving attached images and generated file tags."""
        snapshot = self._graph.get_state({"configurable": {"thread_id": session_id}})
        messages = snapshot.values.get("messages", []) if snapshot and snapshot.values else []
        file_tag_re = re.compile(r"!?\[[^\]]*\]\(/api/files/[a-zA-Z0-9_-]+\)")
        history: list[dict[str, Any]] = []
        pending_file_tags: list[str] = []

        for msg in messages:
            if isinstance(msg, HumanMessage):
                pending_file_tags.clear()
                imgs: list[str] = []
                if isinstance(msg.content, list):
                    for item in msg.content:
                        if isinstance(item, dict) and item.get("type") == "image_url":
                            img_obj = item.get("image_url") or {}
                            url = img_obj.get("url", "") if isinstance(img_obj, dict) else str(img_obj)
                            if url.startswith("data:image/"):
                                imgs.append(url)
                entry: dict[str, Any] = {
                    "role": "user",
                    "content": extract_text(msg.content, include_image_marker=not bool(imgs)),
                }
                if imgs:
                    entry["images"] = imgs
                history.append(entry)
            elif isinstance(msg, ToolMessage):
                tool_text = extract_text(msg.content)
                for tag in file_tag_re.findall(tool_text):
                    if tag not in pending_file_tags:
                        pending_file_tags.append(tag)
            elif isinstance(msg, AIMessage):
                text = extract_text(msg.content)
                if text:
                    missing = [
                        tag
                        for tag in pending_file_tags
                        if (tag.split("(", 1)[1].rstrip(")") not in text)
                    ]
                    if missing:
                        text = f"{text.rstrip()}\n\n" + "\n\n".join(missing)
                    pending_file_tags.clear()
                    history.append({"role": "assistant", "content": text})
        return history

    def close(self) -> None:
        self.sessions.close()
        self.memories.close()
        self.notes.close()
        self.documents.close()
        self.files.close()
        self.usage.close()
        self.shares.close()
        self.feedback.close()
        self.gems.close()
        self.projects.close()
        self.reminders.close()
        self._ckpt_conn.close()

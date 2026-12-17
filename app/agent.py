from contextlib import contextmanager
from typing import Any, Iterator
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from app.config import Settings, build_system_prompt
from app.db import create_checkpointer
from app.memory import (
    FeedbackStore,
    MemoryStore,
    NoteStore,
    SessionStore,
    ShareStore,
    UsageStore,
)
from app.models import DEFAULT_MODEL_ID, SURYA_MODELS, get_model_spec
from app.rag import DocumentStore
from app.tools import (
    CUSTOM_TOOLS,
    active_doc_store,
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


def _extract_usage(msg: BaseMessage | None) -> dict[str, int]:
    meta = getattr(msg, "usage_metadata", None) if msg is not None else None
    if not isinstance(meta, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    return {
        "prompt_tokens": int(meta.get("input_tokens", 0) or 0),
        "completion_tokens": int(meta.get("output_tokens", 0) or 0),
        "total_tokens": int(meta.get("total_tokens", 0) or 0),
    }


class ProjectAgent:
    """Persistent, streaming, multimodal, tool-enabled Surya AI agent."""

    def __init__(self, settings: Settings, llm: Any | None = None) -> None:
        self.settings = settings
        db_url = settings.database_url
        self.sessions = SessionStore(settings.db_path, database_url=db_url)
        self.memories = MemoryStore(settings.db_path, database_url=db_url)
        self.notes = NoteStore(settings.db_path, database_url=db_url)
        self.documents = DocumentStore(settings.db_path, database_url=db_url)
        self.usage = UsageStore(settings.db_path, database_url=db_url)
        self.shares = ShareStore(settings.db_path, database_url=db_url)
        self.feedback = FeedbackStore(settings.db_path, database_url=db_url)
        self._checkpointer, self._ckpt_conn = create_checkpointer(settings.db_path, database_url=db_url)

        self._llms_with_tools: dict[str, Any] = {}
        for mid in SURYA_MODELS:
            engine = settings.model_engines.get(mid, settings.gemini_model)
            base_llm = llm or ChatGoogleGenerativeAI(
                model=engine,
                api_key=settings.google_api_key or None,
            )
            self._llms_with_tools[mid] = (
                base_llm.bind_tools(CUSTOM_TOOLS) if hasattr(base_llm, "bind_tools") else base_llm
            )
        self._graph: CompiledStateGraph = self._compile_graph()

    def _compile_graph(self) -> CompiledStateGraph:
        tool_node = ToolNode(CUSTOM_TOOLS)

        def call_model(state: AgentState) -> dict:
            spec = get_model_spec(state.get("model_id"))
            system_msg = SystemMessage(
                content=state.get("system_prompt") or build_system_prompt(model_name=spec.display_name)
            )
            windowed = _trim_messages(list(state["messages"]), spec.max_context_messages)
            llm_runner = self._llms_with_tools.get(spec.model_id, self._llms_with_tools[DEFAULT_MODEL_ID])
            reply = llm_runner.invoke([system_msg, *windowed])
            return {"messages": [reply]}

        def call_tools(state: AgentState) -> dict:
            with self._tool_context(state.get("user_id", "")):
                return tool_node.invoke(state)

        builder = StateGraph(AgentState)
        builder.add_node("agent", call_model)
        builder.add_node("tools", call_tools)
        builder.add_edge(START, "agent")
        builder.add_conditional_edges("agent", tools_condition)
        builder.add_edge("tools", "agent")
        return builder.compile(checkpointer=self._checkpointer)

    @contextmanager
    def _tool_context(self, user_id: str) -> Iterator[None]:
        t_uid = active_user_id.set(user_id or "shared")
        t_doc = active_doc_store.set(self.documents)
        t_mem = active_memory_store.set(self.memories)
        t_note = active_note_store.set(self.notes)
        try:
            yield
        finally:
            active_user_id.reset(t_uid)
            active_doc_store.reset(t_doc)
            active_memory_store.reset(t_mem)
            active_note_store.reset(t_note)

    def _build_state_input(
        self,
        message: str,
        topic: str,
        user_id: str,
        images: list[dict[str, str]] | None = None,
        model_id: str = DEFAULT_MODEL_ID,
        persona: str = "default",
    ) -> dict[str, Any]:
        spec = get_model_spec(model_id)
        memories = [m["fact"] for m in self.memories.list_memories(user_id)] if user_id else []
        system_prompt = build_system_prompt(
            topic=topic,
            memories=memories,
            model_name=spec.display_name,
            persona=persona,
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
        )

        result = self._graph.invoke(
            payload,
            config={"configurable": {"thread_id": session_id}},
        )

        title = clean_topic or message.strip().splitlines()[0][:50] or "New Chat"
        self.sessions.upsert_session(
            session_id=session_id,
            title=title,
            topic=clean_topic,
            user_id=user_id,
        )

        reply_msg = result["messages"][-1]
        usage = _extract_usage(reply_msg)
        if user_id:
            self.usage.log_usage(user_id=user_id, session_id=session_id, **usage)
        return extract_text(reply_msg.content)

    def stream_chat(
        self,
        session_id: str,
        message: str,
        topic: str = "",
        user_id: str = "",
        images: list[dict[str, str]] | None = None,
        model_id: str = DEFAULT_MODEL_ID,
        persona: str = "default",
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
        )

        accumulated: list[str] = []
        usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        seen_tools: set[str] = set()

        for chunk, metadata in self._graph.stream(
            payload,
            config={"configurable": {"thread_id": session_id}},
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

        full_reply = "".join(accumulated).strip()
        if not full_reply:
            history = self.get_history(session_id)
            if history and history[-1]["role"] == "assistant":
                full_reply = history[-1]["content"]

        title = clean_topic or message.strip().splitlines()[0][:50] or "New Chat"
        self.sessions.upsert_session(
            session_id=session_id,
            title=title,
            topic=clean_topic,
            user_id=user_id,
        )
        if user_id:
            self.usage.log_usage(user_id=user_id, session_id=session_id, **usage_totals)

        yield {
            "type": "done",
            "session_id": session_id,
            "topic": clean_topic,
            "reply": full_reply,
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

    def get_history(self, session_id: str) -> list[dict[str, str]]:
        """Return persisted human/assistant message history for a session."""
        snapshot = self._graph.get_state({"configurable": {"thread_id": session_id}})
        messages = snapshot.values.get("messages", []) if snapshot and snapshot.values else []
        history: list[dict[str, str]] = []
        for msg in messages:
            if isinstance(msg, HumanMessage):
                history.append({"role": "user", "content": extract_text(msg.content, include_image_marker=True)})
            elif isinstance(msg, AIMessage):
                text = extract_text(msg.content)
                if text:
                    history.append({"role": "assistant", "content": text})
        return history

    def close(self) -> None:
        self.sessions.close()
        self.memories.close()
        self.notes.close()
        self.documents.close()
        self.usage.close()
        self.shares.close()
        self.feedback.close()
        self._ckpt_conn.close()

import os
import sys
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph

DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful, thoughtful conversational AI assistant like Gemini, Claude, and ChatGPT. "
    "Maintain continuity with the conversation history, answer follow-up questions in the context "
    "of the current topic, and ask clarifying questions only when needed."
)


class TopicState(MessagesState):
    """Conversation state carrying message history and the active system instruction."""

    system_prompt: str


def extract_text(content: object) -> str:
    """Normalize LangChain message content (string or structured blocks) into plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
        return "".join(parts)
    return str(content)


def build_chatbot() -> CompiledStateGraph:
    """Create a Gemini-powered LangGraph chatbot with in-memory thread persistence."""
    model_name = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    llm = ChatGoogleGenerativeAI(model=model_name)

    def call_model(state: TopicState) -> dict:
        system_msg = SystemMessage(content=state.get("system_prompt", DEFAULT_SYSTEM_PROMPT))
        reply = llm.invoke([system_msg, *state["messages"]])
        return {"messages": [reply]}

    graph = StateGraph(TopicState)
    graph.add_node("model", call_model)
    graph.add_edge(START, "model")

    return graph.compile(checkpointer=InMemorySaver())


def main() -> None:
    load_dotenv()

    if not os.getenv("GOOGLE_API_KEY"):
        print(
            "Error: GOOGLE_API_KEY is not set.\n"
            "1. Get a free API key from Google AI Studio: https://aistudio.google.com/apikey\n"
            "2. Add it to .env: GOOGLE_API_KEY=your_key_here",
            file=sys.stderr,
        )
        sys.exit(1)

    chatbot = build_chatbot()
    thread_counter = 1
    thread_id = f"session-{thread_counter}"
    active_topic_prompt = DEFAULT_SYSTEM_PROMPT

    print("AI Chatbot ready (powered by Gemini + LangGraph memory).")
    print("Commands: /topic <subject> to lock a topic | /new to reset chat | /exit to quit\n")

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break

        if not user_input:
            continue

        lower = user_input.lower()
        if lower in {"/exit", "/quit", "exit", "quit"}:
            print("Goodbye!")
            break

        if lower in {"/new", "/reset"}:
            thread_counter += 1
            thread_id = f"session-{thread_counter}"
            active_topic_prompt = DEFAULT_SYSTEM_PROMPT
            print("AI: Started a fresh conversation.\n")
            continue

        if lower == "/topic" or lower.startswith("/topic "):
            topic = user_input[6:].strip()
            if topic:
                thread_counter += 1
                thread_id = f"session-{thread_counter}"
                active_topic_prompt = (
                    f"{DEFAULT_SYSTEM_PROMPT} Focus specifically on this topic: '{topic}'. "
                    "Keep all replies grounded in this topic and guide off-topic questions back to it."
                )
                print(f"AI: Topic set to '{topic}' (conversation reset).\n")
            else:
                print("AI: Please provide a topic, e.g. /topic Python programming\n")
            continue

        result = chatbot.invoke(
            {
                "messages": [HumanMessage(content=user_input)],
                "system_prompt": active_topic_prompt,
            },
            config={"configurable": {"thread_id": thread_id}},
        )

        last_message = result["messages"][-1]
        print(f"\nAI: {extract_text(last_message.content)}\n")


if __name__ == "__main__":
    main()

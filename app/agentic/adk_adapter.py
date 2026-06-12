from typing import Any


def is_live_agent_enabled() -> bool:
    from app.core.config import settings
    if not settings.agentic_workflow_enabled:
        return False
    # If using Vertex AI, we don't need a Gemini API Key (uses IAM service account credentials)
    if not settings.use_vertex_ai:
        if settings.gemini_api_key in (None, "", "replace-me") or "mock" in settings.gemini_api_key.lower():
            return False
    try:
        from google.adk.agents.llm_agent import Agent  # noqa: F401
        return True
    except ImportError:
        return False


def load_google_adk_agent_class() -> Any:
    # Lazy import keeps the current shell importable before Docker installs google-adk.
    try:
        from google.adk.agents.llm_agent import Agent
    except ImportError as exc:
        raise RuntimeError("google-adk is not installed. Run pip install -r requirements.txt.") from exc
    return Agent


async def run_adk_agent(agent: Any, message_text: str, user_id: str = "adk_user", session_id: str = "adk_session") -> Any:
    import os
    from app.core.config import settings
    if settings.gemini_api_key and settings.gemini_api_key != "replace-me" and not os.environ.get("GEMINI_API_KEY"):
        os.environ["GEMINI_API_KEY"] = settings.gemini_api_key

    from google.adk.runners import InMemoryRunner
    from google.genai.types import Content, Part
    
    runner = InMemoryRunner(agent=agent)
    runner.auto_create_session = True
    new_msg = Content(parts=[Part.from_text(text=message_text)])
    
    output = None
    async for event in runner.run_async(user_id=user_id, session_id=session_id, new_message=new_msg):
        if event.output is not None:
            output = event.output
    return output


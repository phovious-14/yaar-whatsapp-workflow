from typing import Any


def is_live_agent_enabled() -> bool:
    from app.core.config import settings
    if not settings.agentic_workflow_enabled:
        return False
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

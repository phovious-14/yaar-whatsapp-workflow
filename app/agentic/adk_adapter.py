from typing import Any


def load_google_adk_agent_class() -> Any:
    # Lazy import keeps the current shell importable before Docker installs google-adk.
    try:
        from google.adk.agents.llm_agent import Agent
    except ImportError as exc:
        raise RuntimeError("google-adk is not installed. Run pip install -r requirements.txt.") from exc
    return Agent

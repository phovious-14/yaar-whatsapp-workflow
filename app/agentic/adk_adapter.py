from typing import Any


def is_live_agent_enabled() -> bool:
    import sys
    if "pytest" in sys.modules:
        return False
        
    from app.core.config import settings
    if not settings.agentic_workflow_enabled:
        return False
    # If using Vertex AI, we don't need a Gemini API Key (uses IAM service account credentials)
    if not settings.use_vertex_ai:
        if settings.gemini_api_key in (None, "", "replace-me") or "mock" in settings.gemini_api_key.lower():
            return False
    try:
        from langchain_core.language_models import BaseChatModel  # noqa: F401
        return True
    except ImportError:
        return False


def load_google_adk_agent_class() -> Any:
    # Retain Agent wrapper definition to keep existing agent files unchanged
    class Agent:
        def __init__(self, name: str, model: str, instruction: str, output_schema: Any = None):
            self.name = name
            self.model = model
            self.instruction = instruction
            self.output_schema = output_schema
    return Agent


async def run_adk_agent(agent: Any, message_text: str, user_id: str = "adk_user", session_id: str = "adk_session") -> Any:
    from app.core.config import settings
    from langchain_core.messages import SystemMessage, HumanMessage
    
    model_name = agent.model
    if "models/" in model_name:
        model_name = model_name.split("models/")[-1]

    if settings.use_vertex_ai:
        from langchain_google_vertexai import ChatVertexAI
        chat_model = ChatVertexAI(
            model_name=model_name,
            location=settings.vertex_ai_location,
            project=settings.gcp_project_id
        )
    else:
        from langchain_google_genai import ChatGoogleGenerativeAI
        chat_model = ChatGoogleGenerativeAI(
            model=model_name,
            google_api_key=settings.gemini_api_key
        )

    messages = [
        SystemMessage(content=agent.instruction),
        HumanMessage(content=message_text)
    ]

    if getattr(agent, "output_schema", None) is not None:
        structured_model = chat_model.with_structured_output(agent.output_schema)
        response = await structured_model.ainvoke(messages)
        return response
    else:
        response = await chat_model.ainvoke(messages)
        return response.content


async def get_embedding(text: str) -> list[float]:
    from app.core.config import settings
    import sys
    if "pytest" in sys.modules or not settings.agentic_workflow_enabled:
        import random
        # Return a deterministic or random vector for testing
        # We can seed it with the hash of the text so that it is deterministic for the same text
        import hashlib
        h = hashlib.sha256(text.encode("utf-8")).digest()
        # Create 768 float elements between 0.0 and 1.0 from the hash bytes
        res = []
        for i in range(768):
            val = (h[i % len(h)] + i) % 256
            res.append(float(val) / 256.0)
        return res
        
    if settings.use_vertex_ai:
        from langchain_google_vertexai import VertexAIEmbeddings
        embeddings = VertexAIEmbeddings(
            model_name="text-embedding-004",
            project=settings.gcp_project_id,
            location=settings.vertex_ai_location
        )
    else:
        from langchain_google_genai import GoogleGenerativeAIEmbeddings
        embeddings = GoogleGenerativeAIEmbeddings(
            model="models/text-embedding-004",
            google_api_key=settings.gemini_api_key
        )
    
    return await embeddings.aembed_query(text)


import asyncio
import os
import sys
import json
from dotenv import load_dotenv

# Ensure the root folder is in the python path
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

# Load environment variables from .env
load_dotenv()

from app.core.config import settings
from app.agentic.adk_adapter import load_google_adk_agent_class, run_adk_agent
from app.agentic.research_agent import ResearchSpecificationOutput

async def run_local_research(product_key: str):
    # Setup Gemini API key for local execution
    if settings.gemini_api_key and not os.environ.get("GEMINI_API_KEY"):
        os.environ["GEMINI_API_KEY"] = settings.gemini_api_key
        
    print(f"\n--- Initializing ADK Agent ---")
    print(f"Model: {settings.gemini_model}")
    print(f"Using Vertex AI: {settings.use_vertex_ai}")
    
    Agent = load_google_adk_agent_class()
    agent = Agent(
        name="hardware_spec_research_agent",
        model=settings.gemini_model,
        instruction=(
            f"You are an industrial hardware and tools research agent. "
            f"Research the specification details for the product: '{product_key}'. "
            f"Identify what attributes/specifications are required to buy or sell this item "
            f"in an industrial sourcing context. Provide a clear question and a list of common options "
            f"for each specification field."
        ),
        output_schema=ResearchSpecificationOutput,
    )
    
    print(f"Running research for: '{product_key}'...\n")
    try:
        research_result = await run_adk_agent(
            agent, 
            message_text=f"Research specification schema for: {product_key}"
        )
        if not research_result:
            print("Error: No result returned from the agent.")
            return

        # Format and display output
        print("=== Research Result ===")
        print(f"Product Name: {research_result.product_name}")
        print(f"Aliases: {research_result.aliases}")
        print(f"Required Fields: {research_result.required_fields}")
        print(f"Optional Fields: {research_result.optional_fields}")
        print("\n--- Specification Fields ---")
        for f in research_result.fields:
            print(f"Key: {f.key}")
            print(f"  Label: {f.label}")
            print(f"  Question: {f.question}")
            print(f"  Options: {f.options}")
            print()
            
    except Exception as e:
        print(f"\nAn error occurred during agent run:")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    if len(sys.argv) > 1:
        product = " ".join(sys.argv[1:])
    else:
        product = input("Enter product name to research (e.g. abrasives): ").strip()
        
    if not product:
        print("Product name cannot be empty.")
        sys.exit(1)
        
    asyncio.run(run_local_research(product))

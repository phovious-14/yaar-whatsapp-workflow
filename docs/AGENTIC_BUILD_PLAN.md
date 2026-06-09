# Agentic Build Plan

This document records the approved direction before product workflow code is connected to WhatsApp.

## Approved Stack

- FastAPI for API and webhook handling.
- PostgreSQL for durable workflow state.
- Redis and RQ for background jobs.
- SQLAlchemy and Alembic for database access and migrations.
- Google ADK for agent/tool structure.
- Gemini through Google GenAI for model calls.
- Pydantic for strict agent/tool input and output schemas.
- FastAPI templates/Jinja for the first admin panel.

## Safety Shape

Google ADK is the agent brain, but Yaar's state machine is the law.

The model can request an action. It cannot execute side effects directly.

Every side-effect action must pass:

1. Current state lookup.
2. Allowed-action check.
3. Pydantic input validation.
4. Idempotency check.
5. Tool execution.
6. Compact observation logging.

## Feature Flag

The current WhatsApp shell remains active while the agent workflow is built.

```text
AGENTIC_WORKFLOW_ENABLED=false
```

When the flag is `false`, inbound WhatsApp messages only use the simple hi/help/feedback/language shell.

## Build Order

1. State machine and allowed actions. Done in `app/agentic/actions.py` and `app/agentic/state_machine.py`.
2. Tool contracts. Done in `app/agentic/tools/contracts.py` and `app/agentic/tools/registry.py`.
3. Database reset/migrations. Done with fresh baseline `alembic/versions/20260609_0001_agentic_initial.py`.
4. Seed data and product spec templates. Done in `app/data/product_spec_templates.json`, `app/data/seed_suppliers.csv`, and `app/data/seed_loader.py`.
5. Google ADK router agent. Done in `app/agentic/router_agent.py` with deterministic fallback and lazy ADK factory.
6. Inquiry extraction and missing-spec flow. Done in `app/agentic/inquiry_extractor.py` and `app/agentic/spec_templates.py`, with one-question-at-a-time prompt planning.
7. Supplier onboarding and matching. Done with `app/agentic/supplier_matcher.py`, all-scope supplier support, and seed-backed runtime match observations.
8. Supplier quote parsing. Done with `app/agentic/quote_parser.py`, deterministic quote/reject/no-stock parsing, missing-field detection, and runtime observations.
9. Buyer quote summary. Done with `app/agentic/quote_summarizer.py`, cheapest/fastest ranking, masked supplier options, and runtime summary observations.
10. Recovery workers. Done with `app/agentic/recovery.py`, expiry/follow-up/retry decision policy, and runtime recovery observations.
11. Admin panel.

## Local Reset Required For Fresh Schema

The Step 4 schema replaces the old local MVP schema. For local testing, reset Postgres before applying the new migration:

```powershell
docker compose down -v
docker compose up --build
docker compose exec api alembic upgrade head
docker compose exec api python -m app.data.seed_loader
```

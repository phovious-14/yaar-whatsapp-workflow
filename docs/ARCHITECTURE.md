# Yaar Architecture

Yaar is being rebuilt as a WhatsApp-first sourcing workflow engine.

## Current Runtime

The active production path is still intentionally small:

```text
WhatsApp Webhook
-> Message Parser
-> Inbound Queue
-> WhatsApp Shell Worker
-> Help / Feedback / Language Reply
-> Message Log
```

The full sourcing workflow remains behind:

```env
AGENTIC_WORKFLOW_ENABLED=false
```

## Agentic Runtime Shape

The planned workflow is:

```text
WhatsApp Webhook
-> Message Logger
-> Load User + Conversation State
-> Google ADK Agent proposes action
-> Yaar State Machine validates action
-> Tool Contract validates input
-> Tool executes side effect
-> Compact observation is logged
-> State is updated
-> WhatsApp response is sent
```

Google ADK is the agent layer. The deterministic Yaar state machine is the safety layer.

## Clean Schema

The fresh Step 4 schema contains:

- `users`
- `buyers`
- `suppliers`
- `inquiries`
- `inquiry_supplier_routes`
- `quotes`
- `message_logs`
- `conversation_state`
- `agent_runs`
- `scheduled_jobs`
- `audit_logs`

`audit_logs` is kept for feedback and internal review events.

## Local Reset

The old local MVP schema is not migrated forward. For local testing, reset the database:

```powershell
docker compose down -v
docker compose up --build
docker compose exec api alembic upgrade head
```

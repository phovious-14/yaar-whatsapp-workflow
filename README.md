# Yaar WhatsApp Workflow

FastAPI backend for Yaar's WhatsApp-first industrial sourcing workflow.

The current runtime is intentionally split into two layers:

1. **Stable WhatsApp shell**: webhook receive, message logging, `hi`, `help`, `feedback`, and language selection.
2. **Agentic workflow foundation**: inactive state/action contracts for the sourcing engine that will be implemented module by module.

The agentic workflow is behind a feature flag:

```env
AGENTIC_WORKFLOW_ENABLED=false
```

## Current Working Behavior

- Receives WhatsApp webhook messages.
- Deduplicates inbound message IDs.
- Logs inbound/outbound messages.
- Replies to `hi`, `help`, `feedback`, `language`, and `about`.
- Sends WhatsApp buttons/lists when possible, with text fallback.

## Planned Agentic Workflow

Yaar will use Google ADK and Gemini to coordinate:

- message routing
- inquiry extraction
- missing spec collection
- supplier matching
- supplier quote parsing
- buyer quote summary
- recovery and human review

Google ADK proposes actions. Yaar's state machine decides what actions are allowed.

## Stack

- FastAPI
- PostgreSQL
- Redis
- RQ workers
- SQLAlchemy 2 async ORM
- Alembic migrations
- WhatsApp Business Cloud API
- Google ADK
- Gemini / Google GenAI
- Pydantic
- Docker Compose

## Quick Start

```bash
cp .env.example .env
docker compose up --build
docker compose exec api alembic upgrade head
```

API docs run at `http://localhost:8000/docs`.

## Admin Panel

The admin panel is built for the Yaar internal operations team to monitor, correct, and manually operate sourcing workflows (human-in-the-loop).

### How to use:
1. Ensure the services are running: `docker compose up`
2. Open `http://localhost:8000/admin` in your browser.
3. Log in with the configured credentials:
   - **Default Username**: `admin`
   - **Default Password**: `admin123`
   - (These can be overridden in your `.env` via `ADMIN_USERNAME` and `ADMIN_PASSWORD` variables).

### Main Sections:
1. **Dashboard**: Live operational indicators (open inquiries, quotes received today, active suppliers, and average response times).
2. **Inquiries Page**: Filterable table of inquiries. Drill down to view raw WhatsApp text, edit parsed fields, manually select and route suppliers, and dispatch quote summaries.
3. **Suppliers Page**: View and onboard new suppliers. Edit supplier categories, products, and materials catalogs. View histories of routed inquiries (Replied, Declined, No Response) and quotes.
4. **Quotes Page**: Edit pricing and delivery times or ask suppliers for clarification via WhatsApp.
5. **Message Logs**: Live audit trail of all inbound and outbound WhatsApp logs.
6. **Human Review Queue**: Manage inquiries requiring manual intervention. You can rerun AI parsing or edit fields directly to route.


Webhook endpoint:

```text
GET  /api/v1/webhooks/whatsapp
POST /api/v1/webhooks/whatsapp
```

## Tests

```bash
python -m pytest tests
```

## Project Structure

```text
app/
  agentic/             state/action contracts and future ADK runtime
  api/                 FastAPI routes
  core/                settings, logging, database, queues
  models/              SQLAlchemy models and existing schema history
  schemas/             Pydantic shared contracts
  services/            WhatsApp shell services
  workers/             RQ worker tasks
docs/                  architecture and build notes
tests/                 unit tests
```

See `docs/AGENTIC_BUILD_PLAN.md` for the approved step-by-step implementation plan.

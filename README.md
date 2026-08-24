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
- Supabase PostgreSQL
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

The environment contract is explicit:

- `local`: Docker Compose, local PostgreSQL/Redis, no GCP services.
- `staging`: the existing dummy-data Cloud Run deployment, with a staging-only Supabase project, GCP messaging resources, and secrets.
- `production`: a separate Cloud Run service, Supabase project, messaging resources, Meta app configuration, and secrets.

Provision staging resources with `YAAR_ENV=staging sh deploy/setup-gcp.sh`, then deploy with:

```bash
YAAR_ENV=staging \
YAAR_BASE_URL=https://placeholder.example \
sh deploy/deploy.sh
```

For production, use `YAAR_ENV=production`, a separate Supabase project, separate GCP messaging resources, and production-only Meta credentials. Store each Supabase connection string in the environment-scoped Secret Manager secrets before deploying. The placeholder base URL is replaced by the Cloud Build post-deploy step with the actual Cloud Run URL.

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
  api/                 FastAPI routes; admin domains live in api/admin_routes
  core/                settings, logging, database, queues
  models/              SQLAlchemy models and existing schema history
  schemas/             Pydantic shared contracts
  services/            WhatsApp shell services
  workers/             RQ worker tasks
docs/                  architecture and build notes
tests/                 unit tests
```

See `docs/COMPLETE_SYSTEM_FLOW.md` for the complete product and backend flow.
See `docs/ARCHITECTURE.md` for concise module ownership and dependency rules.

# Yaar WhatsApp Sourcing Workflow

Production-oriented FastAPI backend for a WhatsApp-first industrial sourcing workflow.

Yaar is not a marketplace. It coordinates the sourcing behavior buyers and suppliers already use on WhatsApp: one buyer inquiry becomes a routed, tracked, summarized supplier quote workflow.

## What This Service Does

1. Receives buyer and supplier WhatsApp webhooks.
2. Uses AI to extract structured requirements from natural language, images, PDFs, and voice notes.
3. Stores inquiries, GPS location signals, conversations, message logs, and audit events.
4. Matches and ranks suppliers by category, GPS proximity, quality, response speed, and availability.
5. Sends inquiry requests to suppliers through WhatsApp Business Cloud API.
6. Parses supplier replies that arrive back on the Yaar WhatsApp account.
7. Automatically aggregates quotes and sends a buyer-ready comparison from Yaar.
8. Runs retries, quote expiry, duplicate detection, and follow-up workflows asynchronously.

## Stack

- FastAPI
- PostgreSQL
- Redis
- RQ workers
- SQLAlchemy 2.x async ORM
- Alembic migrations
- Gemini API
- WhatsApp Business Cloud API
- Docker Compose
- Local webhook testing with ngrok/cloudflared

## Quick Start

```bash
cp .env.example .env
docker compose up --build
```

API docs run at `http://localhost:8000/docs`.

Webhook endpoint:

```text
GET  /api/v1/webhooks/whatsapp
POST /api/v1/webhooks/whatsapp
```

## Project Structure

```text
app/
  api/                 FastAPI routes
  core/                settings, logging, database, security
  models/              SQLAlchemy database models
  schemas/             Pydantic request/response contracts
  services/            AI, WhatsApp, matching, conversation orchestration
  workers/             Redis queue tasks
  prompts/             AI prompt templates
  admin/               admin dashboard/service helpers
alembic/               migrations
  docs/                  architecture, local testing, ops dashboards, templates
tests/                 unit tests
```

## Important Concepts

- Onboarding tree: first-time WhatsApp contacts are asked if they want to buy/source or supply.
- Buyer: any individual person or business sending a sourcing requirement to Yaar on WhatsApp.
- Inquiry: buyer demand such as "Need M8 stainless steel bolts 500 qty urgent".
- Supplier onboarding: WhatsApp question flow that collects business name, location, categories, materials, and service radius.
- Conversation: per WhatsApp phone number state and role.
- Quote: supplier response parsed into price, stock, ETA, MOQ, confidence.
- Message log: immutable record of inbound/outbound WhatsApp messages.
- Audit log: operational events useful for debugging and compliance.

## Local Development Commands

```bash
docker compose up --build
docker compose exec api alembic upgrade head
docker compose exec api pytest
docker compose exec worker python -m app.workers.runner
```

See [docs/LOCAL_TESTING.md](docs/LOCAL_TESTING.md) for the local WhatsApp webhook test loop.

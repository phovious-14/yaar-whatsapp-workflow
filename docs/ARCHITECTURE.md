# Architecture

## Design Principle

Yaar should feel like a faster WhatsApp sourcing coordinator, not a new marketplace destination. The buyer only talks to the Yaar WhatsApp account, and suppliers also reply to the Yaar WhatsApp account. Yaar sits in the middle, structures the conversation, and automatically forwards quote options back to the buyer.

## Event Flow

```mermaid
flowchart LR
  Buyer["Buyer WhatsApp"] --> Meta["WhatsApp Cloud API"]
  Meta --> Webhook["FastAPI Webhook"]
  Webhook --> Redis["Redis Queues"]
  Redis --> Extract["AI Inquiry Extraction"]
  Extract --> DB["PostgreSQL"]
  DB --> Match["Supplier Matching"]
  Match --> Fanout["Supplier Fanout Worker"]
  Fanout --> Suppliers["Supplier WhatsApp"]
  Suppliers --> YaarWA["Yaar WhatsApp Account"]
  YaarWA --> Meta
  Meta --> Webhook
  Webhook --> QuoteAI["AI Quote Parsing"]
  QuoteAI --> Aggregate["Quote Aggregation"]
  Aggregate --> Buyer
```

## Modules

- `api/routes/webhooks.py`: Meta verification, inbound message acknowledgement, delivery status updates.
- `services/ai_service.py`: inquiry extraction, quote parsing, image parsing, voice transcription.
- `services/matching.py`: deterministic supplier ranking. Later this can combine embeddings and historical acceptance rate.
- `services/workflow.py`: inquiry lifecycle and conversation state.
- `workers/tasks.py`: heavy async work outside webhook request cycle.
- `models/*`: PostgreSQL schema for operational traceability.

## Buyer Model

A buyer can be an individual person, a business, or an unknown first-time WhatsApp contact. No signup is required. A buyer profile is created from phone number and WhatsApp display name, then enriched later only when useful.

## WhatsApp Onboarding Tree

Every new WhatsApp contact starts as `unknown`. Yaar asks one branching question first:

```text
Are you looking to buy/source hardware or supply products?
1. Buy
2. Supply
```

Buyer branch:

```text
buy/source -> ask for sourcing requirement -> ask GPS if location is missing -> AI extraction -> supplier matching
```

Supplier branch:

```text
supply
  -> business/shop name
  -> city or area
  -> shop/warehouse GPS location
  -> product categories
  -> materials handled
  -> delivery/service radius
  -> supplier profile active
```

The onboarding state lives in `conversations.state`; partial answers live in `conversations.memory_json` until the supplier profile is created.

## Inquiry State Machine

```text
received -> needs_clarification -> matching -> routed -> collecting_quotes -> summarized
                                      |             |             |
                                      |             |             -> expired
                                      |             -> expired
                                      -> cancelled
```

## Supplier Ranking Signals

Initial scoring uses:

- category/material/location match
- GPS distance when buyer and supplier locations are available
- verified supplier status
- historical response speed
- fulfillment score
- supplier rating

Next additions:

- embedding similarity between inquiry and supplier catalog
- recent stock memory
- price reliability
- quote win rate
- failed delivery rate

## AI Pipeline

1. Spam and intent screen.
2. Multilingual inquiry extraction.
3. Clarification question if quote-blocking fields are missing.
4. Duplicate key generation.
5. Supplier reply quote extraction.
6. Buyer comparison summary.

For high-risk workflows, keep AI output as suggestions and validate with deterministic rules before sending messages.

## Quote Forwarding Rule

MVP behavior is automatic forwarding. Supplier quotes are parsed by Yaar and sent to the buyer as masked options such as `Option 1`, `Option 2`, not as direct supplier chats. This preserves Yaar as the coordination layer.

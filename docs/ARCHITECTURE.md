# Yaar Backend Architecture

Yaar is a multi-channel sourcing workflow. WhatsApp, mobile, and the admin console
share the same inquiry, supplier-routing, quote, and confirmation rules.

## Runtime Flow

```text
WhatsApp webhook                 Mobile API
       |                             |
       v                             v
message parsing/authentication   JWT actor resolution
       |                             |
       +----------+------------------+
                  v
        inquiry and quote services
                  |
       +----------+-----------+
       |                      |
supplier matching       workflow outbox
       |                      |
       v                      v
PostgreSQL             WhatsApp + Expo push
```

The admin console is an operations client over the same database and services. It
may correct data or trigger an allowed transition, but it must not implement a
second version of the sourcing workflow.

## Package Responsibilities

```text
app/
  agentic/                  AI extraction, matching, and structured outputs
  api/
    admin_routes/           Admin routes split by operations domain
      shared.py             Admin session authentication and audit helper
      credits.py            Credit settings and reporting
      product_specifications.py
                             Managed product schemas and source imports
      whatsapp_routing.py   Test-number routing and staging promotion
    routes/                 Public, mobile, webhook, and compatibility routers
  core/                     Configuration, database, queues, phone normalization
  models/                   SQLAlchemy persistence models only
  schemas/                  Contracts shared across transports
  services/                 Business rules and external-system adapters
  workers/                  Queue entrypoints; delegate business work to services
alembic/                    Ordered database migrations
tests/                      Domain and transport-level regression tests
```

`app/api/routes/admin.py` remains the compatibility aggregator while the older
admin endpoints are split by domain. New admin domains belong in
`app/api/admin_routes/`; do not add another unrelated section to the aggregator.

## Dependency Direction

Use this direction for new code:

```text
route -> service -> model/core
worker -> service -> model/core
```

- Routes validate transport input, call a service, and shape the response.
- Services own transitions, idempotency, matching, and external integrations.
- Models describe persistence and should not import routes or services.
- Workers are delivery adapters, not a second business-logic layer.
- Shared channel behavior belongs in a service so mobile and WhatsApp cannot drift.

## Workflow Ownership

- `workflow_orchestrator.py` is the WhatsApp conversation facade.
- `mobile.py` is the mobile transport facade.
- Inquiry status guards live in `services/inquiry_policy.py`.
- Product questions live in `services/product_specifications.py` and the published
  specification records, not as channel-specific hard-coded lists.
- Supplier catalog capabilities live in `services/supplier_product_offerings.py`.
- Test-number routing lives in `services/whatsapp_routing_registry.py`.
- Staging supplier snapshots and acknowledgements live in
  `services/supplier_promotion.py`.

When behavior must match across mobile and WhatsApp, implement the operation in a
service first, then make both facades call it.

## Environment Boundary

Production and staging have separate databases and Cloud Run services. Production
owns WhatsApp ingress and may forward only explicitly registered test identities to
staging. Releasing a staged supplier uses a previewed snapshot, validates production
conflicts again, copies the complete supplier/place/offering profile, switches the
number to production immediately, and requests staging cleanup.

Product schemas and supplier capabilities have separate release contracts. Admin
publishes and tests a schema in staging, previews its production diff, and explicitly
pushes the checksummed schema to production as a candidate. Candidate schemas do
not serve live traffic until an admin activates them. The checksum excludes
environment-local version numbers, so semantically identical staging and
production schemas compare equal even when their local version counters differ.

Each staged supplier offering records the checksum of the schema used to configure
its capabilities. Supplier promotion never creates, merges, or overwrites a product
schema. Production live schema must already have the exact checksum; otherwise that
supplier product blocks release with an instruction to create or activate the
candidate schema first.

Inbound audit rows are marked processed after the workflow transaction succeeds.
Release readiness considers unresolved failed inbound rows from the supplier's
current staging lifecycle, not historical successful message logs.

Environment transitions must be explicit, audited, and idempotent. Never infer a
promotion from an expired test-number rule.

## Database Changes

- Add schema changes through Alembic.
- Keep model metadata and migration metadata tests in sync.
- Store normalized phone identity in canonical form before lookups.
- Use transactions for multi-record workflow transitions.
- Add indexes for fields used by routing, state queues, and idempotency checks.

## Verification

Run the complete backend suite before deployment:

```powershell
python -m pytest -q
```

For route refactors, also verify that importing `app.main` succeeds and that no
duplicate `(HTTP method, path)` registrations exist.

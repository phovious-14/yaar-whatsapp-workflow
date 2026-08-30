# Yaar Complete Backend System Flow

Last verified against the codebase: 2026-08-24.

This document explains how Yaar works end to end: identity, WhatsApp, mobile,
buyer inquiries, product specifications, supplier matching, quotes, confirmation,
notifications, admin operations, environment routing, storage, security, queues,
and deployment.

## 1. Product Model

Yaar is a sourcing workflow for fasteners and industrial hardware.

```text
Buyer need
-> identify supported product
-> collect every required product specification
-> collect current GPS location
-> buyer reviews request
-> match eligible suppliers
-> collect structured quotes
-> buyer compares quotes
-> buyer confirms one supplier
-> share buyer and supplier contact details
```

WhatsApp and mobile are channels into the same workflow. Neither channel should
have its own definition of inquiry status, product questions, quote eligibility,
or confirmation behavior.

## 2. System Context

```mermaid
flowchart LR
    Buyer[Buyer]
    Supplier[Supplier]
    Admin[Operations admin]
    Meta[Meta WhatsApp Cloud API]
    Mobile[Yaar mobile app]
    AdminUI[Yaar admin app]
    API[FastAPI backend]
    DB[(PostgreSQL / Supabase)]
    PubSub[Google Pub/Sub]
    Tasks[Google Cloud Tasks]
    Expo[Expo Push Service]
    Places[Google Places]
    Gemini[Gemini / ADK]
    Storage[Cloud Storage]
    PayU[PayU]
    Resend[Resend]

    Buyer <-->|messages| Meta
    Supplier <-->|messages| Meta
    Buyer <-->|HTTPS + push| Mobile
    Supplier <-->|HTTPS + push| Mobile
    Admin <-->|HTTPS| AdminUI
    Meta -->|signed webhook| API
    Mobile --> API
    AdminUI --> API
    API <--> DB
    API --> PubSub
    PubSub --> API
    API --> Tasks
    Tasks --> API
    API --> Expo
    API --> Places
    API --> Gemini
    API --> Storage
    API <--> PayU
    API <--> Resend
```

## 3. Runtime Entry Points

The application is created in `app/main.py`.

- Public API prefix: `/api/v1`
- Admin API: `/admin/api/*` without the public prefix
- Email routes: mixed public `/api/v1/*` and admin `/admin/api/*`
- Local API docs: `/docs`
- Managed environments disable OpenAPI and documentation endpoints
- Health: `/health`, `/healthz`
- Readiness with database check: `/readyz`

`app/api/router.py` mounts:

| Router | Prefix | Purpose |
| --- | --- | --- |
| `webhooks` | `/api/v1/webhooks` | Meta WhatsApp ingress |
| `pubsub_handlers` | `/api/v1/pubsub` | Trusted inbound event consumer |
| `cloud_tasks_handlers` | `/api/v1/tasks` | Delayed and asynchronous jobs |
| `payu` | `/api/v1/payu` | Supplier credit checkout |
| `mobile` | `/api/v1/mobile` | Authenticated buyer/supplier app |
| `mobile_auth` | `/api/v1/mobile/auth` | WhatsApp OTP sessions |
| `internal` | `/api/v1/internal` | Production/staging service communication |

## 4. Code Ownership

```text
app/
  agentic/        AI extraction, matching, quote parsing, structured outputs
  api/
    routes/       channel adapters and compatibility routers
    admin_routes/ focused admin domains
  core/           configuration, database, security, phone normalization, queues
  models/         SQLAlchemy persistence models
  schemas/        shared API and interaction contracts
  services/       business rules and external adapters
  workers/        local/RQ asynchronous entry points
  cloud/          GCP Pub/Sub, Cloud Tasks, Storage, Vertex AI, Secret Manager
```

Dependency direction:

```text
route or worker -> service -> model/core
```

Routes should validate input and translate output. Shared workflow behavior must
live in services so WhatsApp and mobile call the same operation.

## 5. Identity and Phone Numbers

### Canonical phone rule

All phone numbers pass through `app/core/phone.py`. The persisted identity is a
canonical country-code-plus-national-number value, without formatting differences
such as spaces or a leading plus sign. Lookups use `phone_lookup_values` during
migration compatibility.

Never create a channel-specific user based on a differently formatted version of
the same phone number.

### User roles

Persisted roles are:

- `unknown`
- `buyer`
- `supplier`
- `both` for legacy compatibility
- `admin`

The current product does not expose a buyer/supplier switcher. Mobile resolves one
login persona:

- An active, approved, admin-created supplier profile logs in as supplier.
- Everyone else logs in as buyer.
- A disabled or unapproved supplier account cannot enter the supplier app.

### Privacy consent

- A new WhatsApp user must accept privacy terms before profile creation or media
  processing.
- A new mobile buyer must explicitly accept privacy terms before OTP verification
  can create the account.
- Consent timestamp, version, and source are stored on `users`.

## 6. Mobile WhatsApp-OTP Flow

```mermaid
sequenceDiagram
    participant App as Mobile app
    participant Auth as Mobile auth API
    participant WA as WhatsApp
    participant DB as Database

    App->>Auth: POST /request-otp with canonicalizable phone
    Auth->>DB: Find existing user and resolve login role
    Auth->>DB: Store hashed OTP + expiry + consent context
    Auth->>WA: Send authentication template
    WA-->>App: Six-digit code
    App->>Auth: POST /verify-otp + code + consent
    Auth->>DB: Verify OTP and create buyer if needed
    Auth-->>App: Access token + refresh token + persona
    App->>Auth: POST /refresh when access token expires
    Auth-->>App: Rotated session
```

Important behavior:

- OTP lifetime defaults to five minutes.
- Resend cooldown defaults to 60 seconds.
- Maximum incorrect attempts defaults to five.
- Managed environments store OTP and refresh records in `system_settings`.
- Refresh tokens are stored hashed and rotate on use.
- Access tokens are HS256 tokens issued by Yaar and default to 15 minutes.
- Logout revokes the refresh token.

## 7. Supplier Onboarding

Suppliers cannot self-register. Operations creates and approves suppliers from the
admin app.

```mermaid
flowchart TD
    A[Admin chooses supplier phone] --> B[Business identity]
    B --> C[Google Maps URL or map selection]
    C --> D[Resolve shop name, address, area, city, pincode, GPS]
    D --> E[Set editable service radius]
    E --> F[Select fastener product families]
    F --> G[Set supplier-specific capabilities]
    G --> H{Save mode}
    H -->|Draft| I[Inactive onboarding draft]
    H -->|Activate| J[Validate phone, GPS, catalog, schemas]
    J --> K[Approved active supplier]
```

Supplier activation requires:

- canonical phone identity
- supplier user role
- shop name
- valid GPS place
- service radius
- selected product offerings
- published specification schemas for selected products
- approved verification metadata

Supplier editable operational flags include `is_active` and
`accepting_leads`. Supplier-facing mobile profile/catalog editing is disabled;
admin operations owns these records.

## 8. Product Specification System

Product questions are database-managed, versioned schemas. They are not duplicated
inside WhatsApp text or mobile screens.

### Schema hierarchy

```text
ProductSpecification
-> ProductSpecificationVersion
-> ordered ProductSpecificationField records
```

Each field defines:

- stable field key
- buyer-facing label and question
- required or optional status
- input type
- units
- allowed options and aliases
- validation and conditional rules
- custom/unknown-answer policy
- whether the buyer or supplier is asked

Every required fastener specification is collected. AI extracts values already
present in the buyer's text; the workflow asks for every required field that
remains missing.

### Admin lifecycle

```mermaid
flowchart LR
    Resource[CSV/text/PDF reference] --> Draft[Draft schema]
    AI[Optional AI-assisted extraction] --> Draft
    Draft --> Preview[Preview questions and validation]
    Preview --> Publish[Published immutable version]
    Publish --> Inquiry[Snapshot copied to new inquiry]
    Publish --> Archive[Archive]
    Archive --> Restore[Restore]
```

Each inquiry stores a schema snapshot and version. Later admin edits therefore do
not silently change an inquiry already in progress.

Supplier product capabilities are stored per supplier and product in
`supplier_product_offerings`. Different suppliers may support different
materials, grades, dimensions, standards, or other schema fields for the same
product.

## 9. Buyer Inquiry Flow

### Shared lifecycle

```mermaid
stateDiagram-v2
    [*] --> draft_inquiry
    draft_inquiry --> missing_specs
    missing_specs --> missing_specs: valid required answer
    missing_specs --> human_review: unsupported or repeatedly invalid
    missing_specs --> ready_to_route: all required specs + GPS
    ready_to_route --> waiting_for_quotes: buyer approves and routes
    waiting_for_quotes --> quote_incomplete: supplier quote needs clarification
    waiting_for_quotes --> quotes_ready: usable quote received
    quote_incomplete --> quotes_ready: quote completed
    quotes_ready --> buyer_reviewing: quote window closes
    quotes_ready --> supplier_selected: buyer confirms
    buyer_reviewing --> supplier_selected: buyer confirms
    waiting_for_quotes --> expired: no quote before expiry
    draft_inquiry --> cancelled
    missing_specs --> cancelled
    ready_to_route --> cancelled
    supplier_selected --> [*]
    closed --> [*]
    cancelled --> [*]
    expired --> [*]
```

Terminal states are:

- `supplier_selected`
- `closed`
- `cancelled`
- `expired`

### WhatsApp buyer flow

1. Production receives and verifies the Meta webhook.
2. The normalized event is logged and queued.
3. The workflow resolves user, consent, role, and conversation.
4. Out-of-scope requests are rejected before an inquiry is routed.
5. The extractor identifies the fastener product and values already supplied.
6. A database schema produces the missing-spec plan.
7. WhatsApp asks one guided question at a time, with lists/buttons where possible.
8. After product specifications are complete, WhatsApp requests the buyer's
   current shared GPS location.
9. Buyer receives a review summary.
10. Buyer chooses Send to Suppliers.
11. The inquiry is locked and routed idempotently.

After three repeated invalid answers for a field, the inquiry enters
`human_review`; suppliers do not receive incomplete or unsafe data.

### Mobile buyer flow

1. App sends the natural-language requirement, urgency, current GPS, and optional
   idempotency key to `POST /api/v1/mobile/inquiries`.
2. Backend performs the same scope classification and specification planning.
3. The app renders `spec_prompt` returned by the backend.
4. Answers go to `/specs/answer`; bulk edits use the inquiry's specifications
   endpoint.
5. The backend recalculates missing fields after every edit.
6. The app can approve only when all required specs and GPS are valid.
7. Approval calls the same routing operation used by WhatsApp.

Typed addresses may be displayed, but supplier matching requires GPS coordinates
for each inquiry.

## 10. Scope and Human Review

Yaar currently accepts fasteners and supported industrial hardware. Scope checks
run before supplier routing.

An inquiry goes to human review when:

- the product cannot be identified safely
- the item is outside the supported catalog
- no published product schema exists
- required values repeatedly fail validation
- AI confidence or routing safety is insufficient
- admin explicitly moves the inquiry for review

Human review is a holding state, not permission to route incomplete data.

## 11. Supplier Matching

```mermaid
flowchart TD
    I[Ready inquiry] --> P[Match product key and offering]
    P --> C[Validate supplier capabilities against requested specs]
    C --> A[Require active user + active approved supplier]
    A --> L[Require accepting_leads is not false]
    L --> G[Load supplier GPS and service radius]
    G --> D[Calculate buyer-to-supplier distance]
    D --> R{Inside supplier radius?}
    R -->|No| X[Exclude]
    R -->|Yes| S[Score and rank]
    S --> M[Select up to configured maximum]
    M --> Route[Create unique inquiry_supplier_route]
```

Matching uses:

- supported catalog product
- supplier-specific capabilities
- active/approved status
- lead preference
- buyer inquiry GPS
- supplier GPS
- supplier-specific service radius
- quality/response signals where available

The unique `(inquiry_id, supplier_id)` constraint prevents duplicate routing.
Default maximum fanout is eight suppliers.

## 12. Supplier Lead and Quote Flow

Route statuses:

- `queued`
- `sent`
- `replied`
- `no_response`
- `declined`
- `failed`
- `expired`

### WhatsApp supplier

1. Supplier receives a structured inquiry with action buttons.
2. We Have starts the guided quote flow.
3. The bot asks for required quote values such as price, availability/stock, unit,
   and delivery time.
4. Supplier reviews the quote.
5. Submission creates or updates the current quote and marks the route replied.
6. Buyer receives an operational WhatsApp update and mobile push if registered.

### Mobile supplier

1. The mobile supplier-leads endpoint returns only routes belonging to the
   signed-in supplier.
2. Lead detail hides buyer private data before confirmation.
3. Quote submission requires a quoteable inquiry and a valid route.
4. Repeated equivalent submissions use the current quote and request fingerprint.
5. Decline is blocked after a quote has been submitted.

Quoteable inquiry states are `waiting_for_quotes`, `quote_incomplete`, and
`quotes_ready`. Terminal inquiries cannot be reopened by a late quote.

## 13. Buyer Quote Confirmation

Mobile and WhatsApp call the same `_confirm_quote_selection` operation.

```mermaid
sequenceDiagram
    participant Buyer
    participant API
    participant DB
    participant Supplier

    Buyer->>API: Confirm quote
    API->>DB: Lock quote + inquiry
    API->>DB: Verify buyer owns inquiry
    API->>DB: Verify state is quotes_ready/buyer_reviewing
    API->>DB: Check selected quote idempotency
    API->>DB: Apply credit rule when enabled
    API->>DB: Set supplier_selected + selected metadata
    API->>DB: Commit outbox and state
    API-->>Supplier: Won notification + buyer contact
    API-->>Buyer: Supplier contact + shop map/address
```

If the same quote is confirmed again, the operation returns the existing result.
If another quote is already confirmed, the backend returns conflict instead of
changing the winner.

Contact details and the supplier Google Maps link are exposed only after
confirmation.

## 14. Inquiry Expiry and Supplier Follow-Up

Routing schedules:

- one follow-up task per supplier route
- one inquiry-expiry task

Supplier follow-up:

- runs only for active inquiry states
- ignores suppliers who replied, declined, became inactive, or stopped accepting
  leads
- verifies a generation token so stale tasks cannot revive old routing attempts
- retries up to the configured limit
- marks the route `no_response` after the final retry

Inquiry expiry:

- locks the inquiry
- expires open supplier routes
- if quotes exist, moves the buyer to `buyer_reviewing`
- if no quote exists, moves the inquiry to `expired`
- notifies buyer and affected suppliers through the outbox and mobile push

Urgent and standard inquiries use separate configured timeout values.

## 15. WhatsApp 24-Hour Window

The WhatsApp customer-service window affects WhatsApp delivery only. It never
blocks the supplier's mobile account or mobile leads.

```mermaid
flowchart LR
    Inbound[Latest inbound WhatsApp message] --> Task[Reminder task]
    Task --> Latest{Still latest activity?}
    Latest -->|No| Reschedule[Schedule against latest message]
    Latest -->|Yes| Age{Near 24 hours?}
    Age -->|No| Skip[Skip]
    Age -->|About 23 hours| Warn[Send reply-HI warning]
    Age -->|Closed| Template[Use approved activity template]
    Warn --> Mobile[Mobile remains active]
    Template --> Mobile
```

The task validates that:

- the triggering message is still the latest inbound activity
- the account is an active, approved supplier
- the supplier is accepting leads
- the reminder has not already been delivered

Outside the session window, arbitrary WhatsApp messages are not sent. The backend
uses the approved activity template when configured.

## 16. Mobile Push Notifications

Push delivery requires:

- notification permission in the app
- a valid Expo push token saved in user profile metadata
- Android FCM V1 credentials and iOS APNs credentials configured in Expo
- an allowed notification category and user preference

Pipeline:

```text
workflow event
-> MobilePushMessage
-> preference / quiet-hour / dedupe checks
-> Cloud Tasks mobile-push-queue or direct Expo call
-> Expo ticket
-> mobile-push-receipt-queue
-> receipt validation
-> invalidate bad device token when necessary
```

Operational events include:

- supplier lead received
- quote received
- quote window closed
- inquiry expired
- supplier lead expired
- supplier selected / won
- support response

Notification preferences include quiet hours, operational frequency, and weekly
digest. Weekly digest is sent only when real activity exists.

## 17. Reorder

Reorder is supported in both channels through
`app/services/inquiry_reorder.py`.

- Only completed or expired requests can be reordered.
- A new draft is created; the original inquiry is unchanged.
- Product/spec values are copied.
- Current GPS is required again because supplier proximity may have changed.
- An idempotency key prevents duplicate drafts.
- The new inquiry starts from the actual remaining step, not blindly from step one.

## 18. Support

Support is app-only.

```text
Mobile user creates request
-> support_requests + first support_message
-> admin sees request
-> admin responds
-> admin support_message stored
-> mobile push sent
-> user may reply
-> admin resolves thread
```

Support statuses are `open`, `in_progress`, `waiting_for_user`, and
`resolved`. Account-deletion requests use the same operations queue with a
specific category.

WhatsApp Help provides workflow guidance; it does not create an app support ticket.

## 19. Credits and PayU

Credits are supplier-side and controlled by the admin setting
`credit_system_enabled`.

- When disabled, credit UI and deductions should be hidden/skipped.
- When enabled, quote-confirmation rules may deduct credits.
- Every purchase, deduction, refund, or admin adjustment creates an immutable
  `supplier_credit_transactions` row.
- PayU checkout creates a pending payment record.
- A verified successful callback credits the supplier idempotently.
- Admin reports expose purchased, spent, revenue, and outstanding balances.

## 20. WhatsApp Ingress and Environment Routing

Meta sends all WhatsApp events to production.

```mermaid
flowchart TD
    Meta[Meta webhook] --> Verify[Verify body size + Meta signature]
    Verify --> Registry[Load production routing registry]
    Registry --> Decision{Phone routing state}
    Decision -->|production| Prod[Publish/process in production]
    Decision -->|staging| Forward[Signed forward to staging webhook]
    Decision -->|quarantined| Quarantine[Log, do not process]
    Forward --> StageGuard[Staging repeats environment guard]
    StageGuard --> Stage[Process in staging DB]
```

Routing registry states:

- `staging`: enabled and unexpired test identity
- `quarantined`: disabled or expired test identity
- `production`: no active staging ownership or explicitly released

The registry caches for 30 seconds and may use a short stale snapshot if the
database is temporarily unavailable. If no usable snapshot exists, routing fails
closed rather than mixing environments.

## 21. Product Schema And Supplier Promotion

Product schemas move before supplier profiles:

```mermaid
sequenceDiagram
    participant Admin as Staging admin
    participant Stage as Staging backend
    participant Prod as Production backend
    participant DB as Production DB

    Admin->>Stage: Publish and test product schema
    Admin->>Stage: Preview production release
    Stage->>Prod: OIDC-authenticated schema snapshot + checksum
    Prod->>DB: Compare fields and supplier impact
    Prod-->>Admin: Diff, blockers, and warnings
    Admin->>Stage: Confirm mobile + WhatsApp tests passed
    Stage->>Prod: Create exact production candidate
    Prod->>DB: Store candidate snapshot + release audit
    Admin->>Stage: Activate candidate after impact review
    Stage->>Prod: Activate exact schema release
    Prod->>DB: Publish immutable live production version
```

The checksum is derived from the semantic schema, excluding local version numbers
and statuses. Production never accepts a tampered snapshot, silently overwrites an
unpublished production draft, or receives schema changes through supplier release.
Production candidate schemas are inert until activation; mobile, WhatsApp, and
matching continue using the current live schema until that activation step.

After the schema release:

```mermaid
sequenceDiagram
    participant Admin as Production admin
    participant Prod as Production backend
    participant Stage as Staging backend
    participant DB as Production DB

    Admin->>Prod: Preview release
    Prod->>Stage: OIDC-authenticated snapshot request
    Stage-->>Prod: User + supplier + place + offerings + schema checksums + revision
    Prod->>DB: Check phone, role, GSTIN, catalog, and exact schema releases
    Prod-->>Admin: Readiness and product-level blockers
    Admin->>Prod: Confirm exact promotion id
    Prod->>Stage: Re-fetch current revision
    Prod->>DB: Copy complete profile and exact-schema capabilities in transaction
    Prod->>DB: Switch routing immediately to production
    Prod->>Stage: Acknowledge promotion
    Stage->>Stage: Disable staging user, supplier, and place
```

There is no seven-day transition period. Release is immediate after confirmation.
If staging cleanup fails, production remains active and the promotion becomes
`cleanup_pending`; admin can retry cleanup without copying the supplier again.

Schema drift blocks only the affected supplier product. Admin can create the
production candidate from the supplier release dialog or Product Specs, activate
that candidate after impact review, and preview the supplier again. Supplier
capabilities are validated only against the activated live checksum; no
staging/production field union or legacy-field merge occurs. Successful historical
WhatsApp messages do not block release; only unresolved failed inbound messages
created during the supplier's current staging lifecycle do.

An expired test-number rule does not automatically create a production supplier.

## 22. Admin Operations

Admin authentication uses:

- signed HTTP-only session cookie
- separate CSRF cookie/header for mutations
- constant-time credential comparison
- login rate limiting
- audit rows for important operations

Admin domains:

| Domain | Main operations |
| --- | --- |
| Dashboard | counts, activity, operational health |
| Inquiries | inspect, correct, route, summarize, close, retry parsing |
| Suppliers | onboard, map, offerings, activate, deactivate, remove test supplier |
| Supplier network | visualize location and service-radius coverage |
| Quotes | inspect, correct, request clarification |
| Messages | inspect inbound/outbound provider state |
| Support | respond, assign, resolve |
| Human review | inspect blocked inquiries |
| Product specs | import, draft, preview, publish, archive, delete unused product |
| Test routing | add/quarantine test identities and promote suppliers |
| Credits | feature setting, transactions, aggregate stats |
| Email campaigns | contacts, draft, test, launch, retry, unsubscribe |

The current admin compatibility router is `app/api/routes/admin.py`. New cohesive
admin domains belong in `app/api/admin_routes/`.

## 23. Data Model

```mermaid
erDiagram
    USER ||--o| BUYER : has
    USER ||--o| SUPPLIER : has
    USER ||--o| CONVERSATION_STATE : owns
    BUYER ||--o{ INQUIRY : creates
    INQUIRY ||--o{ INQUIRY_ATTACHMENT : contains
    INQUIRY ||--o{ INQUIRY_SUPPLIER_ROUTE : fans_out
    SUPPLIER ||--o{ INQUIRY_SUPPLIER_ROUTE : receives
    INQUIRY ||--o{ QUOTE : receives
    SUPPLIER ||--o{ QUOTE : submits
    SUPPLIER ||--o| SUPPLIER_PLACE : located_at
    SUPPLIER ||--o{ SUPPLIER_PRODUCT_OFFERING : offers
    PRODUCT_SPECIFICATION ||--o{ PRODUCT_SPECIFICATION_VERSION : versions
    PRODUCT_SPECIFICATION_VERSION ||--o{ PRODUCT_SPECIFICATION_FIELD : fields
    PRODUCT_SPECIFICATION ||--o{ SUPPLIER_PRODUCT_OFFERING : validates
    USER ||--o{ SUPPORT_REQUEST : opens
    SUPPORT_REQUEST ||--o{ SUPPORT_MESSAGE : contains
    SUPPLIER ||--o{ SUPPLIER_CREDIT_TRANSACTION : owns
    WHATSAPP_ROUTING_RULE ||--o{ SUPPLIER_PROMOTION : controls
```

### Table responsibilities

| Table | Responsibility |
| --- | --- |
| `users` | canonical identity, role, language, consent, active state |
| `buyers` | buyer business/location metadata |
| `suppliers` | supplier identity, scores, status, legacy catalog summary |
| `supplier_places` | exact shop GPS, address, map link, radius |
| `supplier_product_offerings` | per-product supplier capabilities |
| `product_specifications` | current product definition |
| `product_specification_versions` | immutable schema versions |
| `product_specification_fields` | ordered questions and validation |
| `product_specification_resources` | imported external references |
| `inquiries` | buyer request, structure, status, GPS metadata, expiry |
| `inquiry_attachments` | protected product images/files |
| `inquiry_supplier_routes` | fanout and supplier response state |
| `quotes` | current structured supplier offer |
| `conversation_state` | WhatsApp active inquiry and guided step |
| `message_logs` | provider event audit and delivery state |
| `outbound_message_outbox` | deduplicated transactional messages |
| `support_requests` / `support_messages` | app support threads |
| `supplier_credit_transactions` | immutable credit ledger |
| `supplier_payment_transactions` | PayU payment lifecycle |
| `whatsapp_routing_rules` | production-owned test identity registry |
| `supplier_promotions` | revisioned staging-to-production transfer |
| `system_settings` | operational flags and expiring auth records |
| `audit_logs` | admin and workflow audit evidence |

## 24. Outbox, Idempotency, and Concurrency

The outbox couples state changes and outbound messages in one database transaction.

- `dedupe_key` is unique.
- A source operation has a stable `source_message_id`.
- Pending rows can be delivered again after a transient failure.
- Provider message IDs and errors are retained.

Other guards:

- inbound WhatsApp message IDs are unique
- buyer inquiry `client_request_id` is unique per buyer
- supplier route is unique per inquiry/supplier
- payment transaction ID is unique
- supplier promotion is unique per routing rule/source revision
- quote and confirmation handlers use row locks
- terminal-state guards prevent reopening completed inquiries
- stale Cloud Tasks carry generation/retry data and are skipped

## 25. Async Infrastructure

### Pub/Sub

`whatsapp-inbound-events` carries normalized inbound WhatsApp events. The
consumer verifies Google OIDC identity, deduplicates the provider message, checks
the environment owner again, runs the workflow, commits, and delivers outbox rows.

### Cloud Tasks queues

| Queue | Handler |
| --- | --- |
| `supplier-followup-queue` | `/tasks/supplier-followup` |
| `inquiry-expiry-queue` | `/tasks/inquiry-expiry` |
| `whatsapp-window-queue` | `/tasks/whatsapp-window-reminder` |
| `mobile-push-queue` | `/tasks/mobile-push-delivery` |
| `mobile-push-receipt-queue` | `/tasks/mobile-push-receipt` |
| `email-campaign-queue` | email batch delivery |

Task handlers require Google OIDC from an allowed service account.

Local development may use direct execution/RQ rather than managed GCP services.

## 26. Attachments and Media

- Mobile buyers can upload JPEG, PNG, or WebP product images.
- Content signatures are checked; MIME type alone is not trusted.
- File size is limited.
- Objects are stored behind protected access.
- Only the owning buyer or a supplier routed to that inquiry may download.
- WhatsApp image OCR and audio transcription occur only after consent.

## 27. Email and Waitlist

Public email features:

- join waitlist
- waitlist count
- unsubscribe page and mutation
- Resend webhook

Admin email features:

- contacts
- campaign create/update
- test send
- launch
- retry failed campaign/batch

Campaign delivery requires the feature flag and Resend credentials. Unsubscribe
links are signed.

## 28. Security Boundaries

- Meta webhook bodies require `X-Hub-Signature-256`.
- Request bodies have configured size limits.
- Cloud Tasks, Pub/Sub, and cross-environment internal APIs require Google OIDC.
- Mobile APIs require a valid Yaar access token.
- Admin mutations require signed session plus CSRF.
- Managed deployments hide OpenAPI.
- Trusted host middleware limits host headers.
- Responses include no-store, frame, MIME-sniffing, referrer, and permissions
  security headers.
- PII logging is disabled unless explicitly configured.
- Secrets belong in Secret Manager or deployment environment, never source control.

## 29. Environment Configuration Groups

Do not duplicate literal environment values in feature code. Use
`app/core/config.py`.

| Group | Examples |
| --- | --- |
| Runtime | app environment, API prefix, logging |
| Database | async/sync URLs, pool size, overflow, timeout |
| Admin | username, password, cookie secret, rate limits |
| Mobile auth | token secret, token TTLs, OTP template and limits |
| WhatsApp | access token, app secret, phone ID, business ID, templates |
| AI | provider, Gemini key/model, agent flag |
| Matching | supplier limit, urgent/normal timeouts |
| GCP | project, region, service URLs, service accounts |
| Queues | Pub/Sub topic and Cloud Tasks queue names |
| Expo | Expo access token and platform credentials |
| Places/storage | Google Places key, Cloud Storage bucket |
| Payments | PayU key/salt and sandbox flag |
| Email | Resend key/webhook, sender, reply-to, public base URL |
| Privacy | policy URL and version |

## 30. API Catalog

### System and local documentation

- `GET /`
- `GET /health`
- `GET /healthz`
- `GET /readyz`
- `GET /openapi.json` in local development
- `GET /docs` in local development
- `GET /docs/oauth2-redirect` in local development
- `GET /redoc` in local development

### Mobile authentication

- `POST /api/v1/mobile/auth/request-otp`
- `POST /api/v1/mobile/auth/verify-otp`
- `POST /api/v1/mobile/auth/refresh`
- `POST /api/v1/mobile/auth/logout`

### Mobile profile, work, support

- `GET /api/v1/mobile/me`
- `PATCH /api/v1/mobile/me`
- `POST /api/v1/mobile/me/push/test`
- `GET /api/v1/mobile/work`
- `POST /api/v1/mobile/support-requests`
- `GET /api/v1/mobile/support-requests`
- `POST /api/v1/mobile/support-requests/{id}/reply`
- `POST /api/v1/mobile/account/deletion-request`
- `POST /api/v1/mobile/events`

### Mobile buyer and supplier workflow

- `GET /api/v1/mobile/buyer/requests`
- `GET /api/v1/mobile/buyer/requests/{inquiry_id}`
- `GET /api/v1/mobile/buyer/weekly-digest`
- `GET /api/v1/mobile/supplier/leads`
- `GET /api/v1/mobile/supplier/leads/{route_id}`
- `POST /api/v1/mobile/inquiries`
- `GET /api/v1/mobile/inquiries/{inquiry_id}`
- `POST /api/v1/mobile/inquiries/{inquiry_id}/reorder`
- `POST /api/v1/mobile/inquiries/{inquiry_id}/specs/answer`
- `PATCH /api/v1/mobile/inquiries/{inquiry_id}/specs`
- `POST /api/v1/mobile/inquiries/{inquiry_id}/approve`
- `POST /api/v1/mobile/inquiries/{inquiry_id}/attachments`
- `GET /api/v1/mobile/attachments/{attachment_id}/content`
- `POST /api/v1/mobile/inquiries/{inquiry_id}/quote`
- `POST /api/v1/mobile/quotes/{quote_id}/confirm`
- `POST /api/v1/mobile/routes/{route_id}/decline`

### Webhook and asynchronous APIs

- `GET /api/v1/webhooks/whatsapp`
- `POST /api/v1/webhooks/whatsapp`
- `POST /api/v1/pubsub/inbound-message`
- `POST /api/v1/tasks/whatsapp-window-reminder`
- `POST /api/v1/tasks/mobile-push-receipt`
- `POST /api/v1/tasks/mobile-push-delivery`
- `POST /api/v1/tasks/mobile-weekly-digest`
- `POST /api/v1/tasks/supplier-followup`
- `POST /api/v1/tasks/inquiry-expiry`
- `POST /api/v1/tasks/email-recipient`

### Internal environment APIs

- `GET /api/v1/internal/whatsapp-testers`
- `POST /api/v1/internal/staging-identities/lookup`
- `GET /api/v1/internal/supplier-promotion-snapshots/{phone}`
- `POST /api/v1/internal/supplier-promotion-snapshots/{supplier_id}/promoted`

### Payments and email

- `GET /api/v1/payu/checkout`
- `POST /api/v1/payu/callback`
- `POST /api/v1/waitlist/join`
- `GET /api/v1/waitlist/count`
- `GET /api/v1/email/unsubscribe`
- `POST /api/v1/email/unsubscribe`
- `POST /api/v1/email/resend-webhook`

### Admin authentication and dashboard

- `POST /admin/api/login`
- `POST /admin/api/logout`
- `GET /admin/api/check-auth`
- `GET /admin/api/dashboard`

### Admin inquiry operations

- `GET /admin/api/inquiries`
- `GET /admin/api/inquiries/{id}`
- `POST /admin/api/inquiries/{id}/update-fields`
- `POST /admin/api/inquiries/{id}/approve-feedback-spec`
- `POST /admin/api/inquiries/{id}/route-suppliers`
- `POST /admin/api/inquiries/{id}/send-summary`
- `POST /admin/api/inquiries/{id}/close`
- `POST /admin/api/inquiries/{id}/retry-parsing`

### Admin buyers, suppliers, and places

- `GET /admin/api/buyers`
- `POST /admin/api/buyers/{id}/activate`
- `POST /admin/api/buyers/{id}/deactivate`
- `GET /admin/api/suppliers`
- `GET /admin/api/suppliers/{id}`
- `POST /admin/api/suppliers/create`
- `POST /admin/api/suppliers/{id}/update`
- `PUT /admin/api/suppliers/{id}/offerings`
- `POST /admin/api/suppliers/{id}/activate`
- `POST /admin/api/suppliers/{id}/deactivate`
- `POST /admin/api/suppliers/{id}/approve`
- `DELETE /admin/api/suppliers/{id}`
- `GET /admin/api/supplier-network`
- `GET /admin/api/supplier-onboarding/options`
- `POST /admin/api/places/resolve-google-maps`

### Admin quotes, messages, and support

- `GET /admin/api/quotes`
- `POST /admin/api/quotes/{id}/update`
- `POST /admin/api/quotes/{id}/ask-clarification`
- `GET /admin/api/messages`
- `GET /admin/api/support-requests`
- `POST /admin/api/support-requests/{id}/respond`
- `POST /admin/api/support-requests/{id}/resolve`
- `GET /admin/api/human-review`

### Admin product specifications

- `GET /admin/api/product-specifications/import-template`
- `POST /admin/api/product-specifications/seed-fasteners`
- `POST /admin/api/product-specifications/resources`
- `POST /admin/api/product-specifications/resources/{id}/import`
- `POST /admin/api/product-specifications/resources/{id}/generate-draft`
- `GET /admin/api/product-specifications`
- `POST /admin/api/product-specifications`
- `GET /admin/api/product-specifications/{id}`
- `PUT /admin/api/product-specifications/{id}/draft`
- `POST /admin/api/product-specifications/{id}/preview`
- `POST /admin/api/product-specifications/{id}/publish`
- `POST /admin/api/product-specifications/{id}/production/preview`
- `POST /admin/api/product-specifications/{id}/production/push` creates a production candidate
- `POST /admin/api/product-specifications/{id}/production/activate` activates the candidate as live
- `POST /admin/api/product-specifications/{id}/archive`
- `POST /admin/api/product-specifications/{id}/restore`
- `DELETE /admin/api/product-specifications/{id}`

### Admin test routing and identity promotion

The production routing registry is a transport allowlist, not a supplier
directory. Production resolves every active test number against staging in one
batch lookup and labels it `supplier`, `buyer`, `both`, `registered`, or
`unregistered`. Only a number with a real staging supplier profile can open the
supplier-release flow. Tester labels never grant supplier status.

Production actions are based on the staging identity, not the routing label:

- A supplier uses the supplier promotion flow. The tested supplier profile,
  service place, product offerings, and capabilities are copied only after all
  schema and active-work checks pass.
- A buyer uses the buyer promotion flow. Only phone, buyer role, name, language,
  consent record, business, industry, and saved location are copied. Inquiries,
  quotes, messages, workflow state, and notification tokens stay in staging.
- A registered identity without a buyer/supplier profile, or an unregistered test
  number, uses **End test**. This changes routing to production but creates no
  production user; the normal production onboarding flow runs on the next message
  or login.
- A mixed buyer/supplier identity is blocked for manual role resolution.
- Expiry and quarantine never promote an identity automatically.
- A released test can be returned to staging through an explicit rollback preview
  and confirmation. The route receives a new 30-day staging window. Promoted
  suppliers or buyers are paused in production and reactivated in staging only
  when no active production requests or pending messages remain. Production
  records and audit history are retained. Tester-only rollback changes routing
  without modifying production profile data.

- `GET /admin/api/settings/whatsapp-routing`
- `POST /admin/api/settings/whatsapp-routing/numbers`
- `POST /admin/api/settings/whatsapp-routing/bulk`
- `PATCH /admin/api/settings/whatsapp-routing/numbers/{id}`
- `DELETE /admin/api/settings/whatsapp-routing/numbers/{id}`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/release/preview`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/release/schemas`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/release/schemas/activate`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/release/confirm`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/release/cleanup`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/release/buyer/preview`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/release/buyer/confirm`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/release/identity`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/rollback/preview`
- `POST /admin/api/settings/whatsapp-routing/numbers/{id}/rollback/confirm`
- `POST /admin/api/settings/whatsapp-routing/check`

Cross-environment schema delivery uses OIDC-protected internal endpoints:

- `POST /api/v1/internal/product-schema-releases/preview`
- `POST /api/v1/internal/product-schema-releases/apply` stores a production candidate
- `POST /api/v1/internal/product-schema-releases/activate` publishes the candidate live
- `GET /api/v1/internal/buyer-promotion-snapshots/{phone}` reads a revisioned buyer profile
- `POST /api/v1/internal/buyer-promotion-snapshots/{buyer_id}/promoted` retires the staging buyer after production commits
- `GET /api/v1/internal/test-identity-rollbacks/{phone}` previews the staging identity to restore
- `POST /api/v1/internal/test-identity-rollbacks/{phone}` reactivates the revision-checked staging identity

### Admin credits and email

- `GET /admin/api/settings/credit-system`
- `POST /admin/api/settings/credit-system`
- `GET /admin/api/credits/transactions`
- `GET /admin/api/credits/stats`
- `GET /admin/api/email/contacts`
- `GET /admin/api/email/campaigns`
- `POST /admin/api/email/campaigns`
- `PUT /admin/api/email/campaigns/{id}`
- `POST /admin/api/email/campaigns/{id}/test`
- `POST /admin/api/email/campaigns/{id}/launch`
- `POST /admin/api/email/campaigns/{id}/retry`

## 31. Deployment Flow

```mermaid
flowchart LR
    Commit[Git commit] --> Test[Cloud Build test step]
    Test --> Image[Build immutable container]
    Image --> Push[Push Artifact Registry image]
    Push --> Migration[Run Alembic migration job]
    Migration -->|success| Deploy[Deploy Cloud Run revision]
    Migration -->|failure| Stop[Do not update service]
    Deploy --> Health[Health/readiness checks]
```

- Staging deploys from its configured branch trigger.
- Production promotion should use the verified commit/image.
- Database migrations run before traffic moves to the new revision.
- Never point staging and production at the same database.
- Mobile backend URL changes require an OTA update only when compatible with the
  installed native runtime; native dependency or credential changes require a new
  store build.

## 32. Verification Checklist

Before backend deployment:

1. `python -m compileall -q app`
2. `python -m pytest -q`
3. `git diff --check`
4. Confirm Alembic has one head.
5. Import `app.main` successfully.
6. Confirm no duplicate `(HTTP method, path)` route registrations.
7. Test one buyer and one supplier in the intended environment.
8. Verify GPS-based matching.
9. Verify quote submission and idempotent confirmation.
10. Verify outbox delivery, Expo ticket, and receipt.
11. Verify WhatsApp test-number ownership before using staging.
12. Check `/readyz` after deployment.

## 33. Where to Change Behavior

| Need | Primary location |
| --- | --- |
| Inquiry status guard | `app/services/inquiry_policy.py` |
| Buyer/supplier UI state labels | `app/services/workflow_states.py` |
| Product questions | product-spec tables + `product_specifications.py` |
| Supported fastener catalog | `app/services/fastener_catalog.py` |
| Supplier capabilities | `app/services/supplier_product_offerings.py` |
| GPS/place/radius | `app/services/supplier_places.py` |
| Reorder | `app/services/inquiry_reorder.py` |
| WhatsApp conversation | `app/services/workflow_orchestrator.py` |
| Mobile transport | `app/api/routes/mobile.py` |
| Quote confirmation | shared orchestrator confirmation operation |
| Push | `app/services/mobile_push.py` |
| 24-hour window | `app/services/whatsapp_window.py` + task handler |
| Test-number routing | `app/services/whatsapp_routing_registry.py` |
| Supplier promotion | `app/services/supplier_promotion.py` |
| Admin authentication | `app/api/admin_routes/shared.py` |
| Cloud queues | `app/cloud/cloud_tasks_service.py` |
| Environment values | `app/core/config.py` |

## 34. Refactoring Rule

`workflow_orchestrator.py` and `mobile.py` are currently large channel facades.
Do not add duplicate business rules to them. When changing a behavior used by both
channels:

1. extract or update a service operation
2. add domain tests around the operation
3. call it from WhatsApp
4. call it from mobile
5. verify both produce the same persisted state

That rule is the main defense against channel-state mismatch.

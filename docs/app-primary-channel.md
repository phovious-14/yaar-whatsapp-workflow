# App-Primary Channel Architecture

## Product rule

The Yaar mobile app is the system of interaction for sourcing work. WhatsApp is
limited to identity, consent, short operational alerts, and links that return the
user to the app. It must not host a parallel RFQ, specification, quote, or contact
sharing workflow.

## Channel ownership

| Event | Mobile app | Push/in-app inbox | WhatsApp |
| --- | --- | --- | --- |
| Login OTP | Starts login | Not used | Delivers OTP template |
| Privacy consent | Records consent | Shows current policy state | May collect initial consent |
| Buyer creates RFQ | Full workflow | Persists progress updates | No conversation |
| Supplier receives lead | Full requirement and actions | Lead alert with route link | One concise app link |
| Supplier quote reminder | Quote action | Push plus durable inbox item | No reminder |
| Buyer receives quote | Comparison and acceptance | Quote alert with inquiry link | One concise app link |
| Buyer accepts quote | Contact and map details | Supplier acceptance alert | One concise app link, no contact data |
| Request expires | History and next action | Closure alert | No closure conversation |

## Deep-link contract

- Buyer request: `/buyer/request/{inquiry_id}`
- Supplier lead: `/supplier/lead/{route_id}`
- Buyer home: `/buyer`
- Supplier home: `/supplier`
- Support: `/support`

`MOBILE_APP_BASE_URL` is prepended to these paths for WhatsApp CTA links. The
mobile notification service stores the same path in every in-app notification and
Expo push payload. The website at that origin must serve Android App Links and iOS
Universal Links association files and provide an install/sign-in fallback.

## Delivery and idempotency

1. Business state is committed independently of either delivery channel.
2. Every operational mobile event gets an `event_key`.
3. The event is persisted in `in_app_notifications` before Expo delivery.
4. Missing or invalid Expo tokens leave an `in_app_only` item instead of losing the event.
5. WhatsApp outbox rows retain their own dedupe key and delivery retries.
6. App-primary deployments do not schedule 24-hour WhatsApp window reminders.

## Deployment controls

Cloud Run receives:

```text
APP_PRIMARY_CHANNEL=true
MOBILE_APP_BASE_URL=https://www.yaar.buzz
```

The local/test default remains `false` so the legacy WhatsApp workflow can be
regression-tested during the transition. Turning the flag off restores the legacy
WhatsApp interactions without changing stored RFQs or quotes.

## Required domain setup

Before relying on verified HTTPS app links, publish:

- `https://www.yaar.buzz/.well-known/assetlinks.json` for `com.yaar.mobile`
- `https://www.yaar.buzz/.well-known/apple-app-site-association` for the iOS app ID
- Equivalent files on `https://yaar.buzz` if both hosts remain in `app.config.js`

Until those files are live, CTA links must have a web fallback that explains how
to open or install Yaar. Do not use a route that returns a generic 404.

## Operating metrics

Track these per environment and user role:

- WhatsApp delivered messages per RFQ
- WhatsApp cost per routed RFQ
- Push ticket and receipt success rate
- Percentage of events delivered as `in_app_only`
- Alert-to-app-open conversion
- Quote response time after app alert
- Duplicate event-key rejection count

An app-primary RFQ should normally create at most one WhatsApp alert per recipient
at each major handoff: new supplier lead, new buyer quote, and accepted supplier
quote. Follow-ups and closure updates belong to push plus the in-app inbox.

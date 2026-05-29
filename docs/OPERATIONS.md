# Operations

## Dashboards

Build the admin dashboard around speed and coordination:

- live inbound inquiries
- inquiries needing clarification
- routed inquiries waiting for quotes
- supplier response leaderboard
- supplier location coverage
- failed WhatsApp deliveries
- quote expiry queue
- supplier open request queue
- ambiguous supplier replies needing request-code clarification
- AI parse confidence review queue
- duplicate/spam review queue

## Metrics

- time to first supplier fanout
- time to first quote
- time to buyer comparison
- inquiries with GPS location
- average buyer-to-supplier distance
- supplier response rate
- quote parse confidence
- delivery failure rate
- inquiry clarification rate
- duplicate inquiry rate
- ambiguous supplier reply rate
- supplier open requests per supplier
- buyer repeat rate
- supplier win rate

## Automation Workflows

- Retry failed supplier delivery up to `SUPPLIER_DELIVERY_MAX_RETRIES`.
- Follow up with non-responsive suppliers after 20 minutes for urgent inquiries.
- Expire quotes after `QUOTE_EXPIRY_MINUTES`.
- Escalate low-confidence quote parsing to human review.
- Ask buyer for missing spec only when it blocks routing.
- Auto-summarize once two valid quotes arrive or when expiry time is reached.
- Automatically forward structured supplier quote options to buyers from the Yaar WhatsApp account.
- Keep supplier identity masked in buyer messages until Yaar decides to reveal or connect parties.
- Send lightweight progress updates instead of fake loading animations: inquiry received, routing started, routed to N suppliers, quote received.

## Admin Tools

- supplier category editor
- supplier verification and score overrides
- inquiry timeline viewer
- message replay/debugger
- AI extraction correction tool
- quote correction tool
- blocklist and spam controls
- template manager

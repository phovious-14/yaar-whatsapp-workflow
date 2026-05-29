# WhatsApp Message Templates

## First Contact

```text
Welcome to Yaar. What do you want to do?

[Buy / Source]
[Supply]
```

## Supplier Onboarding

```text
Great. I will onboard you as a Yaar supplier. What is your business/shop name?
```

```text
Which city or area do you supply from?
```

```text
Please share your shop/warehouse GPS location. Yaar uses this only to match nearby inquiries faster, not for delivery.
```

```text
What categories do you supply? Example: bolts, screws, nuts, washers, MS sheets, fabrication material.
```

```text
Which materials do you handle? Example: stainless steel, mild steel, brass, aluminium. Reply 'all' if broad.
```

```text
What delivery/service radius in km? Reply 0 for pickup only.
```

## Buyer Clarification

```text
Need one detail to route this correctly: {{clarification_question}}
```

## Buyer Location Request

```text
Please share your location so Yaar can match nearby suppliers faster. We do not use it for delivery.
```

## Supplier Inquiry

```text
Yaar sourcing request
Item: {{product_type}}
Spec: {{specification}}
Material: {{material}}
Qty: {{quantity}} {{unit}}
Location: {{location}}
Urgency: {{urgency}}

Reply with price, stock, ETA, and MOQ.
```

Suppliers reply to the Yaar WhatsApp account. They do not message the buyer directly.

## Supplier Follow-Up

```text
Reminder from Yaar: can you quote this request?
{{short_inquiry}}

Reply with price, stock, ETA, and MOQ.
```

## Buyer Comparison

```text
Yaar quote update for {{item}}
Cheapest option: {{cheapest_price}}
Fastest: {{fastest_eta}}

{{quote_table}}

Reply with the option number you want to continue with.
```

## Buyer No Response Yet

```text
We are still waiting for supplier replies. Yaar will follow up and send the comparison as soon as quotes arrive.
```

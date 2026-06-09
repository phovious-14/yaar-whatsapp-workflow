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
Got it for #YQ-AB12CD. Please share your location so Yaar can match nearby suppliers faster. We do not use it for delivery.
```

## Buyer Progress Updates

```text
Got it for #YQ-AB12CD. Checking matching suppliers now.
```

```text
Sent #YQ-AB12CD to 6 matching suppliers. I will share quotes here as they come in.
```

```text
I could not find matching suppliers for #YQ-AB12CD yet. Yaar will keep this inquiry open while we improve the match.
```

## Supplier Quote Acknowledgement

```text
Quote received for #YQ-AB12CD.
```

## Supplier Inquiry

Free-form supplier inquiry, used when the supplier has messaged Yaar within the last 24 hours:

```text
Yaar Request #{{short_code}}
Item: {{product_type}}
Spec: {{specification}}
Material: {{material}}
Qty: {{quantity}} {{unit}}
Location: {{location}}
Urgency: {{urgency}}

Reply with price, stock, ETA, and MOQ using #{{short_code}}.
```

Suppliers reply to the Yaar WhatsApp account. They do not message the buyer directly.

## Supplier Inquiry Template

Approved Meta template required when the supplier's 24-hour service window is closed.

Template name:

```text
yaar_supplier_inquiry
```

Language:

```text
en_US
```

Category:

```text
Utility
```

Body:

```text
New Yaar sourcing request #{{1}}

Item: {{2}}
Spec: {{3}}
Qty: {{4}}
Location: {{5}}

Reply here with price, stock, ETA, and MOQ.
```

Parameter order used by code:

```text
{{1}} short_code
{{2}} product_type
{{3}} specification
{{4}} quantity + unit
{{5}} location
```

Environment variables:

```env
SUPPLIER_INQUIRY_TEMPLATE_NAME=yaar_supplier_inquiry
SUPPLIER_INQUIRY_TEMPLATE_LANGUAGE=en_US
```

## Ambiguous Supplier Reply

```text
Which Yaar request is this quote for?

#YQ-AB12CD: M8 SS bolts qty 500
#YQ-BC23DE: MS sheets qty 20

Please reply with the request code and quote, e.g. #YQ-AB12CD 5.80/pc ready today.
```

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

# API Summary

## System

- `GET /healthz`

## WhatsApp

- `GET /api/v1/webhooks/whatsapp`: Meta webhook verification.
- `POST /api/v1/webhooks/whatsapp`: inbound WhatsApp messages and status updates.

## Inquiries

- `GET /api/v1/inquiries`
- `GET /api/v1/inquiries/{inquiry_id}`

## Suppliers

- `POST /api/v1/suppliers`
- `GET /api/v1/suppliers`

## Admin

- `GET /api/v1/admin/metrics`

## Mobile Auth

- `POST /api/v1/mobile/auth/request-otp`: send a WhatsApp OTP to a phone number.
- `POST /api/v1/mobile/auth/verify-otp`: verify OTP, create buyer account when needed, and issue access/refresh tokens.
- `POST /api/v1/mobile/auth/refresh`: rotate refresh token and issue a fresh mobile session.
- `POST /api/v1/mobile/auth/logout`: revoke a refresh token.

## Mobile App

- `GET /api/v1/mobile/me`: return the current buyer/supplier profile.
- `PATCH /api/v1/mobile/me`: update profile fields, push token, and notification preferences.
- `GET /api/v1/mobile/work`: return buyer and supplier work queues for the signed-in user.
- `GET /api/v1/mobile/buyer/requests`: list buyer requests.
- `GET /api/v1/mobile/buyer/requests/{inquiry_id}`: buyer request detail with quotes.
- `GET /api/v1/mobile/buyer/weekly-digest`: return weekly buyer sourcing digest.
- `GET /api/v1/mobile/supplier/leads`: list supplier leads.
- `GET /api/v1/mobile/supplier/leads/{route_id}`: supplier lead detail with current quote.
- `POST /api/v1/mobile/inquiries`: create a buyer inquiry from the app.
- `GET /api/v1/mobile/inquiries/{inquiry_id}`: get an inquiry for the owning buyer or routed supplier.
- `POST /api/v1/mobile/inquiries/{inquiry_id}/reorder`: copy a previous inquiry into a new draft.
- `POST /api/v1/mobile/inquiries/{inquiry_id}/specs/answer`: answer the current missing-spec prompt.
- `PATCH /api/v1/mobile/inquiries/{inquiry_id}/specs`: bulk edit inquiry specs.
- `POST /api/v1/mobile/inquiries/{inquiry_id}/approve`: approve a ready inquiry and route it to suppliers.
- `POST /api/v1/mobile/inquiries/{inquiry_id}/attachments`: upload a protected JPEG, PNG, or WebP product photo.
- `GET /api/v1/mobile/attachments/{attachment_id}/content`: download an attachment as the owning buyer or a routed supplier.
- `POST /api/v1/mobile/inquiries/{inquiry_id}/quote`: supplier submits or updates a quote.
- `POST /api/v1/mobile/quotes/{quote_id}/confirm`: buyer confirms a supplier quote.
- `POST /api/v1/mobile/routes/{route_id}/decline`: supplier declines a routed lead.
- `POST /api/v1/mobile/support-requests`: create an in-app support request.
- `GET /api/v1/mobile/support-requests`: list in-app support threads.
- `POST /api/v1/mobile/support-requests/{request_id}/reply`: reply to an open support thread.
- `POST /api/v1/mobile/events`: capture an authenticated mobile product event.

## Mobile Follow-Ups

- Extend protected attachments to invoices, datasheets, and quote PDFs.
- Consider short-lived signed download URLs if direct object delivery is needed at larger scale.
- Add unread counters for buyer quotes and supplier leads.

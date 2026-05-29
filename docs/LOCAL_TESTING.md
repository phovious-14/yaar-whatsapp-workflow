# Local Testing Guide

This project is currently optimized for local WhatsApp workflow testing.

## Start Services

```bash
cp .env.example .env
docker compose up --build
```

## Run Database Migrations

```bash
docker compose exec api alembic upgrade head
```

## Run Tests

```bash
python -m pytest tests
```

## Local WhatsApp Webhook Testing

Meta requires a public HTTPS webhook URL. For local testing, expose the FastAPI service with a tunnel:

```bash
ngrok http 8000
```

Use the generated HTTPS URL as:

```text
https://YOUR-NGROK-URL/api/v1/webhooks/whatsapp
```

Set the same verify token in Meta and `.env`:

```env
WHATSAPP_VERIFY_TOKEN=replace-me
```

## Local Test Loop

1. Start Docker Compose.
2. Run migrations.
3. Start ngrok.
4. Configure Meta webhook callback URL.
5. Send a WhatsApp message to the Yaar test number.
6. Watch API and worker logs.


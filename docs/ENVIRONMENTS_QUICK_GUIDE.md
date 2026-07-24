# Yaar Environment Quick Guide

## Environments

| Environment | Backend | Database | Meta credentials |
| --- | --- | --- | --- |
| Local | Docker Compose | Local PostgreSQL | Local/test values from `.env` |
| Staging | `yaar-backend-staging` | Staging Supabase project | Same Meta credentials as production |
| Production | `yaar-backend-production` | Production Supabase project | Same Meta credentials as staging |

## Staging

Backend URL:

```text
https://yaar-backend-staging-a6jdmepbia-el.a.run.app
```

Webhook endpoints:

```text
GET  https://yaar-backend-staging-a6jdmepbia-el.a.run.app/api/v1/webhooks/whatsapp
POST https://yaar-backend-staging-a6jdmepbia-el.a.run.app/api/v1/webhooks/whatsapp
```

Admin app configuration:

```env
NEXT_PUBLIC_APP_ENV=staging
NEXT_PUBLIC_API_URL=https://yaar-backend-staging-a6jdmepbia-el.a.run.app
```

Unified admin panel:

```text
https://yaar-admin-a6jdmepbia-el.a.run.app
```

Use the environment switch in the admin sidebar to route the panel to staging or production.

## Staging deployment

Push backend changes to the `master` branch. The `deploy-staging-from-master` Cloud Build trigger deploys `yaar-backend-staging` automatically.

## Production

Before deploying production, add the production Supabase URLs. Do not reuse staging database credentials:

```powershell
$prodAsyncUrl = "postgresql+asyncpg://..."
$prodSyncUrl = "postgresql://..."
$prodAsyncUrl | gcloud.cmd secrets versions add production-DATABASE_URL --data-file=-
$prodSyncUrl | gcloud.cmd secrets versions add production-SYNC_DATABASE_URL --data-file=-
```

Then deploy:

```powershell
gcloud.cmd builds submit `
  --project=yaar-498914 `
  --config=cloudbuild.yaml `
  --substitutions=_REGION=asia-south1,_ENV=production,_SERVICE=yaar-backend-production,_BASE_URL=,_SECRET_PREFIX=production-
```

After deployment, get the production URL:

```powershell
gcloud.cmd run services describe yaar-backend-production `
  --region=asia-south1 `
  --format="value(status.url)"
```

## Meta webhook setup

Because Meta is shared, configure the same WhatsApp app and phone number against one environment at a time during testing. The callback URL and verify token must match the environment currently being tested. Do not point the same Meta webhook at staging and production simultaneously unless a deliberate routing strategy is added.

For staging, use:

```text
https://yaar-backend-staging-a6jdmepbia-el.a.run.app/api/v1/webhooks/whatsapp
```

The verify token is stored in `staging-WHATSAPP_VERIFY_TOKEN` and `production-WHATSAPP_VERIFY_TOKEN`.

Reserved staging test numbers:

```text
919974628189
916355236068
919276818825
```

These are registered in `STAGING_TEST_NUMBERS`. The current backend does not yet contain the shared webhook gateway, so this allowlist is configuration only until Meta points to a router that forwards these senders to staging and defaults all other senders to production.

## Admin app

Run locally:

```powershell
npm run dev
```

Use the admin credentials stored in the backend environment's `ADMIN_USERNAME` and `ADMIN_PASSWORD` secrets. The frontend must only contain `NEXT_PUBLIC_API_URL`; it must not contain admin credentials.

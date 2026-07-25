# Yaar Environment Quick Guide

## Environments

| Environment | Backend | Database | Deployment |
| --- | --- | --- | --- |
| Local | Local application processes | `yaar` Supabase | Manual |
| Staging | `yaar-backend-staging` | `yaar` Supabase | Automatic from `master` |
| Production | `yaar-backend` | `yaar-whatsapp` Supabase | Manual promotion |

Staging and production share the Meta WhatsApp app and credentials. They do not
share databases, queues, Pub/Sub topics, Cloud Run identities, or application
secrets.

## Service URLs

```text
Staging:   https://yaar-backend-staging-1760994582.asia-south1.run.app
Production: https://yaar-backend-1760994582.asia-south1.run.app
```

Health checks:

```text
GET /health
GET /readyz
```

## WhatsApp Routing

Meta sends every webhook to the production callback:

```text
https://yaar-backend-1760994582.asia-south1.run.app/api/v1/webhooks/whatsapp
```

The production ingress verifies the Meta signature once. Messages from these
normalized phone numbers are forwarded to staging; every other sender stays in
production:

```text
919974628189
916355236068
919276818825
```

The staging and production Pub/Sub consumers repeat the environment check before
running a workflow. This prevents a routing or publishing mistake from writing a
staging sender to production. Sending `env` in WhatsApp returns the environment
that processed the message.

## Deployments

Push backend changes to `master` to trigger `deploy-staging-from-master`. Verify
staging before promoting the same commit to production:

```bash
YAAR_ENV=production \
YAAR_BASE_URL=https://yaar-backend-1760994582.asia-south1.run.app \
YAAR_STAGING_WEBHOOK_URL=https://yaar-backend-staging-1760994582.asia-south1.run.app \
sh deploy/deploy.sh
```

The deployment builds an immutable image, runs the Alembic migration job, and
only updates Cloud Run after migrations succeed.

## Admin App

There is one hosted `yaar-admin` application. Its server-side deployment
configuration must contain:

```env
BACKEND_STAGING_URL=https://yaar-backend-staging-1760994582.asia-south1.run.app
BACKEND_PRODUCTION_URL=https://yaar-backend-1760994582.asia-south1.run.app
```

Use the sidebar environment toggle. Switching environment clears the current
admin session, then requires login with that environment's credentials. Backend
URLs and credentials must remain server-side.

Retrieve an admin password when needed:

```bash
gcloud secrets versions access latest --secret=staging-ADMIN_PASSWORD
gcloud secrets versions access latest --secret=production-ADMIN_PASSWORD
```

See `deploy/README.md` for setup, verification, rollback, and troubleshooting.

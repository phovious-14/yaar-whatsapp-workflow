# Yaar Environments

## Traffic and data

| Environment | Branch/deploy | Cloud Run | Supabase |
| --- | --- | --- | --- |
| Local | Local Docker | `localhost` | `yaar` development project |
| Staging | Automatic on `master` | `yaar-backend-staging` | `azjoyyfnrqwbbryppjcv` |
| Production | Manual promotion from verified commit | `yaar-backend` | `fggzhfvuryeoozzgrjaw` |

Meta sends every webhook to production. Production forwards only the configured
staging phone numbers to staging before publishing. Production also rejects
those numbers if a stale or manually published event reaches its Pub/Sub topic.

Send `env` on WhatsApp to see the environment that processed the message.

## Deploy

Authenticate and select the project:

```bash
gcloud auth login
gcloud config set project yaar-498914
```

Provision or reconcile an environment:

```bash
YAAR_ENV=staging YAAR_BASE_URL=https://yaar-backend-staging-1760994582.asia-south1.run.app sh deploy/setup-gcp.sh
YAAR_ENV=production YAAR_BASE_URL=https://yaar-backend-1760994582.asia-south1.run.app sh deploy/setup-gcp.sh
```

`master` deploys staging automatically. Promote a staging-verified commit to
`main`, then deploy production:

```bash
YAAR_ENV=production \
YAAR_BASE_URL=https://yaar-backend-1760994582.asia-south1.run.app \
YAAR_STAGING_WEBHOOK_URL=https://yaar-backend-staging-1760994582.asia-south1.run.app \
sh deploy/deploy.sh
```

The pipeline builds an immutable image, runs the Alembic migration as a Cloud
Run Job, and deploys only if migration succeeds.

## Verify

```bash
curl -fsS https://yaar-backend-staging-1760994582.asia-south1.run.app/health
curl -fsS https://yaar-backend-staging-1760994582.asia-south1.run.app/readyz
curl -fsS https://yaar-backend-1760994582.asia-south1.run.app/health
curl -fsS https://yaar-backend-1760994582.asia-south1.run.app/readyz
```

The existing admin app has one Production/Staging switch. Switching clears the
current session and returns to login. Retrieve the environment-specific admin
password from Secret Manager:

```bash
gcloud secrets versions access latest --secret=staging-ADMIN_PASSWORD
gcloud secrets versions access latest --secret=production-ADMIN_PASSWORD
```

## Rollback

Cloud Run retains prior revisions. Route traffic back only after checking that
the database migration is backward compatible:

```bash
gcloud run revisions list --service=yaar-backend --region=asia-south1
gcloud run services update-traffic yaar-backend --region=asia-south1 --to-revisions=REVISION=100
```

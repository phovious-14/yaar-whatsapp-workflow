# Yaar Google Cloud Production MVP Deployment

This guide deploys the Python FastAPI backend for Yaar as a production-ready MVP on Google Cloud.

> Database note: Yaar uses Supabase PostgreSQL. The Cloud SQL commands and Cloud SQL socket examples later in this historical document are obsolete. Use the current `cloudbuild.yaml`, `deploy/setup-gcp.sh`, and environment templates; inject Supabase `DATABASE_URL` and `SYNC_DATABASE_URL` through the environment-scoped Secret Manager secrets.

## Agentic Complexity

Yes. The prototype uses a multi-step agentic workflow behind `AGENTIC_WORKFLOW_ENABLED`.

The agent orchestrates these skills/tools:

- message routing: classify WhatsApp input as greeting, buyer inquiry, supplier quote, help, feedback, or cancel
- inquiry extraction: parse product, size, material, quantity, urgency, and location
- missing-spec planning: ask one product-specific question at a time
- supplier matching: rank suppliers by category, product, material, location, MOQ, and reliability
- quote parsing: extract supplier price, stock, ETA, MOQ, no-stock, or rejection
- buyer quote summary: produce cheapest/fastest/available option comparison
- recovery policy: decide expiry, follow-up, retry, or human-review actions

The model does not directly execute side effects. Yaar validates every proposed action through a state machine, typed Pydantic tool contract, idempotency layer, and worker/tool execution path.

## Architecture

```text
WhatsApp Business Cloud API
  -> Cloud Run FastAPI webhook /api/v1/webhooks/whatsapp
  -> Pub/Sub whatsapp-inbound-events
  -> workflow processor on Cloud Run
  -> Supabase PostgreSQL for users, suppliers, inquiries, quotes, logs
  -> Memorystore Redis for cache, idempotency locks, rate limits, sessions
  -> Cloud Tasks supplier-followup-queue and inquiry-expiry-queue
  -> Vertex AI Gemini for parsing, matching assistance, quote parsing, summaries
  -> WhatsApp Business Cloud API outbound messages

Cloud Storage stores future images, PDFs, BOMs, voice files, and product photos.
Cloud Logging and Cloud Monitoring track webhook, worker, AI, Pub/Sub, and Cloud Tasks failures.
Secret Manager stores production credentials and connection strings.
```

## Recommended Cloud Folder Structure

```text
app/
  cloud/
    pubsub_service.py
    cloud_tasks_service.py
    secret_manager.py
    vertex_ai_service.py
    storage_service.py
  agentic/
  api/
  core/
  models/
  workers/
docs/
  GCP_DEPLOYMENT.md
cloudbuild.yaml
Dockerfile
```

## Variables

Replace these before running commands:

```powershell
$PROJECT_ID="your-gcp-project-id"
$REGION="asia-south1"
$SERVICE="yaar-backend"
$REPOSITORY="yaar"
$SQL_INSTANCE="yaar-postgres"
$DB_NAME="yaar_whatsapp"
$DB_USER="yaar"
$DB_PASSWORD="replace-with-strong-password"
$REDIS_INSTANCE="yaar-redis"
$RUNTIME_SA="yaar-runtime@$PROJECT_ID.iam.gserviceaccount.com"
$TASKS_SA="yaar-tasks@$PROJECT_ID.iam.gserviceaccount.com"
$BUCKET="$PROJECT_ID-yaar-media"
```

## Enable APIs

```powershell
gcloud config set project $PROJECT_ID

gcloud services enable `
  run.googleapis.com `
  cloudbuild.googleapis.com `
  artifactregistry.googleapis.com `
  sqladmin.googleapis.com `
  redis.googleapis.com `
  pubsub.googleapis.com `
  cloudtasks.googleapis.com `
  secretmanager.googleapis.com `
  aiplatform.googleapis.com `
  logging.googleapis.com `
  monitoring.googleapis.com `
  storage.googleapis.com
```

## Service Accounts

```powershell
gcloud iam service-accounts create yaar-runtime `
  --display-name="Yaar Cloud Run runtime"

gcloud iam service-accounts create yaar-tasks `
  --display-name="Yaar Cloud Tasks caller"
```

Runtime IAM:

```powershell
gcloud projects add-iam-policy-binding $PROJECT_ID `
  --member="serviceAccount:$RUNTIME_SA" `
  --role="roles/cloudsql.client"

gcloud projects add-iam-policy-binding $PROJECT_ID `
  --member="serviceAccount:$RUNTIME_SA" `
  --role="roles/secretmanager.secretAccessor"

gcloud projects add-iam-policy-binding $PROJECT_ID `
  --member="serviceAccount:$RUNTIME_SA" `
  --role="roles/pubsub.publisher"

gcloud projects add-iam-policy-binding $PROJECT_ID `
  --member="serviceAccount:$RUNTIME_SA" `
  --role="roles/pubsub.subscriber"

gcloud projects add-iam-policy-binding $PROJECT_ID `
  --member="serviceAccount:$RUNTIME_SA" `
  --role="roles/cloudtasks.enqueuer"

gcloud projects add-iam-policy-binding $PROJECT_ID `
  --member="serviceAccount:$RUNTIME_SA" `
  --role="roles/aiplatform.user"

gcloud projects add-iam-policy-binding $PROJECT_ID `
  --member="serviceAccount:$RUNTIME_SA" `
  --role="roles/storage.objectUser"
```

Allow Cloud Tasks to call Cloud Run:

```powershell
gcloud run services add-iam-policy-binding $SERVICE `
  --region=$REGION `
  --member="serviceAccount:$TASKS_SA" `
  --role="roles/run.invoker"
```

## Artifact Registry

```powershell
gcloud artifacts repositories create $REPOSITORY `
  --repository-format=docker `
  --location=$REGION `
  --description="Yaar backend images"
```

## Cloud SQL PostgreSQL

Public IP MVP:

```powershell
gcloud sql instances create $SQL_INSTANCE `
  --database-version=POSTGRES_16 `
  --tier=db-f1-micro `
  --region=$REGION `
  --storage-type=SSD `
  --storage-size=20GB `
  --availability-type=zonal

gcloud sql databases create $DB_NAME --instance=$SQL_INSTANCE

gcloud sql users create $DB_USER `
  --instance=$SQL_INSTANCE `
  --password=$DB_PASSWORD
```

Production hardening later: use private IP, Serverless VPC Access, backups, PITR, larger tier, and restricted authorized networks.

Cloud Run connects through Cloud SQL connector using:

```text
postgresql+asyncpg://DB_USER:DB_PASSWORD@/DB_NAME?host=/cloudsql/PROJECT_ID:REGION:SQL_INSTANCE
```

Sync Alembic URL:

```text
postgresql://DB_USER:DB_PASSWORD@/DB_NAME?host=/cloudsql/PROJECT_ID:REGION:SQL_INSTANCE
```

## Memorystore Redis

```powershell
gcloud redis instances create $REDIS_INSTANCE `
  --size=1 `
  --region=$REGION `
  --redis-version=redis_7_0
```

Get Redis host:

```powershell
gcloud redis instances describe $REDIS_INSTANCE `
  --region=$REGION `
  --format="value(host,port)"
```

For Cloud Run access to Memorystore, configure Serverless VPC Access and deploy Cloud Run with `--vpc-connector`.

## Pub/Sub Topics

```powershell
gcloud pubsub topics create whatsapp-inbound-events
gcloud pubsub topics create agent-workflow-events
gcloud pubsub topics create supplier-reply-events
```

Subscriptions for workers:

```powershell
gcloud pubsub subscriptions create whatsapp-inbound-events-sub `
  --topic=whatsapp-inbound-events `
  --ack-deadline=30

gcloud pubsub subscriptions create agent-workflow-events-sub `
  --topic=agent-workflow-events `
  --ack-deadline=60

gcloud pubsub subscriptions create supplier-reply-events-sub `
  --topic=supplier-reply-events `
  --ack-deadline=60
```

## Cloud Tasks Queues

```powershell
gcloud tasks queues create supplier-followup-queue `
  --location=$REGION `
  --max-dispatches-per-second=5 `
  --max-concurrent-dispatches=20 `
  --max-attempts=5

gcloud tasks queues create inquiry-expiry-queue `
  --location=$REGION `
  --max-dispatches-per-second=5 `
  --max-concurrent-dispatches=20 `
  --max-attempts=5
```

Use cases:

- supplier follow-up after 10 minutes
- backup supplier routing after 15 minutes
- inquiry expiry after 30 minutes

## Secret Manager

Create secrets:

```powershell
gcloud secrets create WHATSAPP_ACCESS_TOKEN --replication-policy=automatic
gcloud secrets create WHATSAPP_VERIFY_TOKEN --replication-policy=automatic
gcloud secrets create WHATSAPP_PHONE_NUMBER_ID --replication-policy=automatic
gcloud secrets create DATABASE_URL --replication-policy=automatic
gcloud secrets create SYNC_DATABASE_URL --replication-policy=automatic
gcloud secrets create REDIS_URL --replication-policy=automatic
gcloud secrets create GEMINI_API_KEY --replication-policy=automatic
```

Add values:

```powershell
printf "your-meta-token" | gcloud secrets versions add WHATSAPP_ACCESS_TOKEN --data-file=-
printf "your-verify-token" | gcloud secrets versions add WHATSAPP_VERIFY_TOKEN --data-file=-
printf "your-phone-number-id" | gcloud secrets versions add WHATSAPP_PHONE_NUMBER_ID --data-file=-
printf "postgresql+asyncpg://..." | gcloud secrets versions add DATABASE_URL --data-file=-
printf "postgresql://..." | gcloud secrets versions add SYNC_DATABASE_URL --data-file=-
printf "redis://REDIS_HOST:6379/0" | gcloud secrets versions add REDIS_URL --data-file=-
printf "your-gemini-api-key" | gcloud secrets versions add GEMINI_API_KEY --data-file=-
```

If using Vertex AI only, you can omit `GEMINI_API_KEY` and set `USE_VERTEX_AI=true`.

## Cloud Storage

```powershell
gcloud storage buckets create gs://$BUCKET `
  --location=$REGION `
  --uniform-bucket-level-access
```

Use this bucket for future WhatsApp media: images, PDFs, BOMs, voice notes, product photos.

## Cloud Run Deploy

Build image:

```powershell
gcloud builds submit `
  --tag "$REGION-docker.pkg.dev/$PROJECT_ID/$REPOSITORY/$SERVICE:manual"
```

Deploy:

```powershell
gcloud run deploy $SERVICE `
  --image="$REGION-docker.pkg.dev/$PROJECT_ID/$REPOSITORY/$SERVICE:manual" `
  --region=$REGION `
  --platform=managed `
  --allow-unauthenticated `
  --service-account=$RUNTIME_SA `
  --add-cloudsql-instances="$PROJECT_ID:$REGION:$SQL_INSTANCE" `
  --set-env-vars="APP_ENV=production,GCP_PROJECT_ID=$PROJECT_ID,GCP_REGION=$REGION,CLOUD_RUN_SERVICE_NAME=$SERVICE,USE_PUBSUB=true,USE_CLOUD_TASKS=true,USE_VERTEX_AI=true,PUBSUB_WHATSAPP_INBOUND_TOPIC=whatsapp-inbound-events,PUBSUB_AGENT_WORKFLOW_TOPIC=agent-workflow-events,PUBSUB_SUPPLIER_REPLY_TOPIC=supplier-reply-events,SUPPLIER_FOLLOWUP_QUEUE=supplier-followup-queue,INQUIRY_EXPIRY_QUEUE=inquiry-expiry-queue,CLOUD_STORAGE_BUCKET=$BUCKET,VERTEX_AI_LOCATION=$REGION" `
  --update-secrets="WHATSAPP_ACCESS_TOKEN=WHATSAPP_ACCESS_TOKEN:latest,WHATSAPP_VERIFY_TOKEN=WHATSAPP_VERIFY_TOKEN:latest,WHATSAPP_PHONE_NUMBER_ID=WHATSAPP_PHONE_NUMBER_ID:latest,DATABASE_URL=DATABASE_URL:latest,SYNC_DATABASE_URL=SYNC_DATABASE_URL:latest,REDIS_URL=REDIS_URL:latest,GEMINI_API_KEY=GEMINI_API_KEY:latest"
```

Get service URL:

```powershell
gcloud run services describe $SERVICE `
  --region=$REGION `
  --format="value(status.url)"
```

WhatsApp webhook callback:

```text
https://YOUR_CLOUD_RUN_URL/api/v1/webhooks/whatsapp
```

Health check:

```text
https://YOUR_CLOUD_RUN_URL/healthz
```

## Alembic Migrations

Recommended MVP approach: run migrations as a one-off Cloud Run Job or temporary Cloud Build step.

One-off local command against Cloud SQL proxy:

```powershell
alembic upgrade head
python -m app.data.seed_loader
```

Cloud Run Job pattern:

```powershell
gcloud run jobs create yaar-migrate `
  --image="$REGION-docker.pkg.dev/$PROJECT_ID/$REPOSITORY/$SERVICE:manual" `
  --region=$REGION `
  --service-account=$RUNTIME_SA `
  --add-cloudsql-instances="$PROJECT_ID:$REGION:$SQL_INSTANCE" `
  --update-secrets="DATABASE_URL=DATABASE_URL:latest,SYNC_DATABASE_URL=SYNC_DATABASE_URL:latest" `
  --command=alembic `
  --args=upgrade,head

gcloud run jobs execute yaar-migrate --region=$REGION --wait
```

## Example Production Environment

```text
APP_ENV=production
APP_NAME=Yaar WhatsApp Workflow
API_V1_PREFIX=/api/v1
LOG_LEVEL=INFO

DATABASE_URL=postgresql+asyncpg://...
SYNC_DATABASE_URL=postgresql://...
REDIS_URL=redis://...

WHATSAPP_VERIFY_TOKEN=secret
WHATSAPP_ACCESS_TOKEN=secret
WHATSAPP_PHONE_NUMBER_ID=secret
WHATSAPP_BUSINESS_ACCOUNT_ID=...
WHATSAPP_API_VERSION=v20.0

AGENTIC_WORKFLOW_ENABLED=false
LLM_PROVIDER=gemini
USE_VERTEX_AI=true
GEMINI_MODEL=gemini-2.5-flash
VERTEX_AI_LOCATION=asia-south1

GCP_PROJECT_ID=your-project
GCP_REGION=asia-south1
CLOUD_RUN_SERVICE_NAME=yaar-backend
CLOUD_RUN_BASE_URL=https://...
USE_PUBSUB=true
USE_CLOUD_TASKS=true
CLOUD_STORAGE_BUCKET=your-project-yaar-media
```

## Monitoring

Track these in Cloud Logging and Monitoring:

- webhook request count and latency
- webhook 4xx and 5xx rate
- Pub/Sub publish and subscription failures
- workflow processing errors
- Gemini/Vertex AI latency and failure rate
- supplier routing failures
- Cloud Tasks dispatch failures
- outbound WhatsApp failures
- duplicate webhook/message rate
- quote parsing confidence and missing-field rate

Useful log filters:

```text
resource.type="cloud_run_revision"
severity>=ERROR
```

```text
jsonPayload.event="pubsub_publish_failed"
```

```text
jsonPayload.event="gemini_generate_failed"
```

## Local Development Fallback

Keep local `.env` values:

```text
APP_ENV=local
USE_PUBSUB=false
USE_CLOUD_TASKS=false
USE_VERTEX_AI=false
DATABASE_URL=postgresql+asyncpg://yaar:yaar@postgres:5432/yaar_whatsapp
REDIS_URL=redis://redis:6379/0
```

Local behavior:

- Pub/Sub wrapper calls optional local handler directly.
- Cloud Tasks wrapper returns mock task payloads.
- Secret Manager wrapper returns provided defaults.
- Storage wrapper no-ops unless a bucket is configured.
- Gemini wrapper uses `GEMINI_API_KEY` unless `USE_VERTEX_AI=true`.

Run locally:

```powershell
docker compose up --build
docker compose exec api alembic upgrade head
docker compose exec api python -m app.data.seed_loader
```

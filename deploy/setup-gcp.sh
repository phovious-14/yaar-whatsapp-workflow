#!/bin/bash
set -euo pipefail

PROJECT_ID="${YAAR_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
ENVIRONMENT="${YAAR_ENV:-staging}"
REGION="${YAAR_REGION:-asia-south1}"
if [ "$ENVIRONMENT" = "production" ]; then
  DEFAULT_SERVICE="yaar-backend"
else
  DEFAULT_SERVICE="yaar-backend-staging"
fi
SERVICE="${YAAR_SERVICE:-${DEFAULT_SERVICE}}"
BASE_URL="${YAAR_BASE_URL:-}"
SA_NAME="yaar-${ENVIRONMENT}-runtime"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
DEPLOY_SA_NAME="yaar-cloudbuild-deployer"
DEPLOY_SA_EMAIL="${DEPLOY_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

if [ "$ENVIRONMENT" != "staging" ] && [ "$ENVIRONMENT" != "production" ]; then
  echo "Error: YAAR_ENV must be staging or production."
  exit 1
fi
if [ -z "$PROJECT_ID" ]; then
  echo "Error: no GCP project configured."
  exit 1
fi

gcloud config set project "$PROJECT_ID"
gcloud services enable \
  run.googleapis.com \
  pubsub.googleapis.com \
  cloudtasks.googleapis.com \
  cloudscheduler.googleapis.com \
  secretmanager.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  aiplatform.googleapis.com \
  logging.googleapis.com \
  monitoring.googleapis.com

if ! gcloud iam service-accounts describe "$SA_EMAIL" >/dev/null 2>&1; then
  gcloud iam service-accounts create "$SA_NAME" \
    --description="Yaar ${ENVIRONMENT} Cloud Run runtime" \
    --display-name="Yaar ${ENVIRONMENT} Runtime"
fi
if ! gcloud iam service-accounts describe "$DEPLOY_SA_EMAIL" >/dev/null 2>&1; then
  gcloud iam service-accounts create "$DEPLOY_SA_NAME" \
    --description="Build and deploy Yaar Cloud Run revisions" \
    --display-name="Yaar Cloud Build Deployer"
fi

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/aiplatform.user" >/dev/null
gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/iam.serviceAccountUser" >/dev/null

gcloud artifacts repositories describe yaar --location="$REGION" >/dev/null 2>&1 ||
  gcloud artifacts repositories create yaar \
    --repository-format=docker \
    --location="$REGION" \
    --description="Yaar container images"

TOPICS=(
  "${ENVIRONMENT}-whatsapp-inbound-events"
  "${ENVIRONMENT}-whatsapp-agent-workflow-events"
  "${ENVIRONMENT}-whatsapp-supplier-reply-events"
)
for topic in "${TOPICS[@]}"; do
  gcloud pubsub topics describe "$topic" >/dev/null 2>&1 ||
    gcloud pubsub topics create "$topic"
  gcloud pubsub topics add-iam-policy-binding "$topic" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/pubsub.publisher" >/dev/null
done

QUEUES=(
  "${ENVIRONMENT}-supplier-followup-queue"
  "${ENVIRONMENT}-inquiry-expiry-queue"
  "${ENVIRONMENT}-whatsapp-window-queue"
  "${ENVIRONMENT}-mobile-push-receipt-queue"
  "${ENVIRONMENT}-mobile-push-queue"
  "${ENVIRONMENT}-email-campaign-queue"
)
for queue in "${QUEUES[@]}"; do
  gcloud tasks queues describe "$queue" --location="$REGION" >/dev/null 2>&1 ||
    gcloud tasks queues create "$queue" --location="$REGION"
  gcloud tasks queues add-iam-policy-binding "$queue" \
    --location="$REGION" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/cloudtasks.enqueuer" >/dev/null
done

SECRETS=(
  WHATSAPP_ACCESS_TOKEN
  WHATSAPP_VERIFY_TOKEN
  WHATSAPP_APP_SECRET
  WHATSAPP_PHONE_NUMBER_ID
  DATABASE_URL
  SYNC_DATABASE_URL
  MOBILE_AUTH_SECRET
  ADMIN_USERNAME
  ADMIN_PASSWORD
  SECRET_KEY
  GEMINI_API_KEY
  GOOGLE_PLACES_API_KEY
  SARVAM_API_KEY
  RESEND_API_KEY
  RESEND_WEBHOOK_SECRET
  EMAIL_UNSUBSCRIBE_SECRET
)
for suffix in "${SECRETS[@]}"; do
  secret="${ENVIRONMENT}-${suffix}"
  gcloud secrets describe "$secret" >/dev/null 2>&1 ||
    gcloud secrets create "$secret" --replication-policy=automatic
  gcloud secrets add-iam-policy-binding "$secret" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/secretmanager.secretAccessor" >/dev/null
done

PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
for role in roles/cloudbuild.builds.builder roles/run.admin roles/logging.logWriter; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${DEPLOY_SA_EMAIL}" \
    --role="$role" >/dev/null
done
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${DEPLOY_SA_EMAIL}" \
  --role="roles/serviceusage.serviceUsageConsumer" >/dev/null
gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
  --member="serviceAccount:${DEPLOY_SA_EMAIL}" \
  --role="roles/iam.serviceAccountUser" >/dev/null

PUBSUB_AGENT="service-${PROJECT_NUMBER}@gcp-sa-pubsub.iam.gserviceaccount.com"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${PUBSUB_AGENT}" \
  --role="roles/iam.serviceAccountTokenCreator" >/dev/null

DLQ_TOPIC="${ENVIRONMENT}-whatsapp-inbound-dead-letter"
gcloud pubsub topics describe "$DLQ_TOPIC" >/dev/null 2>&1 ||
  gcloud pubsub topics create "$DLQ_TOPIC"
gcloud pubsub topics add-iam-policy-binding "$DLQ_TOPIC" \
  --member="serviceAccount:${PUBSUB_AGENT}" \
  --role="roles/pubsub.publisher" >/dev/null
DLQ_SUBSCRIPTION="${ENVIRONMENT}-whatsapp-inbound-dead-letter-retention"
gcloud pubsub subscriptions describe "$DLQ_SUBSCRIPTION" >/dev/null 2>&1 ||
  gcloud pubsub subscriptions create "$DLQ_SUBSCRIPTION" \
    --topic="$DLQ_TOPIC" \
    --message-retention-duration=7d \
    --expiration-period=never

if [ -z "$BASE_URL" ]; then
  BASE_URL="$(gcloud run services describe "$SERVICE" \
    --region="$REGION" \
    --format='value(status.url)' 2>/dev/null || true)"
fi
if [ -n "$BASE_URL" ]; then
  DIGEST_JOB="${ENVIRONMENT}-mobile-weekly-digest"
  if gcloud scheduler jobs describe "$DIGEST_JOB" --location="$REGION" >/dev/null 2>&1; then
    gcloud scheduler jobs update http "$DIGEST_JOB" \
      --location="$REGION" \
      --schedule="0 10 * * 1" \
      --time-zone="Asia/Kolkata" \
      --uri="${BASE_URL}/api/v1/tasks/mobile-weekly-digest" \
      --http-method=POST \
      --oidc-service-account-email="$SA_EMAIL" \
      --oidc-token-audience="$BASE_URL"
  else
    gcloud scheduler jobs create http "$DIGEST_JOB" \
      --location="$REGION" \
      --schedule="0 10 * * 1" \
      --time-zone="Asia/Kolkata" \
      --uri="${BASE_URL}/api/v1/tasks/mobile-weekly-digest" \
      --http-method=POST \
      --oidc-service-account-email="$SA_EMAIL" \
      --oidc-token-audience="$BASE_URL"
  fi

  SUBSCRIPTION="${ENVIRONMENT}-whatsapp-inbound-push"
  if ! gcloud pubsub subscriptions describe "$SUBSCRIPTION" >/dev/null 2>&1; then
    gcloud pubsub subscriptions create "$SUBSCRIPTION" \
      --topic="${ENVIRONMENT}-whatsapp-inbound-events" \
      --push-endpoint="${BASE_URL}/api/v1/pubsub/inbound-message" \
      --push-auth-service-account="$SA_EMAIL" \
      --push-auth-token-audience="$BASE_URL" \
      --dead-letter-topic="$DLQ_TOPIC" \
      --max-delivery-attempts=10 \
      --ack-deadline=60 \
      --min-retry-delay=10s \
      --max-retry-delay=600s
  else
    gcloud pubsub subscriptions update "$SUBSCRIPTION" \
      --push-endpoint="${BASE_URL}/api/v1/pubsub/inbound-message" \
      --push-auth-service-account="$SA_EMAIL" \
      --push-auth-token-audience="$BASE_URL" \
      --dead-letter-topic="$DLQ_TOPIC" \
      --max-delivery-attempts=10 \
      --min-retry-delay=10s \
      --max-retry-delay=600s
  fi
  gcloud pubsub subscriptions add-iam-policy-binding "$SUBSCRIPTION" \
    --member="serviceAccount:${PUBSUB_AGENT}" \
    --role="roles/pubsub.subscriber" >/dev/null
else
  echo "Skipping push subscription: set YAAR_BASE_URL after the first deploy."
fi

echo "Provisioned ${ENVIRONMENT} with runtime identity ${SA_EMAIL}."
echo "Populate secret versions, then run deploy/deploy.sh."

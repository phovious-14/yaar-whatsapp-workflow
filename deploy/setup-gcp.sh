#!/bin/bash
set -e

# ==============================================================================
# Google Cloud Platform Provisioning Script for Yaar (Cost-Optimized)
# ==============================================================================

# ── Variables ──
PROJECT_ID=$(gcloud config get-value project 2>/dev/null || echo "yaar-498914")
REGION="asia-south1"
SERVICE="yaar-backend"
SA_NAME="yaar-runtime"
SQL_INSTANCE="yaar-postgres"
DB_NAME="yaar_whatsapp"
DB_USER="yaar"

SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

echo "Initializing GCP setup for project ${PROJECT_ID}..."

# 1. Set default project
gcloud config set project "${PROJECT_ID}"

# 2. Enable Required APIs
echo "Enabling GCP APIs..."
gcloud services enable \
  run.googleapis.com \
  sqladmin.googleapis.com \
  pubsub.googleapis.com \
  cloudtasks.googleapis.com \
  secretmanager.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  aiplatform.googleapis.com

# 3. Create Service Account for Cloud Run Runtime
echo "Creating runtime service account..."
if ! gcloud iam service-accounts describe "${SA_EMAIL}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${SA_NAME}" \
    --description="Runtime service account for Yaar Cloud Run backend" \
    --display-name="Yaar Runtime Service Account"
else
  echo "Service account ${SA_EMAIL} already exists."
fi

# 4. Grant IAM Roles to Service Account
echo "Granting roles to service account..."
ROLES=(
  "roles/cloudsql.client"
  "roles/pubsub.publisher"
  "roles/pubsub.subscriber"
  "roles/cloudtasks.enqueuer"
  "roles/secretmanager.secretAccessor"
  "roles/aiplatform.user"
)

for role in "${ROLES[@]}"; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="${role}" >/dev/null
done

# 5. Create Artifact Registry Repository for Docker images
echo "Creating Artifact Registry..."
gcloud artifacts repositories create yaar \
  --repository-format=docker \
  --location="${REGION}" \
  --description="Yaar container images" \
  --quiet || true

# 6. Create Cloud SQL Instance (Cheapest Tier, db-f1-micro, SSD)
echo "Creating Cloud SQL PostgreSQL instance (db-f1-micro)..."
gcloud sql instances create "${SQL_INSTANCE}" \
  --database-version=POSTGRES_16 \
  --tier=db-f1-micro \
  --region="${REGION}" \
  --storage-size=10GB \
  --storage-type=SSD \
  --no-backup \
  --quiet || true

echo "Configuring database user..."
gcloud sql users create "${DB_USER}" --instance="${SQL_INSTANCE}" \
  --password="CHANGE_ME_TO_A_SECURE_PASSWORD" || true

echo "Creating database..."
gcloud sql databases create "${DB_NAME}" --instance="${SQL_INSTANCE}" || true

# 7. Create Pub/Sub Inbound Messages Topic
echo "Creating Pub/Sub Topics..."
gcloud pubsub topics create whatsapp-inbound-events || true

# 8. Create Cloud Tasks Queues
echo "Creating Cloud Tasks Queues..."
gcloud tasks queues create supplier-followup-queue --location="${REGION}" || true
gcloud tasks queues create inquiry-expiry-queue --location="${REGION}" || true

# 9. Create Secrets in Secret Manager
echo "Creating Secret placeholders in Secret Manager..."
SECRETS=(
  "WHATSAPP_ACCESS_TOKEN"
  "WHATSAPP_VERIFY_TOKEN"
  "WHATSAPP_PHONE_NUMBER_ID"
  "DATABASE_URL"
  "SYNC_DATABASE_URL"
  "GEMINI_API_KEY"
)

for secret in "${SECRETS[@]}"; do
  if ! gcloud secrets describe "${secret}" >/dev/null 2>&1; then
    gcloud secrets create "${secret}" --replication-policy=automatic
  else
    echo "Secret ${secret} already exists."
  fi
done

echo "GCP Resources successfully provisioned!"
echo "--------------------------------------------------------"
echo "IMPORTANT STEPS TO RUN NEXT:"
echo "1. Set the values of the created secrets in Secret Manager."
echo "2. Add the Pub/Sub push subscription after deploying the Cloud Run service,"
echo "   since you need the Cloud Run live URL for the push endpoint."
echo "   Command example:"
echo "   gcloud pubsub subscriptions create whatsapp-inbound-push \\"
echo "     --topic=whatsapp-inbound-events \\"
echo "     --push-endpoint=https://YOUR_RUN_URL/api/v1/pubsub/inbound-message \\"
echo "     --ack-deadline=60"
echo "--------------------------------------------------------"

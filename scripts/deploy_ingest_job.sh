#!/usr/bin/env bash
# Despliega la ingesta como Cloud Run Job + Cloud Scheduler (corpus siempre al día).
# Requiere: gcloud auth login con permisos sobre el proyecto.
set -euo pipefail

PROJECT=unergy-gcp-microservices
PROJECT_NUMBER=116870720698
REGION=us-central1
JOB=corpocesar-ingesta
SCHED=corpocesar-ingesta-diaria
SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
HERE="$(cd "$(dirname "$0")" && pwd)"

# 1) Permisos mínimos para la SA del job
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:${SA}" --role="roles/discoveryengine.editor" --condition=None >/dev/null
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:${SA}" --role="roles/storage.objectAdmin" --condition=None >/dev/null

# 2) Deploy del Cloud Run Job desde el código (usa Dockerfile.ingest)
gcloud run jobs deploy "$JOB" \
  --project="$PROJECT" --region="$REGION" \
  --source="$HERE" \
  --set-env-vars="GCP_PROJECT_ID=${PROJECT},GCP_PROJECT_NUMBER=${PROJECT_NUMBER},DISCOVERY_LOCATION=global,DISCOVERY_DATA_STORE_ID=corpocesar-normativa,SOURCE_BUCKET=unergy-corpocesar-demo-fuentes" \
  --service-account="$SA" \
  --max-retries=1 --task-timeout=1800

# 3) Scheduler: cada día a las 03:00 (hora Bogotá) dispara una ejecución del job
gcloud scheduler jobs create http "$SCHED" \
  --project="$PROJECT" --location="$REGION" \
  --schedule="0 3 * * *" --time-zone="America/Bogota" \
  --uri="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT}/jobs/${JOB}:run" \
  --http-method=POST \
  --oauth-service-account-email="$SA" \
  2>/dev/null || gcloud scheduler jobs update http "$SCHED" \
  --project="$PROJECT" --location="$REGION" \
  --schedule="0 3 * * *" --time-zone="America/Bogota"

echo "Listo. Ejecuta una corrida manual con:"
echo "  gcloud run jobs execute $JOB --project=$PROJECT --region=$REGION"

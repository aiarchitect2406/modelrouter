#!/usr/bin/env bash
# Deploy Model Router Gateway and Streamlit App to Google Cloud Run
set -euo pipefail

PROJECT_ID="${1:-nithin-usbaws-aiml-solns-demos}"
REGION="${2:-us-central1}"

echo "=========================================================================="
echo " Deploying Model Router & Streamlit App to GCP Cloud Run"
echo " Project: $PROJECT_ID | Region: $REGION"
echo "=========================================================================="

# 1. Deploy Gateway Server to Cloud Run
echo ">>> [1/2] Deploying Model Router Gateway Service..."
gcloud run deploy model-router-gateway \
  --source gateway/ \
  --region "$REGION" \
  --project "$PROJECT_ID" \
  --allow-unauthenticated \
  --set-env-vars="SKIP_IAP_VERIFICATION=true,GCP_PROJECT=$PROJECT_ID,VERTEX_PROJECT=$PROJECT_ID,VERTEX_REGION=$REGION" \
  --format="value(status.url)" > /tmp/gateway_url.txt

GATEWAY_URL=$(cat /tmp/gateway_url.txt)
echo "✅ Gateway Deployed Successfully at: $GATEWAY_URL"

# 2. Deploy Enterprise AI Chat Web App to Cloud Run
echo ">>> [2/2] Deploying Enterprise AI Chat Web App..."
gcloud run deploy sample-ai-app \
  --source sample_agent_app/ \
  --region "$REGION" \
  --project "$PROJECT_ID" \
  --allow-unauthenticated \
  --set-env-vars="GATEWAY_URL=$GATEWAY_URL,APP_PORT=3000" \
  --format="value(status.url)" > /tmp/app_url.txt

APP_URL=$(cat /tmp/app_url.txt)

echo "=========================================================================="
echo "🎉 DEPLOYMENT COMPLETE!"
echo "• Gateway URL: $GATEWAY_URL"
echo "• Enterprise AI App URL: $APP_URL"
echo "=========================================================================="

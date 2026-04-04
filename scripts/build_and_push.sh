#!/bin/bash
# Build and push AI Gateway Docker image to Artifact Registry.
# The service extension is the only image — it handles both the ALB
# health check (GET /health) and the gRPC ext_proc callout.
#
# Usage:
#   ./scripts/build_and_push.sh <PROJECT_ID> [REGION]
#
# Example:
#   ./scripts/build_and_push.sh my-gcp-project us-central1

set -euo pipefail

PROJECT_ID="${1:?Usage: $0 <PROJECT_ID> [REGION]}"
REGION="${2:-us-central1}"
REGISTRY="${REGION}-docker.pkg.dev/${PROJECT_ID}/ai-gateway"

echo "Building and pushing to: ${REGISTRY}"
echo ""

# Authenticate Docker to Artifact Registry
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet

# Build and push Service Extension
echo ">>> Building service-extension..."
docker build \
    --platform linux/amd64 \
    -t "${REGISTRY}/service-extension:latest" \
    ./service-extension
docker push "${REGISTRY}/service-extension:latest"
echo "✓ service-extension pushed"

echo ""
echo "Done. Now deploy with:"
echo "  cd infra && terraform apply"

# Stage 1: Generate Python protobuf stubs from Envoy ext_proc proto definitions
FROM bufbuild/buf:latest AS buf
RUN apk add --no-cache git
WORKDIR /workspace
COPY buf.gen.yaml .
RUN buf generate https://github.com/envoyproxy/envoy.git#subdir=api \
    --path envoy/service/ext_proc/v3/external_processor.proto \
    --include-imports

# Stage 2: Runtime image
FROM python:3.11-slim

WORKDIR /app

# Copy generated protobuf stubs
COPY --from=buf /workspace/protodef ./protodef

# Install dependencies first (layer cache)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY . .

EXPOSE 8080

# Environment variables — override at Cloud Run deploy time
ENV VERTEX_PROJECT="" \
    VERTEX_REGION="us-central1" \
    RATE_LIMITER_BACKEND="firestore" \
    RATE_LIMIT_DEFAULT_RPM="100" \
    CLASSIFIER_CONFIG_GCS_URI="" \
    FIRESTORE_DATABASE="(default)" \
    ENABLE_MODEL_ARMOR="false" \
    MODEL_ARMOR_TEMPLATE_ID="" \
    IAP_AUDIENCE="" \
    PORT="8080"

ENTRYPOINT ["python", "service_callout.py"]

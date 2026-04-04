# Stage 1: Generate Python protobuf stubs from Envoy ext_proc proto definitions
# Uses buf BSR remote plugins — matches service-extensions-samples upstream approach
FROM bufbuild/buf AS buf
RUN apk add --no-cache git
WORKDIR /workspace
COPY buf.gen.yaml .
RUN buf generate https://github.com/envoyproxy/envoy.git#subdir=api \
    --path envoy/service/ext_proc/v3/external_processor.proto \
    --include-imports

# Stage 2: Runtime image
FROM launcher.gcr.io/google/debian12

RUN apt-get update && apt-get upgrade -y && \
    apt-get install -y python3 python3-pip git --no-install-recommends --no-install-suggests && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy protobuf stubs from buf stage
COPY --from=buf /workspace/protodef ./protodef

# Download the extproc library from service-extensions-samples
RUN git clone --depth=1 --filter=blob:none --sparse \
        https://github.com/GoogleCloudPlatform/service-extensions-samples.git /ext-samples && \
    cd /ext-samples && \
    git sparse-checkout set callouts/python/extproc && \
    cp -r /ext-samples/callouts/python/extproc /app/extproc && \
    rm -rf /ext-samples

# Install dependencies
COPY requirements.txt .
RUN pip install -r requirements.txt --break-system-packages --root-user-action=ignore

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

# GATEWAY_MODE=grpc  → gRPC ext_proc server (ALB Service Extension mode, default)
# GATEWAY_MODE=http  → plain HTTP REST server (direct testing / dev mode)
ENV GATEWAY_MODE="http"
ENTRYPOINT ["sh", "-c", "if [ \"$GATEWAY_MODE\" = 'http' ]; then exec python3 http_gateway.py; else exec python3 service_callout.py; fi"]

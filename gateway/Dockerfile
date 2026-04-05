FROM launcher.gcr.io/google/debian12

RUN apt-get update && apt-get upgrade -y && \
    apt-get install -y python3 python3-pip git --no-install-recommends --no-install-suggests && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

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

ENTRYPOINT ["python3", "server.py"]

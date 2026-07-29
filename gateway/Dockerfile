FROM python:3.11-slim

WORKDIR /app

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY . .

EXPOSE 8080

# Environment variables
ENV VERTEX_PROJECT="" \
    VERTEX_REGION="us-central1" \
    RATE_LIMITER_BACKEND="firestore" \
    RATE_LIMIT_DEFAULT_RPM="100" \
    CLASSIFIER_CONFIG_GCS_URI="" \
    FIRESTORE_DATABASE="(default)" \
    ENABLE_MODEL_ARMOR="false" \
    MODEL_ARMOR_TEMPLATE_ID="" \
    IAP_AUDIENCE="" \
    ENABLE_SEMANTIC_CACHE="false" \
    PYTHONUNBUFFERED="1" \
    PORT="8080"

CMD ["python3", "-u", "server.py"]

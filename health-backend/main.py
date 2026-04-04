"""Health-check backend for the Application Load Balancer.

The ALB requires a backend service to be configured even when the Service
Extension returns ImmediateResponse for all real traffic. This minimal FastAPI
app serves as that backend — it only ever receives ALB health probes.
"""

import os
from fastapi import FastAPI

app = FastAPI(title="ISV Gateway Health Backend")


@app.get("/health")
def health():
    return {"status": "ok", "service": "isv-gateway-health-backend"}


@app.get("/")
def root():
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run(app, host="0.0.0.0", port=port)

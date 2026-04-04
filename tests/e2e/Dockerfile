FROM python:3.11-slim
WORKDIR /app
RUN pip install requests google-cloud-logging --no-cache-dir
COPY run_tests.py .
ENTRYPOINT ["python3", "run_tests.py"]

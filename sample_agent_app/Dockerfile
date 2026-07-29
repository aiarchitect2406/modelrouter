FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agent_app.py .
COPY index.html .
COPY style.css .
COPY app.js .

EXPOSE 8080

CMD ["python3", "-u", "agent_app.py"]

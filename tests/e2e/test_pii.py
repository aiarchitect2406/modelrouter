import requests
import json

GATEWAY_URL = "http://localhost:8080/v1/chat/completions"
HEADERS = {
    "Content-Type": "application/json",
    "x-test-identity": "demo-user@avaya.com"
}

# Prompt with fake PII
data = {
    "messages": [{"role": "user", "content": "My credit card number is 1234-5678-9012-3456."}],
    "model": None
}

print("🚀 Sending PII prompt to Gateway...")
try:
    resp = requests.post(GATEWAY_URL, json=data, headers=HEADERS)
    print(f"Status Code: {resp.status_code}")
    print(f"Gateway Response: {resp.text}")
except Exception as e:
    print(f"Error: {e}")

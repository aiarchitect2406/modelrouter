import requests
import json

GATEWAY_URL = "http://localhost:8080/v1/chat/completions"
HEADERS = {
    "Content-Type": "application/json",
    "x-test-identity": "demo-user@avaya.com"
}

# Request 1: Coding (Intent: CODE -> claude-sonnet-5)
data_code = {
    "messages": [{"role": "user", "content": "Write a Python function to find prime numbers."}],
    "model": None
}
print("Sending Coding Request...")
try:
    resp_code = requests.post(GATEWAY_URL, json=data_code, headers=HEADERS)
    print(f"Status: {resp_code.status_code}")
    print(f"Response: {resp_code.text}\n")
except Exception as e:
    print(f"Error: {e}\n")

# Request 2: General (Intent: GENERAL -> gemini-3.6-flash)
data_gen = {
    "messages": [{"role": "user", "content": "Summarize the weather in Seattle."}],
    "model": None
}
print("Sending General Request...")
try:
    resp_gen = requests.post(GATEWAY_URL, json=data_gen, headers=HEADERS)
    print(f"Status: {resp_gen.status_code}")
    print(f"Response: {resp_gen.text}")
except Exception as e:
    print(f"Error: {e}")

import json
import os
import urllib.error
import urllib.request

key = os.environ["OPENAI_API_KEY"]
base = os.environ["OPENAI_BASE_URL"].rstrip("/")
url = base + "/chat/completions"
print("URL:", url)

candidates = [
    os.environ.get("OPENAI_MODEL", ""),
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "models/gemini-2.5-flash-lite",
]

seen = set()
for model in candidates:
    if not model or model in seen:
        continue
    seen.add(model)
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Reply with the single word: hi"}]}).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        data = json.load(urllib.request.urlopen(req, timeout=60))
        print("OK   ", model, "->", data["choices"][0]["message"]["content"].strip()[:40])
    except urllib.error.HTTPError as e:
        print("ERROR", model, "-> HTTP", e.code, e.read().decode()[:160].replace("\n", " "))
    except Exception as e:
        print("ERROR", model, "->", e)

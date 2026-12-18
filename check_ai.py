"""
LoopPilot - check that the Qwen AI connection works, and find the right region.

Reads your key from the DASHSCOPE_API_KEY environment variable (never paste it in code).
Run:
    python check_ai.py               (text test, tries China and International regions)
    python check_ai.py IMG_0020.JPG  (also tests the vision model on a photo)
"""

import base64
import io
import json
import os
import sys
import urllib.error
import urllib.request

ENDPOINTS = {
    "China (Beijing)": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "International (Singapore)": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
}
TEXT_MODEL = "qwen-plus"
VISION_MODELS = [m for m in [os.getenv("LOOPPILOT_VL_MODEL")] if m] + [
    "qwen-vl-plus", "qwen-vl-max", "qwen3-vl-plus", "qwen-vl-plus-latest", "qwen-vl-max-latest",
    "qwen2.5-vl-72b-instruct", "qwen2.5-vl-32b-instruct", "qwen2.5-vl-7b-instruct"]

key = os.getenv("DASHSCOPE_API_KEY", "")
if not key:
    print("No key found. Run:  setx DASHSCOPE_API_KEY \"sk-...\"  then CLOSE and REOPEN PyCharm.")
    sys.exit(1)
print(f"Key found: starts with '{key[:3]}', {len(key)} characters.")
if key.strip() != key or key.startswith('"') or "your" in key.lower() or "xxxx" in key.lower():
    print("  ! The key looks wrong (spaces, quotes or a placeholder). Copy the real key again.")
if not key.startswith("sk-"):
    print("  ! Model Studio keys normally start with 'sk-'. Check you copied a Model Studio (百炼) API key.")


def call(base, model, content):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": content}],
                       "max_tokens": 100}).encode()
    req = urllib.request.Request(base + "/chat/completions", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())["choices"][0]["message"]["content"]


working = None
for name, base in ENDPOINTS.items():
    try:
        reply = call(base, TEXT_MODEL, "Reply with exactly: LoopPilot AI is connected")
        print(f"[OK]   {name}: {reply}")
        working = (name, base)
        break
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:200]
        print(f"[FAIL] {name}: HTTP {e.code} {detail}")
    except Exception as e:
        print(f"[FAIL] {name}: {e}")

if not working:
    print("\nBoth regions rejected the key. Create a NEW API key in the Model Studio (百炼) console,")
    print("copy it carefully, run setx again, and reopen PyCharm.")
    sys.exit(1)

name, base = working
if "intl" in base:
    print("\nYour key is an INTERNATIONAL key. Tell LoopPilot to use that region by running ONCE:")
    print(f'   setx LOOPPILOT_BASE_URL "{base}"')
    print("then close and reopen PyCharm, and start app.py again.")
else:
    print("\nYour key works with the China region, which app.py already uses.")

if len(sys.argv) > 1:
    from PIL import Image
    img = Image.open(sys.argv[1]).convert("RGB")
    img.thumbnail((1024, 1024))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    for model in VISION_MODELS:
        try:
            reply = call(base, model, [{"type": "image_url", "image_url": {"url": url}},
                                       {"type": "text", "text": "In one sentence: what kind of photo is this? "
                                                                "Do not describe the person's identity or appearance."}])
            print(f"[OK]   Vision ({model}): {reply}")
            break
        except urllib.error.HTTPError as e:
            print(f"[FAIL] Vision ({model}): HTTP {e.code} {e.read().decode(errors='replace')[:150]}")
    else:
        print("No vision model worked. In the Bailian console open 'Model' and search 'VL' to see the vision")
        print("model names your account has, then run:  setx LOOPPILOT_VL_MODEL \"<that name>\"")

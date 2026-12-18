"""
LoopPilot Camera - AI step (Qwen-VL on Alibaba Cloud Model Studio / Bailian).

Two AI calls per photo:
  1. SEE   (vision model): what is the scene, what is the subject and WHERE is it,
           what is the photographer probably trying to do, is anything that should
           be level/vertical in the scene, is the colour right for this scene,
           and is there a composition problem (busy background, subject cut off...).
  2. COACH (text model):  turn OUR measured numbers + the scene understanding into
           one friendly beginner tip, in the user's language.

Design rule: the AI never invents measurements. Exposure, sharpness, tilt and
camera settings come from looppilot_photo.py; the AI only interprets them.

Needs the environment variable DASHSCOPE_API_KEY. Uses only Python's standard
library for the web request, so no extra package is required.
"""

import base64
import io
import json
import os
import re
import urllib.error
import urllib.request

from PIL import Image, ImageOps

BASE_URL = os.getenv("LOOPPILOT_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
# Alibaba renames vision models over time; try these in order and remember the first that works.
VISION_MODELS = [m for m in [os.getenv("LOOPPILOT_VL_MODEL")] if m] + [
    "qwen-vl-plus", "qwen-vl-max", "qwen3-vl-plus", "qwen-vl-plus-latest", "qwen-vl-max-latest",
    "qwen2.5-vl-72b-instruct", "qwen2.5-vl-32b-instruct", "qwen2.5-vl-7b-instruct"]
_working_vision_model = None
TEXT_MODEL = os.getenv("LOOPPILOT_TEXT_MODEL", "qwen-plus")
TIMEOUT_S = 60


def ai_available():
    return bool(os.getenv("DASHSCOPE_API_KEY"))


def _chat(model, messages, max_tokens=600):
    body = json.dumps({"model": model, "messages": messages, "max_tokens": max_tokens,
                       "temperature": 0.2}).encode("utf-8")
    req = urllib.request.Request(BASE_URL.rstrip("/") + "/chat/completions", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + os.environ["DASHSCOPE_API_KEY"],
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"HTTP {e.code} ({model}): {detail}") from None
    return data["choices"][0]["message"]["content"]


def _chat_vision(messages, max_tokens=600):
    """Use the first vision model name that exists for this account (404 / model-not-found -> try the next)."""
    global _working_vision_model
    if _working_vision_model:
        return _chat(_working_vision_model, messages, max_tokens)
    errors = []
    for model in VISION_MODELS:
        try:
            reply = _chat(model, messages, max_tokens)
            _working_vision_model = model
            print(f"[LoopPilot] vision model in use: {model}")
            return reply
        except RuntimeError as exc:
            msg = str(exc)
            errors.append(msg[:120])
            if not ("HTTP 404" in msg or "HTTP 400" in msg or "HTTP 403" in msg or "odel" in msg):
                raise                                   # a real error (bad key, network): stop trying
    raise RuntimeError("no vision model worked: " + " | ".join(errors))


def _json_from(text):
    """Models sometimes wrap JSON in ```json fences or add a sentence; take the first {...} block."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("AI reply had no JSON: " + text[:200])
    return json.loads(m.group(0))


def _image_data_url(path, long_side=1024):
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((long_side, long_side))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(), img.size


def _clean_box(box, size):
    """Accept a box as fractions (0-1), as 0-1000 (some Qwen-VL versions) or as pixels; return fractions."""
    try:
        x0, y0, x1, y1 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    w, h = size
    biggest = max(x0, y0, x1, y1)
    if biggest <= 1.0:
        pass
    elif biggest <= 1000 and max(w, h) != 1000:
        x0, y0, x1, y1 = x0 / 1000, y0 / 1000, x1 / 1000, y1 / 1000
    else:
        x0, y0, x1, y1 = x0 / w, y0 / h, x1 / w, y1 / h
    x0, x1 = sorted((min(max(x0, 0), 1), min(max(x1, 0), 1)))
    y0, y1 = sorted((min(max(y0, 0), 1), min(max(y1, 0), 1)))
    if (x1 - x0) < 0.02 or (y1 - y0) < 0.02:
        return None
    return (round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3))


SEE_PROMPT = """You are helping a photography coaching app for beginners. Look at the photo and reply with ONLY a JSON object:
{
 "scene": "short description of the kind of photo, e.g. 'indoor portrait', 'food close-up', 'city street at night'",
 "subject": "short noun phrase for the main subject IN ENGLISH, e.g. 'the face', 'the cup of coffee', 'the building'",
 "is_person": true or false,
 "subject_box": [x0, y0, x1, y1],
 "intent": "what the photographer was most likely trying to capture, one short sentence",
 "dark_on_purpose": true or false,
 "lines_should_be_level": true or false,
 "camera_tilted": true or false,
 "colour_ok": true or false,
 "colour_note": "one short sentence, only if colour_ok is false, else empty",
 "composition_issues": ["zero or more of exactly these codes: busy_background, subject_too_small, subject_cut_off, awkward_placement, crooked_horizon, distracting_bright_spot, no_clear_subject, subject_blocked"],
 "composition_problem": "the single biggest composition problem in one short sentence, or empty if none",
 "composition_tip": "one concrete beginner tip that fixes it, or empty",
 "praise": "one specific thing the photographer did well"
}
Rules:
- subject_box: if there is a person, box their FACE; otherwise box the main subject. Give the box as FRACTIONS of the image width and height between 0 and 1 (x0,y0 = top-left, x1,y1 = bottom-right).
- dark_on_purpose: true only for clearly intentional low-key / night / silhouette styles.
- lines_should_be_level: true if the scene contains a horizon, buildings, doors, shelves or furniture that should look straight.
- camera_tilted: true ONLY if the horizon or truly vertical/horizontal structures visibly lean because the camera was held crooked. Lines that slant because of perspective (roads, railings, walls going into the distance) do NOT count.
- Composition problems to consider: busy or distracting background, subject too small, subject cut off awkwardly, subject placed awkwardly, eyes not visible in a portrait, clutter at the edges.
- composition_issues: list ONLY clear, obvious problems a photography teacher would point out. A good photo gets an empty list [].
- Never comment on a person's identity, ethnicity, skin colour, body, age or attractiveness. Talk only about light, framing and technique.
- Write all text fields in {lang_name}, except "subject", which is always English."""


def see(path, lang="en"):
    """AI call 1: understand the scene. Returns a dict (subject_box as fractions or None)."""
    url, size = _image_data_url(path)
    lang_name = "Simplified Chinese" if lang == "zh" else "English"
    reply = _chat_vision([{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": url}},
        {"type": "text", "text": SEE_PROMPT.replace("{lang_name}", lang_name)}]}])
    info = _json_from(reply)
    info["subject_box"] = _clean_box(info.get("subject_box"), size)
    return info


COACH_PROMPT = """You are LoopPilot, a kind photography coach for complete beginners.
Write in {lang_name}. Use ONLY the facts below; never invent numbers or settings.

Device: {device}
Scene understanding: {scene}
Measured problems (most important first; empty means none):
{problems}
Composition problem seen by the vision model: {composition}
Something the photographer did well: {praise}

Reply with ONLY a JSON object:
{{"main_tip": "ONE concrete action for the next shot. VERY SHORT: max 25 Chinese characters, or max 15 English words. No lists.",
  "why": "the reason in max 20 Chinese characters or 12 English words",
  "praise": "one specific compliment, max 15 Chinese characters or 10 English words"}}
Beginners read on a phone in a hurry: short, plain words, no jargon.
Pick the main tip from the measured problems first (the first one is the most important). Only use the composition problem if there are no measured problems.
If the scene is dark on purpose, keep the mood but still help the subject be visible."""


def coach_text(engine_report, seen, lang="en", is_phone=True):
    """AI call 2: write the final friendly tip from measured problems + scene understanding."""
    problems = "\n".join(f"- {p}: {tip} (because: {why})" for _, p, tip, why in engine_report["tips"]) or "(none)"
    scene = seen.get("scene", "") + ("; dark on purpose" if seen.get("dark_on_purpose") else "") \
        + ("; intent: " + seen.get("intent", "") if seen.get("intent") else "")
    composition = (seen.get("composition_problem") or "none") + \
        (" -> " + seen["composition_tip"] if seen.get("composition_tip") else "")
    prompt = COACH_PROMPT.format(lang_name="Simplified Chinese" if lang == "zh" else "English",
                                 device="phone" if is_phone else "dedicated camera",
                                 scene=scene, problems=problems, composition=composition,
                                 praise=seen.get("praise", ""))
    return _json_from(_chat(TEXT_MODEL, [{"role": "user", "content": prompt}], max_tokens=300))

"""
LoopPilot Camera - Step 1: photo measurement engine (no AI yet).

What this does for one photo:
  1. Reads the camera's own data (EXIF): phone model, lens, aperture,
     shutter speed, ISO, focal length, flash, exposure compensation.
  2. Measures the photo with real numbers:
       - exposure   : brightness, blown highlights, crushed shadows
       - sharpness  : is the sharpest part of the photo actually sharp?
       - tilt       : is the horizon / are vertical lines crooked?
       - noise      : grain in flat areas
       - colour cast: is the photo too blue / too yellow?
  3. Turns the numbers into beginner tips, most important first,
     using the camera data to explain WHY (e.g. "your phone used ISO 3200").
  4. Gives a 0-100 score, so a before/after retake can be compared.

The AI step (understanding the scene and the photographer's intent) comes next;
these numbers are what the AI will explain, so it never has to guess.

Install once:
    pip install pillow opencv-python numpy
    pip install pillow-heif          (only needed for iPhone .HEIC photos)
Run:
    python looppilot_photo.py photo1.jpg photo2.jpg ...
"""

import sys
import math
import numpy as np
import cv2
from PIL import Image, ImageOps, ExifTags

try:                                   # iPhone photos are HEIC by default
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIC_OK = True
except ImportError:
    HEIC_OK = False

WORK_SIZE = 1024          # analyse at this long side so all phones are comparable

# Thresholds: first guesses, to be CALIBRATED on the team's real test set.
DARK_MEAN, BRIGHT_MEAN = 60, 190          # mean brightness 0-255
CLIP_HIGH_PCT, CLIP_LOW_PCT = 5.0, 8.0    # % of pixels blown out / pure black
SHARP_MIN = 8                             # contrast-normalised sharpness of the sharpest area
SUBJECT_CRUSHED_PCT, SUBJECT_HIGHLIGHT_MIN, SUBJECT_BLOWN_PCT = 30.0, 80.0, 5.0   # from real portraits
TILT_MIN_DEG = 1.5
NOISE_HIGH = 4.0


# ---------------------------------------------------------------
# 1. Camera data (EXIF)
# ---------------------------------------------------------------
def read_camera(img):
    exif = img.getexif()
    if not exif:
        return None
    tags = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
    try:
        tags.update({ExifTags.TAGS.get(k, k): v for k, v in exif.get_ifd(0x8769).items()})
    except Exception:
        pass

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError, ZeroDivisionError):
            return None

    iso = tags.get("ISOSpeedRatings") or tags.get("PhotographicSensitivity")
    if isinstance(iso, (tuple, list)):
        iso = iso[0]
    cam = {
        "make": str(tags.get("Make", "")).strip("\x00 ") or None,
        "model": str(tags.get("Model", "")).strip("\x00 ") or None,
        "lens": str(tags.get("LensModel", "")).strip("\x00 ") or None,
        "aperture": num(tags.get("FNumber")),
        "shutter_s": num(tags.get("ExposureTime")),
        "iso": num(iso),
        "focal_mm": num(tags.get("FocalLength")),
        "focal_35mm": num(tags.get("FocalLengthIn35mmFilm")),
        "flash_fired": bool(int(tags.get("Flash", 0)) & 1) if tags.get("Flash") is not None else None,
        "exposure_comp": num(tags.get("ExposureBiasValue")),
    }
    return cam if any(v is not None for v in cam.values()) else None


PHONE_BRANDS = ("apple", "samsung", "xiaomi", "redmi", "huawei", "honor", "oppo", "vivo", "oneplus",
                "realme", "google", "motorola", "nothing", "meizu", "zte", "nubia", "tecno", "infinix", "iqoo")


def is_phone(cam):
    """Phone or dedicated camera? Decides which tips make sense (sun icon vs exposure dial)."""
    if not cam:
        return True                                    # unknown: most beginners use phones
    text = f"{cam.get('make') or ''} {cam.get('model') or ''}".lower()
    return any(b in text for b in PHONE_BRANDS)


def describe_lens(cam):
    f = cam.get("focal_35mm") if cam else None
    if not f:
        return None
    if f < 20:
        return "ultra-wide lens (0.5x)"
    if f < 35:
        return "main wide lens (1x)"
    if f < 60:
        return "about 2x zoom"
    return f"telephoto (~{f / 26:.0f}x zoom)"


# ---------------------------------------------------------------
# 2. Measurements
# ---------------------------------------------------------------
def camera_from_browser(data):
    """Camera data read in the phone's browser before the photo was shrunk (shrinking removes EXIF)."""
    if not isinstance(data, dict):
        return None

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def text(v):
        return str(v).strip("\x00 ")[:60] or None if v not in (None, "") else None

    cam = {"make": text(data.get("make")), "model": text(data.get("model")), "lens": text(data.get("lens")),
           "aperture": num(data.get("aperture")), "shutter_s": num(data.get("shutter_s")), "iso": num(data.get("iso")),
           "focal_mm": num(data.get("focal_mm")), "focal_35mm": num(data.get("focal_35mm")),
           "flash_fired": (bool(int(num(data.get("flash")) or 0) & 1) if data.get("flash") is not None else None),
           "exposure_comp": num(data.get("exposure_comp"))}
    return cam if any(v is not None for v in cam.values()) else None


def load(path):
    if path.lower().endswith((".heic", ".heif")) and not HEIC_OK:
        raise ValueError("this is an iPhone HEIC photo: run  pip install pillow-heif  once, then try again")
    img = Image.open(path)
    cam = read_camera(img)
    img = ImageOps.exif_transpose(img).convert("RGB")       # phones store rotation in EXIF
    img.thumbnail((WORK_SIZE, WORK_SIZE))
    return np.asarray(img), cam


def measure_exposure(rgb):
    y = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    h, w = y.shape
    centre = y[h // 4: 3 * h // 4, w // 4: 3 * w // 4]
    return {
        "mean": round(float(y.mean()), 1),
        "centre_mean": round(float(centre.mean()), 1),
        "blown_pct": round(float((y >= 250).mean() * 100), 1),
        "black_pct": round(float((y <= 5).mean() * 100), 1),
    }


def measure_subject_exposure(rgb, box):
    """Exposure of the subject (face if there is one), box = (x0, y0, x1, y1) as fractions 0-1.

    Judged by how much of the subject is crushed to black and how bright its brightest
    parts get - NOT by its average. An average-based rule calls well-exposed darker skin
    "too dark"; this rule does not (tested on real portraits)."""
    if not box:
        return None
    h, w = rgb.shape[:2]
    x0, y0, x1, y1 = box
    crop = rgb[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]
    if crop.size < 300:
        return None
    y = cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_RGB2GRAY).astype(np.float32)
    return {"crushed_pct": round(float((y < 20).mean() * 100), 1),
            "highlight": round(float(np.percentile(y, 98)), 1),
            "blown_pct": round(float((y >= 250).mean() * 100), 1),
            "mean": round(float(y.mean()), 1)}


def measure_sharpness(rgb):
    """Sharpness of the SHARPEST area (a blurred background is fine if the subject is sharp)."""
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    lap = cv2.Laplacian(g, cv2.CV_64F)
    h, w = g.shape
    gf = g.astype(np.float64)
    tiles = []
    for i in range(0, h - h // 4 + 1, h // 8):
        for j in range(0, w - w // 4 + 1, w // 8):
            contrast = gf[i:i + h // 4, j:j + w // 4].var()
            if contrast > 25:                         # skip flat areas like sky
                # divide by contrast so a dark (low-contrast) photo is not mistaken for a blurry one
                tiles.append(lap[i:i + h // 4, j:j + w // 4].var() / contrast * 100)
    if not tiles:
        return {"sharpest_area": None}
    return {"sharpest_area": round(float(np.percentile(tiles, 90)), 1)}


def measure_tilt(rgb):
    """Angle of long near-horizontal / near-vertical lines (horizon, buildings, tables)."""
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(g, (5, 5), 0), 50, 150)
    min_len = max(g.shape) // 5
    lines = cv2.HoughLinesP(edges, 1, np.pi / 360, threshold=80, minLineLength=min_len, maxLineGap=8)
    if lines is None:
        return {"tilt_deg": None, "lines": 0}
    angles, weights = [], []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4).astype(float):   # shape differs between OpenCV versions
        a = math.degrees(math.atan2(y2 - y1, x2 - x1))
        a = (a + 90) % 180 - 90                       # -90..90
        if abs(a) < 7:                                # near horizontal (steeper lines are usually
            dev = a                                   # slanted on purpose: roofs, legs, perspective)
        elif abs(abs(a) - 90) < 7:                    # near vertical
            dev = a - 90 if a > 0 else a + 90
        else:
            continue
        angles.append(dev)
        weights.append(math.hypot(x2 - x1, y2 - y1))
    if len(angles) < 2:
        return {"tilt_deg": None, "lines": len(angles)}
    order = np.argsort(angles)
    cum = np.cumsum(np.array(weights)[order])
    median = float(np.array(angles)[order][np.searchsorted(cum, cum[-1] / 2)])   # length-weighted median
    agree = sum(abs(a - median) <= 1.5 for a in angles)
    if agree < 2:                                     # one odd line must not decide
        return {"tilt_deg": None, "lines": len(angles)}
    # image y points down, so a positive angle means the line drops to the right (clockwise tilt)
    return {"tilt_deg": round(median, 1), "lines": int(agree)}


def measure_noise(rgb):
    """Grain in flat areas: high-pass energy where there are no edges."""
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    hp = g - cv2.GaussianBlur(g, (0, 0), 1.5)
    grad = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))
    flat = grad < np.percentile(grad, 30)
    return {"noise": round(float(hp[flat].std()), 2) if flat.sum() > 1000 else None}


def measure_colour(rgb):
    """Grey-world check: in most scenes R, G and B average out similar."""
    m = rgb.reshape(-1, 3).astype(np.float32)
    mid = m[(m.mean(axis=1) > 30) & (m.mean(axis=1) < 225)]
    if len(mid) < 1000:
        return {"cast": None}
    r, g, b = mid.mean(axis=0)
    warm = (r - b) / max(g, 1)                         # + yellow/orange, - blue
    return {"warm_cool": round(float(warm), 2)}


# ---------------------------------------------------------------
# 3. Tips (beginner level, explained with the camera's own data)
# ---------------------------------------------------------------
def coach(m, cam):
    tips = []        # (importance 0-100, problem, tip, why)
    e, s, t, n, c = m["exposure"], m["sharpness"], m["tilt"], m["noise"], m["colour"]
    phone = is_phone(cam)
    device = "phone" if phone else "camera"
    iso = cam.get("iso") if cam else None
    shutter = cam.get("shutter_s") if cam else None
    shutter_txt = (f"1/{round(1 / shutter)} s" if shutter and shutter < 1 else f"{shutter:g} s") if shutter else None

    if s["sharpest_area"] is not None and s["sharpest_area"] < SHARP_MIN:
        why = "Even the sharpest part of the photo is soft."
        if shutter and shutter > 1 / 30:
            why += f" Your {device} used a slow shutter ({shutter_txt}), so a small hand movement blurs it."
            tip = ("Hold the phone with both hands, tuck your elbows in, and breathe out as you tap. Or find more light."
                   if phone else
                   f"Use a faster shutter speed (at least 1/{max(60, round(2 * (cam.get('focal_mm') or 30)))} s) "
                   "by raising ISO or opening the aperture, or rest the camera on something steady.")
        else:
            tip = ("Tap on your subject to focus before shooting, and keep still for a moment after tapping."
                   if phone else "Check the focus point is on your subject (half-press to focus, then shoot).")
        tips.append((90, "Blurry", tip, why))

    se = m.get("subject_exposure")
    who = m.get("subject_name") or "your subject"
    label = who.split(" ", 1)[1] if who.split(" ", 1)[0].lower() in ("the", "your", "a", "an") and " " in who else who
    label = label[0].upper() + label[1:]
    if se:                                          # judge exposure on the subject, not the background
        if se["crushed_pct"] > SUBJECT_CRUSHED_PCT or se["highlight"] < SUBJECT_HIGHLIGHT_MIN:
            why = f"{se['crushed_pct']:.0f}% of {who} is almost black, so detail there is lost."
            if iso and iso >= 1600:
                why += f" Your {device} already raised ISO to {iso:.0f}, which adds grain."
                tip = "Move closer to a light source (a window, a lamp), or turn so the light falls on " + who + "."
            else:
                tip = (f"Tap on {who} to set the exposure there, then slide the sun icon up a little."
                       if phone else f"Meter on {who} (spot metering) or set exposure compensation to +1.")
            tips.append((85, f"{label} too dark", tip, why))
        elif se["blown_pct"] > SUBJECT_BLOWN_PCT:
            tips.append((75, f"{label} too bright",
                         (f"Tap on {who}, then slide the sun icon down a little." if phone
                          else "Set exposure compensation to -1."),
                         f"{se['blown_pct']:.0f}% of {who} is pure white, so detail there is lost."))
    elif e["mean"] < DARK_MEAN or (e["black_pct"] > CLIP_LOW_PCT and e["mean"] < 100):
        why = f"Average brightness is {e['mean']:.0f}/255."
        if iso and iso >= 1600:
            why += f" Your {device} already raised ISO to {iso:.0f}, which adds grain."
            tip = "Move closer to a light source (a window, a lamp) rather than brightening it later."
        else:
            tip = ("Tap on your subject, then slide the sun icon up to brighten before you shoot."
                   if phone else "Set exposure compensation to +1, or use a slower shutter / wider aperture.")
        tips.append((80, "Too dark", tip, why))
    if not se and (e["mean"] > BRIGHT_MEAN or e["blown_pct"] > CLIP_HIGH_PCT):
        why = f"{e['blown_pct']}% of the photo is pure white, so detail there is lost for good."
        tip = ("Tap on the brightest important area, then slide the sun icon down a little."
               if phone else "Set exposure compensation to -1 so the bright parts keep their detail.")
        tips.append((75, "Too bright / blown highlights", tip, why))

    if not se and e["centre_mean"] < e["mean"] - 35 and e["blown_pct"] > 2:
        tips.append((70, "Backlit subject",
                     "Turn so the light falls on your subject, or tap on the subject's face to expose for it.",
                     "The middle of the photo is much darker than the edges: the light is behind your subject."))

    if t["tilt_deg"] is not None and abs(t["tilt_deg"]) >= TILT_MIN_DEG and t["lines"] >= 2 \
            and m.get("lines_should_be_level", True):
        direction = "clockwise" if t["tilt_deg"] > 0 else "anticlockwise"
        tips.append((60, "Tilted", ("Turn on the grid in your camera settings and line the horizon up with a grid line."
                                    if phone else "Turn on the grid or the electronic level in your camera's display settings."),
                     f"Straight lines lean about {abs(t['tilt_deg']):.1f} deg {direction}."))

    if n["noise"] is not None and n["noise"] > NOISE_HIGH:
        why = "Flat areas look grainy."
        if iso:
            why += f" ISO was {iso:.0f}: higher ISO means more grain."
        tips.append((50, "Grainy", ("Add light to the scene, or use night mode and keep the phone still." if phone else
                                    "Add light, or use a tripod and a slower shutter so ISO can stay lower."), why))

    # Colour is NOT judged by a rule: an orange sunset or a brown coffee is correct, a yellow
    # face under a bulb is not. Only the AI, which knows what the scene is, can tell. The
    # warm/cool number is passed to the AI step instead.

    tips.sort(key=lambda x: -x[0])
    return tips


def score(tips):
    """0-100 photo score for before/after comparison: start at 100, subtract per problem."""
    penalty = sum(imp * 0.4 for imp, *_ in tips)
    return max(0, round(100 - penalty))


def analyse(path, subject_box=None, subject_name=None, lines_should_be_level=True, camera=None):
    """subject_box (x0, y0, x1, y1, fractions 0-1) and the other options come from the AI step.
    camera: camera data sent by the browser, used when the (shrunk) file has none."""
    rgb, cam = load(path)
    cam = cam or camera
    m = {"exposure": measure_exposure(rgb), "sharpness": measure_sharpness(rgb),
         "tilt": measure_tilt(rgb), "noise": measure_noise(rgb), "colour": measure_colour(rgb),
         "subject_exposure": measure_subject_exposure(rgb, subject_box),
         "subject_name": subject_name, "lines_should_be_level": lines_should_be_level}
    tips = coach(m, cam)
    return {"camera": cam, "lens": describe_lens(cam), "measurements": m, "tips": tips, "score": score(tips)}


def print_report(path, r):
    print(f"\n=== {path}  |  score {r['score']}/100")
    cam = r["camera"]
    if cam:
        make, model = cam.get("make") or "", cam.get("model") or ""
        name = model if model.lower().startswith(make.lower()) else f"{make} {model}"   # avoid "Xiaomi Xiaomi 14"
        parts = [name.strip(),
                 r["lens"],
                 f"f/{cam['aperture']:g}" if cam.get("aperture") else None,
                 (f"1/{round(1 / cam['shutter_s'])} s" if cam['shutter_s'] < 1 else f"{cam['shutter_s']:g} s") if cam.get("shutter_s") else None,
                 f"ISO {cam['iso']:.0f}" if cam.get("iso") else None,
                 "flash fired" if cam.get("flash_fired") else None]
        print("Camera: " + ", ".join(p for p in parts if p))
    else:
        print("Camera: no camera data in this file (send photos as FILES, not chat images, to keep it)")
    m = r["measurements"]
    print(f"Measured: brightness {m['exposure']['mean']}/255, blown {m['exposure']['blown_pct']}%, "
          f"black {m['exposure']['black_pct']}%, sharpness {m['sharpness']['sharpest_area']}, "
          f"tilt {m['tilt']['tilt_deg']} deg ({m['tilt']['lines']} lines), noise {m['noise']['noise']}, "
          f"warm/cool {m['colour']['warm_cool']}")
    if not r["tips"]:
        print("No problems found. Nice photo!")
    for i, (_, problem, tip, why) in enumerate(r["tips"], 1):
        label = "TRY THIS FIRST" if i == 1 else f"also #{i}"
        print(f"  [{label}] {problem}: {tip}\n      why: {why}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python looppilot_photo.py photo1.jpg [photo2.jpg ...]")
        sys.exit(1)
    for p in sys.argv[1:]:
        try:
            print_report(p, analyse(p))
        except Exception as exc:
            print(f"\n{p}: could not analyse - {exc}")

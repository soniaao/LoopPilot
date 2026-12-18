# LoopPilot — AI Photography Coach That Reads Your Camera
**LoopPilot · 读懂你相机的 AI 摄影教练**  
OPC 3.0 Season 2 · Student team, School of Astronautics, Northwestern Polytechnical University (NWPU)
**▶ Live demo:** http://101.201.122.253, open on a phone, works in China without VPN

Take a photo → get **one short tip** → retake → **see your score improve**.  
拍一张 → 得到**一条简短建议** → 按建议重拍 → **看到分数进步**。

## How it works / 工作原理
1. **Phone (browser, no install):** camera or album, reads camera data (EXIF), shrinks big photos so it works on weak networks without VPN.
2. **Measurement engine (code):** exposure, subject/face exposure, sharpness, tilt, noise — OpenCV / numpy.
3. **AI "sees" (Qwen3-VL via Alibaba Cloud Model Studio):** scene, subject box, intent, composition issues (8 fixed codes).
4. **Score (code, not AI):** `score = 0.6 × technical + 0.4 × composition`. **The AI never invents numbers.**
5. **Two-key rule:** level/tilt advice only when the measurement AND the AI agree.
6. **AI "coaches" (qwen-plus):** one tip ≤ 25 Chinese characters / 15 English words, Chinese or English.
7. **Loop:** retake with the camera in one tap → before/after film strip → save photo → 3-question survey.

Full architecture, scoring rules and prompts: [LoopPilot_how_it_works.pdf](LoopPilot_how_it_works.pdf)

## Privacy / 隐私
Photos are deleted right after analysis unless the user opts in. No names are stored. The AI is told never to comment on identity, skin colour, body, age or looks.

## Run it (Windows) / 运行
1. Install Python 3.10+ → run `1_install.bat`
2. Get an Alibaba Cloud Model Studio (Bailian) API key and set it as an environment variable (never put it in code):  
   `setx DASHSCOPE_API_KEY "<your key>"` (then open a new terminal)
3. `2_check_ai.bat` → checks the key and finds a working vision model
4. `3_start_looppilot.bat` → open `http://127.0.0.1:5000`

Linux/Mac: `pip install -r requirements.txt`, `export DASHSCOPE_API_KEY=...`, `python app.py`.  
Without a key, LoopPilot still works in measurement-only mode.

## Files
| File | What it does |
|---|---|
| `app.py` | Flask web app: pages (zh/en), upload, results, survey, anonymous study log |
| `looppilot_photo.py` | Measurement engine + scoring |
| `looppilot_ai.py` | The two AI calls (see + coach) with model fallback |
| `check_ai.py` | Tests the API key and models |
| `reel/` | Optional: your own photos for the animated film reel (not committed) |

## Tech
Python · Flask · Pillow · OpenCV · numpy · pillow-heif · Alibaba Cloud Model Studio (qwen3-vl-plus, qwen-plus)

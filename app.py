"""
LoopPilot Camera - web app for phones (and the user study).

Run on the laptop:
    pip install flask pillow opencv-python numpy
    python app.py
Then open the address it prints (http://<laptop-ip>:5000) on a phone connected
to the SAME Wi-Fi / hotspot as the laptop.

Pages:
    /          take or choose a photo -> coaching -> retake -> compare
    /survey    3 quick questions at the end
    /results   user-study summary (for the deck) + CSV download

Privacy: photos are deleted right after analysis unless the user ticks
"keep my photo for research". Scores are stored with a random ID, no names.
"""

import base64
import csv
import io
import os
import socket
import time
import uuid
from datetime import datetime

from flask import Flask, request, redirect, render_template_string, make_response, send_file, Response
from PIL import Image, ImageDraw, ImageOps

import json
from looppilot_photo import analyse, is_phone, camera_from_browser
import looppilot_ai as ai

HERE = os.path.dirname(os.path.abspath(__file__))
UPLOADS = os.path.join(HERE, "uploads_tmp")
KEPT = os.path.join(HERE, "study_photos")
LOG = os.path.join(HERE, "study_log.csv")
SURVEY = os.path.join(HERE, "study_survey.csv")
os.makedirs(UPLOADS, exist_ok=True)
os.makedirs(KEPT, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 60 * 1024 * 1024    # only reached if the phone could not shrink the photo

# Public link protection: testers need ACCESS_CODE once; /results needs ADMIN_CODE.
# Set them before starting, e.g.  setx LOOPPILOT_ACCESS_CODE "photo2026"  and  setx LOOPPILOT_ADMIN_CODE "something-secret"
ACCESS_CODE = os.getenv("LOOPPILOT_ACCESS_CODE", "").strip()
DAILY_AI_LIMIT = int(os.getenv("LOOPPILOT_DAILY_LIMIT", "300"))   # AI analyses per day; after that: measured tips only
_ai_count = {"day": "", "n": 0}


def ai_allowed_today():
    today = datetime.now().strftime("%Y-%m-%d")
    if _ai_count["day"] != today:
        _ai_count["day"], _ai_count["n"] = today, 0
    if _ai_count["n"] >= DAILY_AI_LIMIT:
        return False
    _ai_count["n"] += 1
    return True
ADMIN_CODE = os.getenv("LOOPPILOT_ADMIN_CODE", "")

GATE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>LoopPilot</title><style>body{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#f6f5f2;margin:0}
.c{max-width:420px;margin:60px auto;background:#fff;border-radius:14px;padding:22px}input,button{font-size:18px;padding:12px;width:100%;box-sizing:border-box;margin-top:10px;border-radius:10px;border:1px solid #ccc}
button{background:#1f6feb;color:#fff;border:0}</style></head><body><form class="c" method="get" action="/">
<h2>📸 LoopPilot</h2><p>请输入访问码 / Enter the access code</p>
<input name="code" autocomplete="off" required>{% if bad %}<p style="color:#b42318">✗</p>{% endif %}<button>OK</button></form></body></html>"""


@app.before_request
def gate():
    path = request.path
    if path.startswith("/results") or path == "/survey.csv":
        local = request.remote_addr == "127.0.0.1" and not request.headers.get("X-Forwarded-For")
        if not (local or (ADMIN_CODE and request.args.get("admin") == ADMIN_CODE)):
            return ("Results are only visible on the laptop (http://127.0.0.1:5000/results) "
                    "or with ?admin=<admin code>.", 403)
        return None
    if not ACCESS_CODE or request.cookies.get("access") == ACCESS_CODE:
        return None
    if request.args.get("code", "").strip() == ACCESS_CODE:
        resp = redirect(path)
        resp.set_cookie("access", ACCESS_CODE, max_age=86400 * 7)
        return resp
    return render_template_string(GATE, bad=bool(request.args.get("code"))), 401

T = {
    "en": {"title": "LoopPilot - AI photography coach", "lead": "Take a photo, get ONE tip, retake, see your score go up.",
           "consent": "I agree to take part in the LoopPilot test. My scores are saved anonymously (no name).",
           "keep": "Also keep my photo for research.",
           "choose": "Take or choose a photo", "go": "Coach me", "score": "Photo score", "tech": "Technical", "comp": "Composition", "first": "Try this first",
           "why": "Why", "good": "What you did well", "scene": "LoopPilot sees", "also": "Also",
           "retake": "Retake using the tip", "finish": "Finish (3 quick questions)",
           "before_after": "Before -> after", "details": "Measured details", "no_ai": "AI is offline: showing measured tips only.",
           "wait": "Analysing... (about 10 seconds)", "none": "No problems found. Nice photo!",
           "q1": "How useful was the tip?", "q2": "How easy was it to understand?", "q3": "Would you use LoopPilot again?",
           "yes": "Yes", "no": "No", "send": "Send", "thanks": "Thank you! Your answers help us improve LoopPilot.",
           "again": "Start again", "need_consent": "Please tick the agreement box first.",
           "tech_ok": "Technically fine (exposure, focus, tilt, grain). The tip below is about composition.",
           "tagline": "Your pocket photo coach", "s1": "Take a photo", "s2": "Get ONE clear tip",
           "s3": "Retake & see your score rise", "pick": "Tap to take or choose a photo",
           "picked": "Photo ready - tap Coach me", "privacy": "Photos are deleted right after analysis unless you choose to keep them. No names are stored.",
           "made": "Made by an NWPU student team · OPC 3.0",
           "slow": "Slow network... still working, please keep this page open.",
           "steps": ["Looking at your photo...", "Measuring light and sharpness...", "Writing your tip..."],
           "before": "Before", "after": "After", "your_strip": "Your photo strip",
           "s4": "AI reads the scene", "s5": "Measures light & focus", "s6": "Praises what works",
           "hint": "JPG / PNG / HEIC · any size", "opt": "optional",
           "shoot": "Take photo", "album": "Choose from album", "save": "Save photo",
           "save_hint": "In WeChat? Tap Save, then long-press the photo.", "wx_save": "Long-press the photo → Save image", "wx_close": "Tap outside the photo to close", "retake_cam": "Retake with camera",
           "retake_album": "or choose from album",
           "next": "Next shot, try this", "more": "More details", "tech_full": "Technically perfect · tip is about composition",
           "answer_all": "Please answer all 3 questions.", "sending": "Sending...", "working": "Analysing...", "fail": "Upload failed - please check your network and try again. For very large photos, try a normal-size photo or a screenshot."},
    "zh": {"title": "LoopPilot - AI 摄影教练", "lead": "拍一张照片，获得一条建议，重拍，看分数提高。",
           "consent": "我同意参加 LoopPilot 测试。我的分数将匿名保存（不记录姓名）。",
           "keep": "同时保留我的照片用于研究。",
           "choose": "拍照或选择照片", "go": "开始指导", "score": "照片得分", "tech": "技术", "comp": "构图", "first": "先试试这个",
           "why": "原因", "good": "你做得好的地方", "scene": "LoopPilot 看到", "also": "另外",
           "retake": "按建议重拍", "finish": "完成（3个小问题）",
           "before_after": "重拍前 -> 重拍后", "details": "测量数据", "no_ai": "AI 暂时离线：只显示测量建议。",
           "wait": "分析中……（约10秒）", "none": "没有发现问题，拍得很好！",
           "q1": "这条建议有用吗？", "q2": "建议容易理解吗？", "q3": "你还会再用 LoopPilot 吗？",
           "yes": "会", "no": "不会", "send": "提交", "thanks": "谢谢！你的回答会帮助我们改进 LoopPilot。",
           "again": "重新开始", "need_consent": "请先勾选同意。",
           "tech_ok": "技术上没有问题（曝光、清晰度、水平、噪点）。下面的建议是关于构图的。",
           "tagline": "你的随身 AI 摄影教练", "s1": "拍一张照片", "s2": "获得一条关键建议",
           "s3": "重拍，看分数提高", "pick": "点击拍照或选择照片",
           "picked": "照片已选好，点击「开始指导」", "privacy": "照片分析后立即删除（除非你选择保留），不记录姓名。",
           "made": "西北工业大学学生团队 · OPC 3.0",
           "slow": "网络有点慢……还在分析，请不要关闭页面。",
           "steps": ["正在看你的照片…", "正在测量光线和清晰度…", "正在写建议…"],
           "before": "重拍前", "after": "重拍后", "your_strip": "你的照片胶片",
           "s4": "AI 看懂画面", "s5": "测量光线与清晰度", "s6": "告诉你哪里拍得好",
           "hint": "支持 JPG / PNG / HEIC，任意大小", "opt": "可选",
           "shoot": "拍照", "album": "从相册选择", "save": "保存照片",
           "save_hint": "在微信里？点保存后长按照片即可。", "wx_save": "长按照片 → 保存图片", "wx_close": "点击空白处关闭", "retake_cam": "按建议重拍（打开相机）",
           "retake_album": "或从相册选择",
           "next": "下一张这样拍", "more": "更多细节", "tech_full": "技术满分 · 建议关于构图",
           "answer_all": "请回答全部 3 个问题。", "sending": "提交中…", "working": "分析中…", "fail": "上传失败，请检查网络后重试。照片过大时，可以换一张普通尺寸的照片或截图。"},
}

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="theme-color" content="#0e0e10"><title>{{t.title}}</title>
<style>
 :root{--bg:#0e0e10;--card:#17171b;--card2:#1e1e23;--line:#2c2c33;--text:#f1eee8;--muted:#9a958c;--amber:#e8b04a;
       --holes:#e6e2d9;--good:#4ade80;--bad:#f87171;color-scheme:dark}
 *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
 body{margin:0;min-height:100vh;color:var(--text);font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
      background:radial-gradient(120% 60% at 50% 0%,#1b1b20 0%,var(--bg) 60%)}
 .wrap{max-width:520px;margin:0 auto;padding:0 18px 36px;overflow:hidden}
 .top{display:flex;align-items:center;justify-content:space-between;padding:20px 0 2px}
 .brand{display:flex;align-items:center;gap:10px;font-size:22px;font-weight:800;letter-spacing:-.01em}
 .logo{width:36px;height:36px;border-radius:9px;background:var(--text);color:var(--bg);display:grid;place-items:center}
 .tagline{margin:4px 0 14px 46px;font-size:13.5px;color:var(--muted)}
 .lang a{color:var(--text);text-decoration:none;margin-left:6px;padding:5px 11px;border-radius:20px;border:1px solid var(--line);font-size:12px}
 .lang a.on{background:var(--text);color:var(--bg);border-color:var(--text)}
 /* looping film reel */
 .reel{position:relative;overflow:hidden;margin:10px -18px 6px;background:#050506;
       box-shadow:0 0 0 1px #222,0 12px 28px rgba(0,0,0,.5)}
 .reel:before,.reel:after{content:"";position:absolute;top:0;bottom:0;width:36px;z-index:2;pointer-events:none}
 .reel:before{left:0;background:linear-gradient(90deg,#050506,transparent)} .reel:after{right:0;background:linear-gradient(270deg,#050506,transparent)}
 .track{position:relative;display:flex;width:max-content;padding:22px 0 8px;animation:roll 48s linear infinite}
 .track:before,.track:after{content:"";position:absolute;left:0;right:0;height:9px;
       background:repeating-linear-gradient(90deg,transparent 0 4px,var(--holes) 4px 13px,transparent 13px 18px)}
 .track:before{top:7px} .track:after{bottom:6px}
 @keyframes roll{from{transform:translateX(0)}to{transform:translateX(-50%)}}
 @media (prefers-reduced-motion:reduce){.track{animation:none}}
 .cell{flex:none;width:162px;padding-right:8px}
 .mk{font:9.5px Menlo,Consolas,monospace;letter-spacing:.12em;color:var(--amber);opacity:.85;padding:5px 2px 12px;white-space:nowrap}
 .frame{position:relative;aspect-ratio:4/3;overflow:hidden;border-radius:2px;color:#fff;display:flex;flex-direction:column;
        align-items:center;justify-content:center;gap:6px;text-align:center;font-size:12.5px;line-height:1.3;padding:6px}
 .f1{background:linear-gradient(160deg,#8b6e52,#3c2f25)} .f2{background:linear-gradient(160deg,#c49a5a,#6b4a2b)}
 .f3{background:linear-gradient(160deg,#5c6f64,#25302b)} .f4{background:linear-gradient(160deg,#5b6b86,#262d3b)}
 .f5{background:linear-gradient(160deg,#b9824e,#4d3321)} .f6{background:linear-gradient(160deg,#8a5a6a,#3a2530)}
 .frame .n{position:absolute;top:5px;left:7px;font:10px Menlo,Consolas,monospace;letter-spacing:.08em;opacity:.85;z-index:1}
 .frame.pic{padding:0;justify-content:flex-end;background:#222}
 .frame.pic .bg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
 .frame.pic .bg.soft{filter:blur(2.6px) saturate(.85) brightness(.85);transform:scale(1.08)}
 .frame.pic .cap{position:relative;z-index:1;width:100%;display:flex;align-items:center;justify-content:center;gap:6px;
        padding:18px 6px 7px;font-size:12px;font-weight:700;background:linear-gradient(transparent,rgba(0,0,0,.72))}
 .frame.pic .cap svg{width:16px;height:16px;flex:none}
 .frame.pic .state{position:absolute;top:5px;right:6px;z-index:1;font:700 9.5px -apple-system,sans-serif;letter-spacing:.04em;
        padding:2px 6px;border-radius:10px;background:rgba(0,0,0,.45)}
 .frame.pic .state.after{background:var(--amber);color:#1a1408}
 /* static film strips (results) */
 .film{position:relative;background:#050506;padding:22px 8px 34px;box-shadow:0 0 0 1px #222,0 10px 24px rgba(0,0,0,.5);margin:16px 0}
 .film:before,.film:after{content:"";position:absolute;left:6px;right:6px;height:9px;
      background:repeating-linear-gradient(90deg,var(--holes) 0 9px,transparent 9px 18px)}
 .film:before{top:7px} .film:after{bottom:7px}
 .film.r{margin-right:-30px;margin-left:14px} .film.l{margin-left:-30px;margin-right:14px}
 .film.l .edge{left:42px} .film.r .edge{right:42px}
 .frames{display:grid;grid-template-columns:repeat(3,1fr);gap:6px} .frames.two{grid-template-columns:1fr 1fr}
 .frame.photo{aspect-ratio:3/4;padding:0;background:#222}
 .frame.photo img{width:100%;height:100%;object-fit:cover;display:block}
 .frame .tag{position:absolute;left:0;right:0;bottom:0;padding:16px 6px 6px;font-weight:800;font-size:13px;
        background:linear-gradient(transparent,rgba(0,0,0,.75))}
 .edge{display:flex;justify-content:space-between;font:9.5px Menlo,Consolas,monospace;letter-spacing:.12em;color:var(--amber);
       position:absolute;left:12px;right:12px;bottom:19px;opacity:.85}
 .card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin:14px 0}
 /* viewfinder photo picker */
 .pick{position:relative;display:flex;flex-direction:column;align-items:center;gap:6px;padding:30px 14px 26px;cursor:pointer;
       text-align:center;border-radius:10px;background:var(--card2);
       background-image:linear-gradient(var(--text),var(--text)),linear-gradient(var(--text),var(--text)),
         linear-gradient(var(--text),var(--text)),linear-gradient(var(--text),var(--text)),
         linear-gradient(var(--text),var(--text)),linear-gradient(var(--text),var(--text)),
         linear-gradient(var(--text),var(--text)),linear-gradient(var(--text),var(--text));
       background-size:22px 2px,2px 22px,22px 2px,2px 22px,22px 2px,2px 22px,22px 2px,2px 22px;
       background-position:12px 12px,12px 12px,calc(100% - 12px) 12px,calc(100% - 12px) 12px,
         12px calc(100% - 12px),12px calc(100% - 12px),calc(100% - 12px) calc(100% - 12px),calc(100% - 12px) calc(100% - 12px);
       background-repeat:no-repeat}
 .pick .ring{width:60px;height:60px;border-radius:50%;border:1.5px solid var(--line);display:grid;place-items:center;
             color:var(--amber);background:#121215;margin-bottom:4px}
 .pick .title{font-size:16px;font-weight:700} .pick .hint{font-size:12.5px;color:var(--muted)}
 .pick img{max-width:100%;max-height:240px;border-radius:4px;display:none}
 input[type=file]{display:none}
 .two{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:12px}
 .btn.small{margin-top:0;padding:12px 8px;font-size:14.5px}
 .hint2{text-align:center;font-size:12.5px;color:var(--muted);margin:8px 0 0}
 .sbox{position:absolute;border:2px solid #ffd60a;border-radius:2px;pointer-events:none}
 .frame.photo{position:relative}
 /* film strips running behind the upload card */
 .filmcard{position:relative;overflow:hidden;isolation:isolate;padding:16px 14px}
 .filmcard>*:not(.bgfilm){position:relative;z-index:1}
 .bgfilm{position:absolute;top:0;left:0;right:0;bottom:0;z-index:0;pointer-events:none;display:flex;flex-direction:column;
         justify-content:space-around;padding:6px 0}
 .strip{height:92px;background:#060607;overflow:hidden;box-shadow:0 0 0 1px #1d1d21}
 .run{position:relative;display:flex;width:max-content;height:100%;padding:15px 0;animation:roll 70s linear infinite}
 .strip.rev .run{animation-direction:reverse}
 .run:before,.run:after{content:"";position:absolute;left:0;right:0;height:7px;opacity:.55;
       background:repeating-linear-gradient(90deg,transparent 0 4px,var(--holes) 4px 12px,transparent 12px 17px)}
 .run:before{top:4px} .run:after{bottom:4px}
 .bf{flex:none;width:90px;height:100%;margin-right:6px;overflow:hidden;border-radius:2px;background:#1a1a1d}
 .bf img{width:100%;height:100%;object-fit:cover;display:block;opacity:.6}
 .bf img.cb{filter:blur(6px);transform:scale(1.2)}
 @media (prefers-reduced-motion:reduce){.run{animation:none}}
 .filmcard .pick{background-color:rgba(19,19,23,.74)}
 /* camera-style controls: album | shutter | film counter */
 .ctrl{display:grid;grid-template-columns:1fr auto 1fr;align-items:center;gap:8px;margin-top:14px;padding:12px 6px;
       border-radius:14px;background:rgba(12,12,15,.86);border:1px solid var(--line)}
 .ctrl .side{display:flex;flex-direction:column;align-items:center;gap:6px;font-size:12px;color:var(--muted);text-align:center;cursor:pointer}
 .thumb{width:50px;height:50px;border-radius:11px;border:1.5px solid var(--text);display:grid;place-items:center;overflow:hidden;
        color:var(--text);background:#1b1b1f}
 .thumb img{width:100%;height:100%;object-fit:cover;display:block}
 .shutter{display:flex;flex-direction:column;align-items:center;gap:7px;cursor:pointer;font-size:13.5px;font-weight:800}
 .sh{width:78px;height:78px;border-radius:50%;border:3px solid var(--text);padding:5px;display:block}
 .sh>span{display:grid;place-items:center;width:100%;height:100%;border-radius:50%;background:var(--text);color:var(--bg);transition:transform .1s}
 .shutter:active .sh>span{transform:scale(.88)}
 .ctrl .cnt{cursor:default}
 .exp{font:800 24px Menlo,Consolas,monospace;color:var(--amber);line-height:1} .exp small{font-size:9px;margin-left:2px;letter-spacing:.1em}
 .cnt .fl{font:9px Menlo,Consolas,monospace;letter-spacing:.12em}
 .filmcard .opts{background:rgba(14,14,17,.9)}
 .filmcard .hint2,.filmcard .status,.filmcard .err{background:rgba(10,10,12,.85);border-radius:8px;padding:4px 8px}
 .opts{margin-top:14px;border:1px solid var(--line);border-radius:10px;overflow:hidden}
 label.chk{display:flex;gap:12px;align-items:flex-start;padding:12px 14px;font-size:13.5px;line-height:1.45;color:var(--text);cursor:pointer}
 label.chk+label.chk{border-top:1px solid var(--line)}
 label.chk input{width:18px;height:18px;margin:1px 0 0;accent-color:var(--amber);flex:none}
 label.chk .o{margin-left:auto;font-size:11px;color:var(--muted);border:1px solid var(--line);border-radius:20px;padding:1px 8px;white-space:nowrap}
 .btn{display:flex;align-items:center;justify-content:center;gap:8px;width:100%;padding:15px;border:0;border-radius:12px;
      font-size:16px;font-weight:800;margin-top:14px;color:var(--bg);background:var(--text);text-decoration:none;cursor:pointer;
      transition:transform .08s,opacity .2s}
 .btn:active{transform:scale(.98);opacity:.85} .btn[disabled]{opacity:.55}
 .btn.alt{background:transparent;color:var(--text);border:1.5px solid var(--line)}
 .label{font-size:12px;color:var(--muted);display:flex;align-items:center;gap:6px;text-transform:uppercase;letter-spacing:.06em}
 .score{font-size:50px;font-weight:800;line-height:1.05;margin-top:4px;letter-spacing:-.02em}
 .score small{font-size:20px;color:var(--muted);font-weight:700}
 .delta{font-size:15px;font-weight:700;margin-top:4px} .up{color:var(--good)} .down{color:var(--bad)}
 .pill{display:inline-block;margin-top:10px;font-size:12px;color:var(--amber);border:1px solid #4a3c22;background:#1f1a12;
       padding:4px 10px;border-radius:20px}
 .subs{display:flex;gap:18px;margin-top:10px;font-size:13.5px;color:var(--muted)} .subs b{color:var(--text);font-size:15px}
 .issues{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
 .issues span{font-size:12px;color:var(--amber);border:1px solid #4a3c22;background:#1f1a12;padding:3px 9px;border-radius:20px}
 .tip{font-size:19px;font-weight:800;margin:8px 0 6px;line-height:1.45}
 .why{color:var(--muted);font-size:14px;line-height:1.5}
 .good{display:flex;gap:8px;align-items:flex-start;border-left:3px solid var(--amber);background:var(--card2);padding:9px 12px;
       margin-top:14px;font-size:14px;line-height:1.45}
 .good svg{flex:none;margin-top:1px;color:var(--amber)}
 .caption{font-size:13px;color:var(--muted);margin:0}
 details{font-size:13px;color:var(--muted);margin-top:10px} summary{cursor:pointer;color:var(--text);font-weight:700}
 .foot{display:flex;gap:6px;justify-content:center;align-items:flex-start;color:var(--muted);font-size:12px;margin-top:16px;
       text-align:center;line-height:1.5}
 .status{display:none;text-align:center;color:var(--amber);font-size:14px;font-weight:700;margin-top:12px}
 .dots:after{content:"";animation:d 1.2s steps(4) infinite}
 @keyframes d{0%{content:""}25%{content:"."}50%{content:".."}75%{content:"..."}}
 .q{font-weight:800;margin:16px 0 8px}
 .rate{display:flex;gap:8px}
 .rate button{flex:1;padding:11px 0;border:1.5px solid var(--line);border-radius:10px;background:var(--card2);font-size:15px;
              font-weight:700;color:var(--text);transition:transform .08s}
 .rate button:active{transform:scale(.95)} .rate button.on{background:var(--text);border-color:var(--text);color:var(--bg)}
 .err{color:var(--bad);font-size:13.5px;text-align:center;margin-top:10px;display:none}
 .done{text-align:center} .done svg{color:var(--amber)}
 .ba{display:none}
</style></head><body><div class="wrap">
<div class="top"><div class="brand"><div class="logo">{{ic.logo|safe}}</div>LoopPilot</div>
 <div class="lang"><a href="/?lang=zh" class="{{'on' if lang=='zh'}}">中文</a><a href="/?lang=en" class="{{'on' if lang=='en'}}">EN</a></div></div>
<p class="tagline">{{t.tagline}}</p>
{% if page == "start" %}
 <div class="reel" aria-hidden="true"><div class="track">
   {% set reel = [("01",ic.camera,t.s1),("02",ic.eye,t.s4),("03",ic.sun,t.s5),
                  ("04",ic.bulb,t.s2),("05",ic.heart2,t.s6),("06",ic.trend,t.s3)] %}
   {% for half in [0,1] %}{% for n,icon,txt in reel %}{% set img = reel_imgs[loop.index0 % reel_imgs|length] %}{% for soft in [true,false] %}
     <div class="cell"><div class="frame pic"><img class="bg{{' soft' if soft}}" src="{{ img }}" alt="">
       <span class="n">{{n}}{{'A' if soft else 'B'}}</span><div class="cap">{{icon|safe}}<span>{{txt}}</span></div>
       <span class="state{{' after' if not soft}}">{{ t.before if soft else t.after }}</span></div>
     <div class="mk">LOOPPILOT 400 ▸ {{n}}{{'A' if soft else 'B'}}</div></div>{% endfor %}{% endfor %}{% endfor %}
 </div></div>
 {% if prev is not none %}<div class="card" style="display:flex;align-items:center;gap:8px;padding:13px 16px;color:var(--amber)">{{ic.redo|safe}}
  <b style="color:var(--text)">{{t.retake}}</b><span class="label" style="margin-left:auto">{{t.score}} {{prev}}</span></div>{% endif %}
 <form class="card filmcard" id="f" method="post" action="/analyze" enctype="multipart/form-data">
  <div class="bgfilm" aria-hidden="true">{% for row in range(5) %}<div class="strip{{' rev' if row % 2}}"><div class="run" style="animation-duration:{{ [72,58,84,64,78][row] }}s">
   {% for half in [0,1] %}{% for k in range(8) %}{% set img = blur_imgs[(k*3 + row*5) % blur_imgs|length] %}<div class="bf"><img src="{{img}}" alt=""{% if img.startswith('data:') %} class="cb"{% endif %}></div>{% endfor %}{% endfor %}
  </div></div>{% endfor %}</div>
  <label class="pick" for="photo"><img id="pv" alt=""><span id="cam" class="ring">{{ic.shutter|safe}}</span>
   <span id="pt" class="title">{{t.pick}}</span><span class="hint">{{t.hint}}</span></label>
  <input type="file" id="photo" name="photo" accept="image/*">
  <input type="file" id="camera" accept="image/*" capture="environment">
  <div class="ctrl">
   <label class="side" for="photo"><span class="thumb" id="th">{{ic.image_s|safe}}</span><span>{{t.album}}</span></label>
   <label class="shutter" for="camera"><span class="sh"><span>{{ic.camera|safe}}</span></span><span>{{t.shoot}}</span></label>
   <div class="side cnt"><span class="exp">{{ '%02d' % ((prev is not none) + 1) }}<small>/36</small></span><span class="fl">LOOPPILOT 400</span></div>
  </div>
  {% if not consented %}
   <div class="opts">
    <label class="chk"><input type="checkbox" name="consent" value="1"><span>{{t.consent}}</span></label>
    <label class="chk"><input type="checkbox" name="keep" value="1"><span>{{t.keep}}</span><span class="o">{{t.opt}}</span></label>
   </div>
  {% endif %}
  {% if error %}<p class="down" style="font-size:14px">{{error}}</p>{% endif %}
  <button class="btn" id="go" type="submit">{{ic.spark|safe}} {{t.go}}</button>
  <p id="w" class="status"><span id="wt">{{t.working}}</span><span class="dots"></span></p>
  <p id="err" class="err"></p>
 </form>
 <p class="foot">{{ic.lock|safe}}<span>{{t.privacy}}<br>{{t.made}}</span></p>
 <script>
 var T={{ {"picked":t.picked,"slow":t.slow,"fail":t.fail,"steps":t.steps,"need":t.need_consent,"choose":t.pick,"wx_save":t.wx_save,"wx_close":t.wx_close}|tojson }};
 function readExif(buf){
  try{
   var v=new DataView(buf); if(v.getUint16(0)!==0xFFD8) return null;
   var off=2;
   while(off<v.byteLength-10){
    var m=v.getUint16(off), len=v.getUint16(off+2);
    if(m===0xFFE1 && v.getUint32(off+4)===0x45786966) return parseTiff(v, off+10);
    if((m&0xFF00)!==0xFF00 || m===0xFFDA) break;
    off+=2+len;
   }
  }catch(e){}
  return null;
 }
 function parseTiff(v,t){
  var le=v.getUint16(t)===0x4949, tags={};
  function g16(o){return v.getUint16(o,le)} function g32(o){return v.getUint32(o,le)}
  var sizes={1:1,2:1,3:2,4:4,5:8,7:1,9:4,10:8};
  function ifd(o){
   var n=g16(o);
   for(var i=0;i<n;i++){
    var e=o+2+i*12, tag=g16(e), type=g16(e+2), count=g32(e+4), sz=(sizes[type]||1)*count;
    var d=sz>4? t+g32(e+8) : e+8, val=null;
    try{
     if(type===2){var str='';for(var k=0;k<count-1&&k<80;k++)str+=String.fromCharCode(v.getUint8(d+k));val=str}
     else if(type===3) val=g16(d); else if(type===4) val=g32(d);
     else if(type===5){var den=g32(d+4); val=den? g32(d)/den : null}
     else if(type===10){var dn=v.getInt32(d+4,le); val=dn? v.getInt32(d,le)/dn : null}
    }catch(err){}
    tags[tag]=val;
   }
  }
  ifd(t+g32(t+4));
  if(tags[0x8769]) ifd(t+tags[0x8769]);
  return {make:tags[0x010F],model:tags[0x0110],lens:tags[0xA434],aperture:tags[0x829D],shutter_s:tags[0x829A],
          iso:tags[0x8827],focal_mm:tags[0x920A],focal_35mm:tags[0xA405],flash:tags[0x9209],exposure_comp:tags[0x9204]};
 }
 function drawSmall(src,w,h){
  var s=Math.min(1,2048/Math.max(w,h)), c=document.createElement('canvas');
  c.width=Math.max(1,Math.round(w*s)); c.height=Math.max(1,Math.round(h*s));
  c.getContext('2d').drawImage(src,0,0,c.width,c.height);
  return new Promise(function(ok,bad){c.toBlob(function(b){b?ok(b):bad()},'image/jpeg',0.88)});
 }
 function shrinkWithImg(file){
  return new Promise(function(ok,bad){
   var url=URL.createObjectURL(file), img=new Image();
   img.onload=function(){drawSmall(img,img.naturalWidth,img.naturalHeight).then(function(b){URL.revokeObjectURL(url);ok(b)},bad)};
   img.onerror=function(){URL.revokeObjectURL(url);bad()}; img.src=url;
  });
 }
 function shrink(file){
  if(window.createImageBitmap){
   return createImageBitmap(file,{imageOrientation:'from-image'}).then(function(full){
     var s=Math.min(1,2048/Math.max(full.width,full.height)), w=full.width, h=full.height; if(full.close) full.close();
     return createImageBitmap(file,{imageOrientation:'from-image',resizeWidth:Math.round(w*s),resizeHeight:Math.round(h*s),resizeQuality:'high'})
       .then(function(bmp){return drawSmall(bmp,bmp.width,bmp.height)});
   }).catch(function(){return shrinkWithImg(file)});
  }
  return shrinkWithImg(file);
 }
 function readBuf(file){
  if(file.arrayBuffer) return file.arrayBuffer();
  return new Promise(function(ok,bad){var r=new FileReader(); r.onload=function(){ok(r.result)}; r.onerror=bad; r.readAsArrayBuffer(file)});
 }

 // Upload one photo (shrunk if big, camera data sent along) and show the result page.
 function uploadPhoto(file, fd, ui){
   window.__lpOriginal = file;                       // kept only in this phone's browser, for "Save photo"
   var i=0; ui.status(T.steps[0]);
   var tick=setInterval(function(){i++; if(i<T.steps.length) ui.status(T.steps[i]); else if(i===8) ui.status(T.slow);},3000);
   readBuf(file).then(function(buf){
     var exif=readExif(buf); if(exif) fd.set('exif', JSON.stringify(exif));
     return (file.size>1500000 ? shrink(file) : Promise.resolve(null)).catch(function(){return null});
   }).then(function(small){
     fd.set('photo', small || file, small ? 'photo.jpg' : (file.name || 'photo.jpg'));
     return fetch('/analyze',{method:'POST',body:fd,credentials:'same-origin'});
   }).then(function(r){ if(!r.ok) throw new Error(r.status); return r.text(); }).then(function(html){
     clearInterval(tick); document.open(); document.write(html); document.close(); window.scrollTo(0,0);
   }).catch(function(){ clearInterval(tick); ui.fail(); });
 }
 function canUpload(){ return !!(window.fetch && window.FormData && window.Promise); }
 </script>
 <script>
 var chosen=null;
 function showErr(msg){var e=document.getElementById('err'); e.textContent=msg; e.style.display='block'}
 function pick(f){
   if(!f) return; chosen=f;
   document.getElementById('err').style.display='none';
   document.getElementById('pt').textContent=T.picked;
   var img=document.getElementById('pv');
   if(/^image[/](jpeg|png|webp|gif)$/.test(f.type)){img.src=URL.createObjectURL(f);img.style.display='block';try{document.getElementById('th').innerHTML='<img alt="" src="'+img.src+'">';}catch(e){}document.getElementById('cam').style.display='none';}
 }
 document.getElementById('photo').addEventListener('change', function(){ pick(this.files&&this.files[0]); });
 document.getElementById('camera').addEventListener('change', function(){ pick(this.files&&this.files[0]); });
 document.getElementById('f').addEventListener('submit', function(ev){
   var form=this; ev.preventDefault();
   if(!chosen){showErr(T.choose); return;}
   var c=form.querySelector('input[name=consent]'); if(c && !c.checked){showErr(T.need); return;}
   var go=document.getElementById('go'), w=document.getElementById('w'), wt=document.getElementById('wt');
   if(!canUpload()){ form.submit(); return; }
   go.disabled=true; w.style.display='block'; document.getElementById('err').style.display='none';
   var fd=new FormData(); ['consent','keep'].forEach(function(n){var x=form.querySelector('input[name='+n+']'); if(x&&x.checked) fd.set(n,'1');});
   uploadPhoto(chosen, fd, {status:function(m){wt.textContent=m}, fail:function(){w.style.display='none'; go.disabled=false; showErr(T.fail);}});
 });
 </script>
{% elif page == "result" %}
 <div class="card">
  <div class="label">{{t.score}}</div><div class="score">{{r.score}}<small> /100</small></div>
  {% if r.prev is not none %}<div class="delta {{'up' if r.score >= r.prev else 'down'}}">{{t.before_after}}: {{r.prev}} → {{r.score}}</div>{% endif %}
  {% if r.comp is not none %}<div class="subs"><span>{{t.tech}} <b>{{r.tech}}</b></span><span>{{t.comp}} <b>{{r.comp}}</b></span></div>
   {% if r.comp_issues %}<div class="issues">{% for i in r.comp_issues %}<span>{{i}}</span>{% endfor %}</div>{% endif %}
  {% elif not r.problems and r.main_tip %}<span class="pill">{{t.tech_full}}</span>{% endif %}
 </div>
 <div class="film l ba" id="ba"><div class="frames two">
  <div class="frame photo"><img id="ba1" alt=""><div class="tag">{{t.before}} · <span id="ba1s"></span></div></div>
  <div class="frame photo"><img id="ba2" alt=""><div class="tag">{{t.after}} · {{r.score}}</div></div></div>
  <div class="edge"><span>{{t.your_strip}}</span><span>▸ 2A</span></div></div>
 <div class="card">
  {% if r.main_tip %}<div class="label" style="color:var(--amber)">{{ic.bulb|safe}} {{t.next}}</div><div class="tip">{{r.main_tip}}</div>
   {% if r.why %}<div class="why">{{r.why}}</div>{% endif %}{% else %}<div class="tip">{{t.none}}</div>{% endif %}
  {% if r.praise %}<div class="good">{{ic.heart|safe}}<span>{{r.praise}}</span></div>{% endif %}
  {% if not r.ai_used %}<p class="why" style="margin-top:10px">{{t.no_ai}}</p>{% endif %}
 </div>
 <div class="film r"><div class="frames" style="grid-template-columns:1fr">
  <div class="frame photo" style="aspect-ratio:auto"><img id="cur" src="{{r.preview}}" alt="" style="height:auto">
   {% if r.box %}<div class="sbox" style="left:{{(r.box[0]*100)|round(1)}}%;top:{{(r.box[1]*100)|round(1)}}%;width:{{((r.box[2]-r.box[0])*100)|round(1)}}%;height:{{((r.box[3]-r.box[1])*100)|round(1)}}%"></div>{% endif %}
  </div></div>
  <div class="edge"><span>LOOPPILOT 400</span><span>▸ 1A</span></div></div>
 <a class="btn alt" id="save" href="#" download="LoopPilot.jpg">{{ic.download|safe}} {{t.save}}</a>
 <p class="hint2">{{t.save_hint}}</p>
 <div class="card" style="padding:12px 16px">
  {% if r.scene %}<p class="caption">{{t.scene}}: {{r.scene}}</p>{% endif %}
  <details><summary>{{t.more}}</summary>
   {% if r.also %}<p>{{t.also}}: {{r.also}}</p>{% endif %}
   <pre style="white-space:pre-wrap">{{r.details}}</pre></details></div>
 <input type="file" id="recam" accept="image/*" capture="environment">
 <a class="btn" id="retake" href="/">{{ic.camera|safe}} {{t.retake_cam}}</a>
 <p class="hint2" style="margin-top:8px"><a href="/" style="color:var(--text)">{{t.retake_album}}</a></p>
 <p id="w" class="status"><span id="wt"></span><span class="dots"></span></p>
 <p id="err" class="err"></p>
 <a class="btn alt" href="/survey">{{t.finish}}</a>
 <script>
 var T={{ {"picked":t.picked,"slow":t.slow,"fail":t.fail,"steps":t.steps,"need":t.need_consent,"choose":t.pick,"wx_save":t.wx_save,"wx_close":t.wx_close}|tojson }};
 function readExif(buf){
  try{
   var v=new DataView(buf); if(v.getUint16(0)!==0xFFD8) return null;
   var off=2;
   while(off<v.byteLength-10){
    var m=v.getUint16(off), len=v.getUint16(off+2);
    if(m===0xFFE1 && v.getUint32(off+4)===0x45786966) return parseTiff(v, off+10);
    if((m&0xFF00)!==0xFF00 || m===0xFFDA) break;
    off+=2+len;
   }
  }catch(e){}
  return null;
 }
 function parseTiff(v,t){
  var le=v.getUint16(t)===0x4949, tags={};
  function g16(o){return v.getUint16(o,le)} function g32(o){return v.getUint32(o,le)}
  var sizes={1:1,2:1,3:2,4:4,5:8,7:1,9:4,10:8};
  function ifd(o){
   var n=g16(o);
   for(var i=0;i<n;i++){
    var e=o+2+i*12, tag=g16(e), type=g16(e+2), count=g32(e+4), sz=(sizes[type]||1)*count;
    var d=sz>4? t+g32(e+8) : e+8, val=null;
    try{
     if(type===2){var str='';for(var k=0;k<count-1&&k<80;k++)str+=String.fromCharCode(v.getUint8(d+k));val=str}
     else if(type===3) val=g16(d); else if(type===4) val=g32(d);
     else if(type===5){var den=g32(d+4); val=den? g32(d)/den : null}
     else if(type===10){var dn=v.getInt32(d+4,le); val=dn? v.getInt32(d,le)/dn : null}
    }catch(err){}
    tags[tag]=val;
   }
  }
  ifd(t+g32(t+4));
  if(tags[0x8769]) ifd(t+tags[0x8769]);
  return {make:tags[0x010F],model:tags[0x0110],lens:tags[0xA434],aperture:tags[0x829D],shutter_s:tags[0x829A],
          iso:tags[0x8827],focal_mm:tags[0x920A],focal_35mm:tags[0xA405],flash:tags[0x9209],exposure_comp:tags[0x9204]};
 }
 function drawSmall(src,w,h){
  var s=Math.min(1,2048/Math.max(w,h)), c=document.createElement('canvas');
  c.width=Math.max(1,Math.round(w*s)); c.height=Math.max(1,Math.round(h*s));
  c.getContext('2d').drawImage(src,0,0,c.width,c.height);
  return new Promise(function(ok,bad){c.toBlob(function(b){b?ok(b):bad()},'image/jpeg',0.88)});
 }
 function shrinkWithImg(file){
  return new Promise(function(ok,bad){
   var url=URL.createObjectURL(file), img=new Image();
   img.onload=function(){drawSmall(img,img.naturalWidth,img.naturalHeight).then(function(b){URL.revokeObjectURL(url);ok(b)},bad)};
   img.onerror=function(){URL.revokeObjectURL(url);bad()}; img.src=url;
  });
 }
 function shrink(file){
  if(window.createImageBitmap){
   return createImageBitmap(file,{imageOrientation:'from-image'}).then(function(full){
     var s=Math.min(1,2048/Math.max(full.width,full.height)), w=full.width, h=full.height; if(full.close) full.close();
     return createImageBitmap(file,{imageOrientation:'from-image',resizeWidth:Math.round(w*s),resizeHeight:Math.round(h*s),resizeQuality:'high'})
       .then(function(bmp){return drawSmall(bmp,bmp.width,bmp.height)});
   }).catch(function(){return shrinkWithImg(file)});
  }
  return shrinkWithImg(file);
 }
 function readBuf(file){
  if(file.arrayBuffer) return file.arrayBuffer();
  return new Promise(function(ok,bad){var r=new FileReader(); r.onload=function(){ok(r.result)}; r.onerror=bad; r.readAsArrayBuffer(file)});
 }

 // Upload one photo (shrunk if big, camera data sent along) and show the result page.
 function uploadPhoto(file, fd, ui){
   window.__lpOriginal = file;                       // kept only in this phone's browser, for "Save photo"
   var i=0; ui.status(T.steps[0]);
   var tick=setInterval(function(){i++; if(i<T.steps.length) ui.status(T.steps[i]); else if(i===8) ui.status(T.slow);},3000);
   readBuf(file).then(function(buf){
     var exif=readExif(buf); if(exif) fd.set('exif', JSON.stringify(exif));
     return (file.size>1500000 ? shrink(file) : Promise.resolve(null)).catch(function(){return null});
   }).then(function(small){
     fd.set('photo', small || file, small ? 'photo.jpg' : (file.name || 'photo.jpg'));
     return fetch('/analyze',{method:'POST',body:fd,credentials:'same-origin'});
   }).then(function(r){ if(!r.ok) throw new Error(r.status); return r.text(); }).then(function(html){
     clearInterval(tick); document.open(); document.write(html); document.close(); window.scrollTo(0,0);
   }).catch(function(){ clearInterval(tick); ui.fail(); });
 }
 function canUpload(){ return !!(window.fetch && window.FormData && window.Promise); }
 </script>
 <script>
  // Save: the ORIGINAL full-quality photo if this phone still has it, else the preview.
  try{ var sv=document.getElementById('save'); sv.href=document.getElementById('cur').src; }catch(e){}
  try{
   if(window.__lpOriginal){
     var o=window.__lpOriginal, a=document.getElementById('save');
     a.href=URL.createObjectURL(o);
     var ext=((o.name||'').match(/[.][a-zA-Z0-9]+$/)||['.jpg'])[0];
     var d=new Date(), pad=function(n){return (n<10?'0':'')+n};
     a.setAttribute('download','LoopPilot_'+d.getFullYear()+pad(d.getMonth()+1)+pad(d.getDate())+'_'+pad(d.getHours())+pad(d.getMinutes())+ext);
   }
  }catch(e){}
  // WeChat blocks downloads: show the photo full-screen so it can be long-pressed -> Save.
  (function(){
   if(!/MicroMessenger/i.test(navigator.userAgent)) return;
   var a=document.getElementById('save');
   a.addEventListener('click', function(ev){
     ev.preventDefault();
     var ov=document.createElement('div');
     ov.style.cssText='position:fixed;top:0;left:0;right:0;bottom:0;z-index:9999;background:#000;display:flex;flex-direction:column;align-items:center;justify-content:center;padding:16px';
     ov.innerHTML='<img style="max-width:100%;max-height:78vh;border-radius:6px" alt="">'+
       '<p style="color:#f3c969;font-size:17px;font-weight:600;margin:18px 0 6px">'+T.wx_save+'</p>'+
       '<p style="color:#aaa;font-size:14px;margin:0">'+T.wx_close+'</p>';
     var img=ov.querySelector('img'), o=window.__lpOriginal, fallback=document.querySelector('.photo img, img.ph, .frame img');
     img.src=document.getElementById('cur').src;
     if(o && /jpe?g|png|webp/i.test(o.type||'')){            // full-quality original (HEIC can't show in WeChat)
       var r=new FileReader(); r.onload=function(){ img.src=r.result; }; r.readAsDataURL(o);
     }
     ov.addEventListener('click', function(e){ if(e.target!==img) document.body.removeChild(ov); });
     document.body.appendChild(ov);
   });
  })();
  // Retake: open the rear camera straight away and analyse the new photo automatically.
  (function(){
   var b=document.getElementById('retake'), cam=document.getElementById('recam');
   if(!canUpload()) return;                          // old browser: normal link to the start page
   b.addEventListener('click', function(ev){ ev.preventDefault(); cam.click(); });
   cam.addEventListener('change', function(){
     var f=this.files&&this.files[0]; if(!f) return;
     var w=document.getElementById('w'), wt=document.getElementById('wt'), err=document.getElementById('err');
     b.setAttribute('disabled',''); b.style.opacity=.6; w.style.display='block'; err.style.display='none';
     uploadPhoto(f, new FormData(), {status:function(m){wt.textContent=m},
       fail:function(){w.style.display='none'; b.removeAttribute('disabled'); b.style.opacity=1; err.textContent=T.fail; err.style.display='block';}});
   });
  })();
 </script>
 <script>
  // Before/after strip: the previous photo is kept only in THIS phone's browser (sessionStorage), never on the server.
  try{
   var prevImg=sessionStorage.getItem('lp_prev'), prevScore=sessionStorage.getItem('lp_prev_score');
   var cur=document.getElementById('cur').getAttribute('src');
   {% if r.prev is not none %}
   if(prevImg){document.getElementById('ba1').src=prevImg; document.getElementById('ba2').src=cur;
               document.getElementById('ba1s').textContent=prevScore||'{{r.prev}}'; document.getElementById('ba').style.display='block';}
   {% endif %}
   sessionStorage.setItem('lp_prev', cur); sessionStorage.setItem('lp_prev_score', '{{r.score}}');
  }catch(e){}
 </script>
{% elif page == "survey" %}
 <form class="card" id="sv" method="post" action="/survey">
  <input type="hidden" name="useful" id="useful"><input type="hidden" name="clear" id="clear"><input type="hidden" name="again" id="again">
  <div class="q" style="margin-top:4px">{{t.q1}}</div><div class="rate" data-for="useful">{% for i in range(1,6) %}<button type="button" data-v="{{i}}">{{i}}</button>{% endfor %}</div>
  <div class="q">{{t.q2}}</div><div class="rate" data-for="clear">{% for i in range(1,6) %}<button type="button" data-v="{{i}}">{{i}}</button>{% endfor %}</div>
  <div class="q">{{t.q3}}</div><div class="rate" data-for="again"><button type="button" data-v="yes">{{t.yes}}</button><button type="button" data-v="no">{{t.no}}</button></div>
  <button class="btn" id="send" type="submit">{{t.send}}</button>
  <p class="err" id="serr">{{t.answer_all}}</p>
 </form>
 <script>
  Array.prototype.forEach.call(document.querySelectorAll('.rate'), function(group){
    Array.prototype.forEach.call(group.querySelectorAll('button'), function(b){
      b.addEventListener('click', function(){
        Array.prototype.forEach.call(group.querySelectorAll('button'), function(x){x.className=''});
        b.className='on'; document.getElementById(group.getAttribute('data-for')).value=b.getAttribute('data-v');
        document.getElementById('serr').style.display='none';
      });
    });
  });
  document.getElementById('sv').addEventListener('submit', function(ev){
    if(!document.getElementById('useful').value || !document.getElementById('clear').value || !document.getElementById('again').value){
      ev.preventDefault(); document.getElementById('serr').style.display='block'; return;
    }
    var s=document.getElementById('send'); s.disabled=true; s.textContent={{ t.sending|tojson }};
  });
 </script>
{% elif page == "thanks" %}
 <div class="card done">{{ic.check|safe}}<p>{{t.thanks}}</p></div>
 <a class="btn" href="/new" onclick="try{sessionStorage.removeItem('lp_prev');sessionStorage.removeItem('lp_prev_score')}catch(e){}">{{t.again}}</a>
{% endif %}
</div></body></html>"""


# Built-in reel scenery (drawn by us, no outside images). Put your own photos in a "reel" folder to use them instead.
SCENES = {
 "sunset": '''<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 120'><defs><linearGradient id='s' x1='0' y1='0' x2='0' y2='1'><stop offset='0' stop-color='#3b2a5c'/><stop offset='.55' stop-color='#e0745a'/><stop offset='1' stop-color='#f6c27a'/></linearGradient></defs><rect width='160' height='120' fill='url(#s)'/><circle cx='104' cy='70' r='16' fill='#ffe3a3'/><path d='M0 88 L32 58 L58 80 L88 50 L122 84 L142 66 L160 78 V120 H0Z' fill='#4a3046'/><path d='M0 100 L40 78 L74 96 L110 76 L160 98 V120 H0Z' fill='#2a1c2e'/></svg>''',
 "city": '''<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 120'><defs><linearGradient id='n' x1='0' y1='0' x2='0' y2='1'><stop offset='0' stop-color='#0d1630'/><stop offset='1' stop-color='#33426e'/></linearGradient></defs><rect width='160' height='120' fill='url(#n)'/><g fill='#fff' opacity='.7'><circle cx='20' cy='14' r='.9'/><circle cx='52' cy='24' r='.7'/><circle cx='88' cy='12' r='.8'/><circle cx='132' cy='20' r='.9'/><circle cx='148' cy='8' r='.6'/></g><circle cx='128' cy='28' r='9' fill='#f3e9c6'/><g fill='#141a2e'><rect x='4' y='62' width='20' height='58'/><rect x='26' y='46' width='16' height='74'/><rect x='44' y='70' width='22' height='50'/><rect x='68' y='38' width='18' height='82'/><rect x='88' y='58' width='24' height='62'/><rect x='114' y='50' width='14' height='70'/><rect x='130' y='66' width='26' height='54'/></g><g fill='#f5c76b'><rect x='9' y='70' width='3' height='3'/><rect x='16' y='82' width='3' height='3'/><rect x='30' y='54' width='3' height='3'/><rect x='35' y='70' width='3' height='3'/><rect x='72' y='46' width='3' height='3'/><rect x='78' y='60' width='3' height='3'/><rect x='72' y='78' width='3' height='3'/><rect x='94' y='66' width='3' height='3'/><rect x='103' y='80' width='3' height='3'/><rect x='118' y='58' width='3' height='3'/><rect x='136' y='74' width='3' height='3'/><rect x='146' y='90' width='3' height='3'/></g></svg>''',
 "beach": '''<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 120'><defs><linearGradient id='b' x1='0' y1='0' x2='0' y2='1'><stop offset='0' stop-color='#7cc3ea'/><stop offset='1' stop-color='#d8f0fb'/></linearGradient></defs><rect width='160' height='120' fill='url(#b)'/><circle cx='36' cy='28' r='11' fill='#fff3c4'/><rect y='62' width='160' height='26' fill='#2f8fbf'/><path d='M0 66 Q20 62 40 66 T80 66 T120 66 T160 66 V70 H0Z' fill='#9bd8f2'/><path d='M0 86 Q50 76 100 84 T160 80 V120 H0Z' fill='#f0d9a6'/><path d='M120 86 q4 -26 14 -34' stroke='#5b4330' stroke-width='3' fill='none'/><path d='M134 52 q-14 -4 -22 4 M134 52 q12 -6 20 0 M134 52 q-4 -12 -14 -14 M134 52 q2 -12 12 -14' stroke='#2f7a4a' stroke-width='3' fill='none' stroke-linecap='round'/></svg>''',
 "forest": '''<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 120'><defs><linearGradient id='f' x1='0' y1='0' x2='0' y2='1'><stop offset='0' stop-color='#cfe6d2'/><stop offset='1' stop-color='#7fae8a'/></linearGradient></defs><rect width='160' height='120' fill='url(#f)'/><g fill='#4f7f5c'><path d='M10 96 L24 44 L38 96Z'/><path d='M50 96 L66 34 L82 96Z'/><path d='M100 96 L114 48 L128 96Z'/><path d='M132 96 L146 40 L160 96Z'/></g><g fill='#2d5239'><path d='M28 104 L44 50 L60 104Z'/><path d='M78 104 L92 42 L106 104Z'/><path d='M118 104 L132 60 L146 104Z'/></g><rect y='100' width='160' height='20' fill='#3e6a49'/><path d='M60 120 Q80 104 100 120Z' fill='#c9b58a'/></svg>''',
 "lake": '''<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 120'><defs><linearGradient id='l' x1='0' y1='0' x2='0' y2='1'><stop offset='0' stop-color='#f4c9c4'/><stop offset='1' stop-color='#fbe7d3'/></linearGradient><linearGradient id='w' x1='0' y1='0' x2='0' y2='1'><stop offset='0' stop-color='#d9b4c0'/><stop offset='1' stop-color='#8fa7c4'/></linearGradient></defs><rect width='160' height='68' fill='url(#l)'/><circle cx='80' cy='48' r='13' fill='#fff1dd'/><path d='M0 68 L30 40 L56 62 L84 36 L116 60 L140 44 L160 58 V68Z' fill='#9a8aa8'/><rect y='68' width='160' height='52' fill='url(#w)'/><path d='M0 68 L30 92 L56 74 L84 98 L116 76 L140 90 L160 78 V68Z' fill='#a99bb6' opacity='.55'/><g stroke='#fff' opacity='.6'><path d='M60 84 h40'/><path d='M50 96 h24'/><path d='M96 104 h30'/></g></svg>''',
 "snow": '''<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 120'><rect width='160' height='120' fill='#e9eef3'/><path d='M0 74 Q40 58 80 70 T160 62 V120 H0Z' fill='#ffffff'/><g fill='#8796a3'><path d='M14 74 L22 46 L30 74Z'/><path d='M126 70 L136 40 L146 70Z'/></g><g><rect x='66' y='60' width='4' height='22' fill='#b6342c'/><rect x='92' y='60' width='4' height='22' fill='#b6342c'/><rect x='62' y='56' width='38' height='6' fill='#7a2a24'/><path d='M54 58 Q81 38 108 58 Q81 48 54 58Z' fill='#5a6470'/><path d='M56 56 Q81 40 106 56' stroke='#fff' stroke-width='3' fill='none'/></g><path d='M0 92 Q50 82 100 90 T160 86 V120 H0Z' fill='#f6f9fb'/><g fill='#fff'><circle cx='20' cy='20' r='1.4'/><circle cx='48' cy='34' r='1.1'/><circle cx='104' cy='18' r='1.3'/><circle cx='140' cy='30' r='1.2'/><circle cx='76' cy='26' r='1'/></g></svg>''',
}

REEL_DIR = os.path.join(HERE, "reel")
_reel_cache = {}


def _reel_files():
    try:
        return sorted(f for f in os.listdir(REEL_DIR) if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp")))[:12]
    except OSError:
        return []


def _reel_bytes(f, blur=False):
    """Small JPEG (made once, then kept in memory) for one reel photo; blur=True gives a tiny, very blurry one."""
    path = os.path.join(REEL_DIR, f)
    key = (path, os.path.getmtime(path), blur)
    if key not in _reel_cache:
        img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        img.thumbnail((140, 140) if blur else (360, 360))
        if blur:
            from PIL import ImageFilter
            img = img.filter(ImageFilter.GaussianBlur(7))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=72)
        _reel_cache[key] = buf.getvalue()
    return _reel_cache[key]


def reel_images(blur=False):
    """Addresses for the moving film reel: each photo is a separate small file the phone downloads ONCE and caches."""
    out = []
    for i, f in enumerate(_reel_files()):
        try:
            _reel_bytes(f, blur)
            out.append("/reel/%d.jpg?v=%d%s" % (i, int(os.path.getmtime(os.path.join(REEL_DIR, f))), "&b=1" if blur else ""))
        except Exception:
            continue
    if out:
        return out
    from urllib.parse import quote
    return ["data:image/svg+xml," + quote(svg) for svg in SCENES.values()]


def _svg(body, size=22):
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{body}</svg>')


ICONS = {
    "logo": _svg('<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5l3 7.2M20.5 12l-7.2 3M12 20.5l-3-7.2M3.5 12l7.2-3"/>', 26),
    "camera": _svg('<path d="M4 8h3l2-3h6l2 3h3a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1z"/><circle cx="12" cy="13" r="3.6"/>'),
    "bulb": _svg('<path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-4 10.5c.8.8 1 1.5 1 2.5h6c0-1 .2-1.7 1-2.5A6 6 0 0 0 12 3z"/>'),
    "trend": _svg('<path d="M3 17l6-6 4 4 8-8"/><path d="M15 7h6v6"/>'),
    "redo": _svg('<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>', 20),
    "heart": _svg('<path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z"/>', 18),
    "lock": _svg('<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>', 14),
    "image": _svg('<rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="9" cy="10" r="2"/><path d="M21 16l-5-5-8 8"/>', 34),
    "check": _svg('<circle cx="12" cy="12" r="9"/><path d="M8 12.5l3 3 5-6"/>', 44),
    "eye": _svg('<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="3"/>'),
    "sun": _svg('<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4"/>'),
    "heart2": _svg('<path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z"/>'),
    "shutter": _svg('<circle cx="12" cy="13" r="4"/><path d="M4 8h3l2-3h6l2 3h3a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1z"/>', 26),
    "image_s": _svg('<rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="9" cy="10" r="2"/><path d="M21 16l-5-5-8 8"/>', 20),
    "download": _svg('<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>', 20),
    "spark": _svg('<path d="M12 4l1.8 4.6L18.5 10l-4.7 1.6L12 16l-1.8-4.4L5.5 10l4.7-1.4z"/>', 18),
}


RESULTS = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>LoopPilot study results</title><style>body{font-family:sans-serif;max-width:900px;margin:20px auto;padding:0 14px}
td,th{border-bottom:1px solid #ddd;padding:6px 10px;text-align:left}table{border-collapse:collapse}.big{font-size:26px;font-weight:700}</style></head><body>
<h1>LoopPilot user study</h1>
<p>Participants: <span class="big">{{s.people}}</span> · with a retake: <span class="big">{{s.retakers}}</span> · photos analysed: {{s.photos}} · AI used on {{s.ai_pct}}% of photos</p>
<p>Average score, first photo: <span class="big">{{s.first}}</span> · best retake: <span class="big">{{s.best}}</span>
 · improved: <span class="big">{{s.improved_pct}}%</span> of people who retook</p>
<p>Survey ({{s.n_survey}} answers): useful {{s.useful}}/5 · easy to understand {{s.clarity}}/5 · would use again {{s.again_pct}}%</p>
<h3>Most common first problems</h3><table><tr><th>Problem</th><th>Photos</th></tr>
{% for p, n in s.problems %}<tr><td>{{p}}</td><td>{{n}}</td></tr>{% endfor %}</table>
<p><a href="/results.csv">Download study_log.csv</a> · <a href="/survey.csv">Download study_survey.csv</a></p></body></html>"""


def lang():
    """?lang= wins, then the saved choice, then the phone/browser language (Chinese phones -> zh, others -> en)."""
    l = request.args.get("lang") or request.cookies.get("lang")
    if l in T:
        return l
    best = request.accept_languages.best_match(["zh", "zh-CN", "zh-TW", "en"]) or "en"
    return "zh" if best.startswith("zh") else "en"


def respond(html, **cookies):
    resp = make_response(html)
    resp.set_cookie("lang", lang(), max_age=86400 * 30)
    for k, v in cookies.items():
        resp.set_cookie(k, v, max_age=86400 * 30)
    return resp


def pid():
    return request.cookies.get("pid") or uuid.uuid4().hex[:10]


def read_rows(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_row(path, row):
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


def last_score(p):
    rows = [r for r in read_rows(LOG) if r["participant"] == p]
    return int(rows[-1]["score"]) if rows else None


def preview_with_box(path, box):
    """Clean preview (the subject box is drawn on top in the page, so a long-press saves a clean photo)."""
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((1200, 1200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


# Composition score: the AI only says WHICH problems it sees (fixed list); our code turns them into points,
# so the score is consistent and explainable.
COMP_PENALTY = {"busy_background": 15, "subject_too_small": 15, "subject_cut_off": 15, "awkward_placement": 10,
                "crooked_horizon": 10, "distracting_bright_spot": 10, "no_clear_subject": 20, "subject_blocked": 15}
COMP_NAMES = {"en": {"busy_background": "busy background", "subject_too_small": "subject too small",
                     "subject_cut_off": "subject cut off", "awkward_placement": "awkward placement",
                     "crooked_horizon": "crooked horizon", "distracting_bright_spot": "distracting bright spot",
                     "no_clear_subject": "no clear subject", "subject_blocked": "subject blocked"},
              "zh": {"busy_background": "背景杂乱", "subject_too_small": "主体太小", "subject_cut_off": "主体被裁切",
                     "awkward_placement": "主体位置别扭", "crooked_horizon": "地平线歪斜", "distracting_bright_spot": "亮点抢眼",
                     "no_clear_subject": "没有明确主体", "subject_blocked": "主体被遮挡"}}


def composition_score(seen):
    issues = [i for i in (seen or {}).get("composition_issues") or [] if i in COMP_PENALTY]
    issues = list(dict.fromkeys(issues))                     # no duplicates
    return max(0, 100 - sum(COMP_PENALTY[i] for i in issues)), issues


def run_pipeline(path, l, camera=None):
    """Photo -> AI sees -> engine measures (on the subject) -> AI coaches. Falls back to engine-only."""
    seen, ai_error = None, None
    if ai.ai_available() and not ai_allowed_today():
        ai_error = f"daily AI limit ({DAILY_AI_LIMIT}) reached"
    elif ai.ai_available():
        try:
            seen = ai.see(path, l)
        except Exception as exc:
            ai_error = f"see: {exc}"
    report = analyse(path,
                     subject_box=seen.get("subject_box") if seen else None,
                     subject_name=seen.get("subject") if seen else None,
                     # tilt advice only when the measurement AND the AI agree the camera was crooked
                     lines_should_be_level=(bool(seen.get("lines_should_be_level", True))
                                            and bool(seen.get("camera_tilted", True))) if seen else True,
                     camera=camera)
    phone = is_phone(report["camera"])
    main_tip = why = praise = also = None
    if seen:
        try:
            c = ai.coach_text(report, seen, l, phone)
            main_tip, why, praise = c.get("main_tip"), c.get("why"), c.get("praise")
        except Exception as exc:
            ai_error = f"coach: {exc}"
        extra = [seen.get("composition_tip")] if seen.get("composition_problem") and report["tips"] else []
        if not seen.get("colour_ok", True) and seen.get("colour_note"):
            extra.append(seen["colour_note"])
        also = " ".join(x for x in extra if x) or None
    if not main_tip and report["tips"]:
        _, _, main_tip, why = report["tips"][0]
    if not main_tip and seen and seen.get("composition_tip"):
        main_tip, why = seen["composition_tip"], seen.get("composition_problem")
    m = report["measurements"]
    cam = report["camera"] or {}
    details = "\n".join([
        f"camera: {cam.get('make') or '?'} {cam.get('model') or ''} | shutter {cam.get('shutter_s')} | ISO {cam.get('iso')} | f/{cam.get('aperture')}",
        f"brightness {m['exposure']['mean']} | subject {m['subject_exposure']}",
        f"sharpness {m['sharpness']['sharpest_area']} | tilt {m['tilt']['tilt_deg']} | noise {m['noise']['noise']}",
        "problems: " + (", ".join(p for _, p, _, _ in report["tips"]) or "none"),
    ] + ([f"AI note: {ai_error}"] if ai_error else []))
    tech = report["score"]
    comp, comp_issues = composition_score(seen) if seen else (None, [])
    overall = round(0.6 * tech + 0.4 * comp) if comp is not None else tech
    return {"score": overall, "tech": tech, "comp": comp,
            "comp_issues": [COMP_NAMES[l][i] for i in comp_issues], "main_tip": main_tip, "why": why, "praise": praise or (seen or {}).get("praise"),
            "also": also, "scene": (seen or {}).get("scene"), "ai_used": seen is not None and not ai_error,
            "details": details, "preview": preview_with_box(path, None), "box": (seen or {}).get("subject_box"),
            "problems": [p for _, p, _, _ in report["tips"]], "device": f"{cam.get('make') or ''} {cam.get('model') or ''}".strip(),
            "ai_error": ai_error}


@app.route("/")
def start():
    p = pid()
    return respond(render_template_string(PAGE, ic=ICONS, lang=lang(), reel_imgs=reel_images(), blur_imgs=reel_images(True), page="start", t=T[lang()], prev=last_score(p),
                                          consented=request.cookies.get("consent") == "1", error=None), pid=p)


@app.route("/reel/<int:i>.jpg")
def reel_photo(i):
    files = _reel_files()
    if i >= len(files):
        return ("", 404)
    resp = Response(_reel_bytes(files[i], request.args.get("b") == "1"), mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=604800"
    return resp


@app.route("/new")
def new():
    resp = redirect("/")
    resp.set_cookie("pid", uuid.uuid4().hex[:10], max_age=86400 * 30)
    resp.delete_cookie("consent")
    resp.delete_cookie("keep")
    return resp


@app.route("/analyze", methods=["POST"])
def analyze():
    p, l = pid(), lang()
    consented = request.cookies.get("consent") == "1" or request.form.get("consent") == "1"
    if not consented:
        return respond(render_template_string(PAGE, ic=ICONS, lang=lang(), reel_imgs=reel_images(), blur_imgs=reel_images(True), page="start", t=T[l], prev=last_score(p), consented=False,
                                              error=T[l]["need_consent"]), pid=p)
    keep = request.cookies.get("keep") == "1" or request.form.get("keep") == "1"
    f = request.files.get("photo")
    if not f or not f.filename:
        return redirect("/")
    ext = os.path.splitext(f.filename)[1].lower() or ".jpg"
    if ext not in (".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"):
        ext = ".jpg"
    path = os.path.join(UPLOADS, uuid.uuid4().hex + ext)
    f.save(path)                                     # raw bytes: camera data (EXIF) is kept
    prev = last_score(p)
    started = time.time()
    try:
        camera = camera_from_browser(json.loads(request.form.get("exif") or "null"))
    except (ValueError, TypeError):
        camera = None
    try:
        r = run_pipeline(path, l, camera)
    finally:
        if keep:
            os.replace(path, os.path.join(KEPT, os.path.basename(path)))
        elif os.path.exists(path):
            os.remove(path)
    r["prev"] = prev
    attempt = len([x for x in read_rows(LOG) if x["participant"] == p]) + 1
    append_row(LOG, {"time": datetime.now().isoformat(timespec="seconds"), "participant": p, "attempt": attempt,
                     "score": r["score"], "tech_score": r["tech"], "comp_score": "" if r["comp"] is None else r["comp"],
                     "comp_issues": "; ".join(r["comp_issues"]),
                     "first_problem": r["problems"][0] if r["problems"] else "",
                     "all_problems": "; ".join(r["problems"]), "device": r["device"], "ai_used": int(r["ai_used"]),
                     "scene": r["scene"] or "", "main_tip": r["main_tip"] or "", "seconds": round(time.time() - started, 1),
                     "photo_kept": int(keep)})
    return respond(render_template_string(PAGE, ic=ICONS, lang=lang(), page="result", t=T[l], r=r), pid=p, consent="1", keep="1" if keep else "0")


@app.route("/survey", methods=["GET", "POST"])
def survey():
    l = lang()
    if request.method == "POST":
        append_row(SURVEY, {"time": datetime.now().isoformat(timespec="seconds"), "participant": pid(),
                            "useful": request.form.get("useful"), "clear": request.form.get("clear"),
                            "again": request.form.get("again")})
        return respond(render_template_string(PAGE, ic=ICONS, lang=lang(), page="thanks", t=T[l]))
    return respond(render_template_string(PAGE, ic=ICONS, lang=lang(), page="survey", t=T[l]))


def summary():
    rows, surv = read_rows(LOG), read_rows(SURVEY)
    by = {}
    for r in rows:
        by.setdefault(r["participant"], []).append(int(r["score"]))
    retakers = {k: v for k, v in by.items() if len(v) > 1}
    firsts = [v[0] for v in by.values()]
    bests = [max(v[1:]) for v in retakers.values()]
    improved = sum(max(v[1:]) > v[0] for v in retakers.values())
    probs = {}
    for r in rows:
        if r["attempt"] == "1" and r["first_problem"]:
            probs[r["first_problem"]] = probs.get(r["first_problem"], 0) + 1
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else "-"
    return {"people": len(by), "retakers": len(retakers), "photos": len(rows),
            "ai_pct": round(100 * sum(r["ai_used"] == "1" for r in rows) / len(rows)) if rows else 0,
            "first": avg(firsts), "best": avg(bests),
            "improved_pct": round(100 * improved / len(retakers)) if retakers else "-",
            "n_survey": len(surv), "useful": avg([int(s["useful"]) for s in surv if s["useful"]]),
            "clarity": avg([int(s["clear"]) for s in surv if s["clear"]]),
            "again_pct": round(100 * sum(s["again"] == "yes" for s in surv) / len(surv)) if surv else "-",
            "problems": sorted(probs.items(), key=lambda x: -x[1])}


@app.route("/results")
def results():
    return render_template_string(RESULTS, s=summary())


@app.route("/results.csv")
def results_csv():
    return send_file(LOG, as_attachment=True) if os.path.exists(LOG) else ("no data yet", 404)


@app.route("/survey.csv")
def survey_csv():
    return send_file(SURVEY, as_attachment=True) if os.path.exists(SURVEY) else ("no data yet", 404)


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


if __name__ == "__main__":
    print("\nLoopPilot is running.")
    print("AI:", "ON (key found)" if ai.ai_available() else "OFF - set DASHSCOPE_API_KEY to turn it on")
    print("On this laptop:  http://127.0.0.1:5000")
    for ip in lan_ips():
        print(f"On a phone (same Wi-Fi/hotspot):  http://{ip}:5000")
    print("Study summary:   http://127.0.0.1:5000/results")
    print("Access code:", ACCESS_CODE or "none - anyone with the link can use it")
    print(f"AI limit: {DAILY_AI_LIMIT} photos per day (change with LOOPPILOT_DAILY_LIMIT)")
    print()
    app.run(host="0.0.0.0", port=5000, debug=False)

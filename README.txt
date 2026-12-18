LoopPilot - AI photography coach
================================

FIRST-TIME SETUP (once)
1. Double-click 1_install.bat            -> installs the Python packages.
2. Open Command Prompt (Start -> type cmd -> Enter) and run, with YOUR real values:
       setx DASHSCOPE_API_KEY "sk-your-real-key"
       setx LOOPPILOT_ACCESS_CODE "photo2026"
       setx LOOPPILOT_ADMIN_CODE "your-secret"
   (If your key is an International/Singapore key, also run:
       setx LOOPPILOT_BASE_URL "https://dashscope-intl.aliyuncs.com/compatible-mode/v1" )
3. Close every Command Prompt / PyCharm window so the new settings load.
4. Double-click 2_check_ai.bat           -> must show [OK].

EVERY TIME YOU RUN THE STUDY
1. Double-click 3_start_looppilot.bat    -> must show "AI: ON". Keep the window open.
2. Start cpolar (http, local address 5000) and copy the https link.
3. Send testers: the https link + the access code.
4. Your results: open http://127.0.0.1:5000/results on this laptop.

FILES
  app.py              the web app (phones open it)
  looppilot_photo.py  measures the photo (camera data, exposure, sharpness, tilt, noise)
  looppilot_ai.py     the AI coach (Qwen-VL via Alibaba Cloud Model Studio)
  check_ai.py         tests the AI connection
  study_log.csv / study_survey.csv   created automatically: the study results (keep them!)
  study_photos/       only photos whose owners ticked "keep my photo"

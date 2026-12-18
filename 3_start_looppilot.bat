@echo off
cd /d "%~dp0"
rem No access code: anyone with the link can use LoopPilot (the daily AI limit still protects your credit).
set LOOPPILOT_ACCESS_CODE=
echo Starting LoopPilot. Keep this window OPEN while people use it.
python app.py
pause

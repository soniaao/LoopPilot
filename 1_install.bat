@echo off
cd /d "%~dp0"
echo Installing LoopPilot packages...
python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
echo.
echo Done. You can close this window.
pause

@echo off
chcp 65001 >nul
cd /d %~dp0
echo 正在检查依赖...
python -m pip install -q -r requirements.txt
if not exist "data\demo" python seed.py
echo.
echo   Aria 音乐刮削器  -  http://127.0.0.1:8008
echo   按 Ctrl+C 停止
echo.
python server.py
pause

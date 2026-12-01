@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
if not "%DEEPSEEK_API_KEY%%DASHSCOPE_API_KEY%%PAIBAN_LLM_API_KEY%"=="" goto run
echo LLM: 1 = DeepSeek, 2 = Qwen, Enter = skip (local rules only)
set "P="
set /p P=Choose 1 or 2: 
if "%P%"=="" goto run
set "K="
set /p K=Paste API key and press Enter: 
if "%K%"=="" goto run
if "%P%"=="1" set "DEEPSEEK_API_KEY=%K%"
if "%P%"=="2" set "DASHSCOPE_API_KEY=%K%"
set "K="
cls
:run
echo Tinglan scheduling workbench: http://127.0.0.1:8899/login  (code 11)
echo Close this window to stop.
start "" "http://127.0.0.1:8899/login"
python web\app.py --port 8899
if errorlevel 1 py web\app.py --port 8899
pause

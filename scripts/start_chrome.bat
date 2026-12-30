@echo off
chcp 65001 >nul
if "%CHROME_EXE%"=="" set "CHROME_EXE=C:\Program Files\Google\Chrome\Application\chrome.exe"
if "%PROFILE_DIR%"=="" set "PROFILE_DIR=%LOCALAPPDATA%\ai-collab-chrome-profile"
if "%CDP_PORT%"=="" set "CDP_PORT=9400"
if not exist "%CHROME_EXE%" (
  echo [ERROR] Chrome not found: %CHROME_EXE%
  echo Please set CHROME_EXE to your chrome.exe path.
  pause
  exit /b 1
)
echo Launching isolated AI-Collab Chrome on 127.0.0.1:%CDP_PORT% ...
echo Sign in manually to Gemini / NotebookLM once; your session will persist in %PROFILE_DIR%.
start "" "%CHROME_EXE%" --remote-debugging-port=%CDP_PORT% --remote-allow-origins=* --user-data-dir="%PROFILE_DIR%" --no-first-run --no-default-browser-check "https://gemini.google.com/app"

@echo off
title 轻享 - 退出服务
cd /d "%~dp0"

echo.
echo   ==========================================================
echo    轻享 - 退出服务
echo    （平时用右下角托盘图标右键「退出轻享」更方便，这个是兜底）
echo   ==========================================================
echo.

rem 端口从配置里读，改过端口也能找到
set "QS_PORT=8765"
if exist "%~dp0data\config.json" (
  for /f "usebackq delims=" %%p in (`powershell -NoProfile -Command "try{(Get-Content -Raw '%~dp0data\config.json'|ConvertFrom-Json).port}catch{'8765'}"`) do set "QS_PORT=%%p"
)

echo   正在请轻享自己退出（托盘图标会一起消失）...
powershell -NoProfile -Command "try{Invoke-WebRequest -UseBasicParsing -TimeoutSec 6 -Method Post -ContentType 'application/json' -Body '{}' 'http://127.0.0.1:%QS_PORT%/api/shutdown' | Out-Null}catch{}" >nul 2>&1

rem 等它优雅收尾（最多 10 秒）
for /l %%i in (1,1,10) do (
  if not exist "%~dp0data\lanshare.pid" goto :stopped
  ping -n 2 127.0.0.1 >nul
)

echo   优雅退出没成功，改为强制结束进程...
set "QS_PID="
if exist "%~dp0data\lanshare.pid" set /p QS_PID=<"%~dp0data\lanshare.pid"
if defined QS_PID taskkill /PID %QS_PID% /T /F >nul 2>&1

rem 兜底：找"进程文件位于本文件夹下"的所有进程（不再写死 exe 版本号）
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=(Get-Item -LiteralPath '%~dp0').FullName.TrimEnd([char]92); Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($d, 'OrdinalIgnoreCase') -and $_.Path.ToLower().EndsWith('.exe') } | ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }"

:stopped
ping -n 2 127.0.0.1 >nul
if exist "%~dp0data\lanshare.pid" del /f /q "%~dp0data\lanshare.pid" >nul 2>&1

echo   已退出，服务不再占用文件夹。
echo.
echo   现在可删除整个程序文件夹（选中按 Delete）。
echo   注意：data\share 里的文件会一并删除，删前请先备份。
echo.
pause
exit /b 0

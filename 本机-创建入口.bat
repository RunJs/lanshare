@echo off
chcp 936 >nul 2>&1
title 轻享 - 桌面创建共享文件夹入口
cd /d "%~dp0"

set "QS_SHARE=%~dp0data\share"
if not exist "%QS_SHARE%" mkdir "%QS_SHARE%" >nul 2>&1

echo.
echo   ==========================================================
echo    轻享 - 在桌面创建「轻享共享文件夹」
echo    本机即服务器：桌面图标直达本机共享目录
echo   ==========================================================
echo.
echo   [1/2] 创建桌面快捷方式 ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$N=-join ([char]0x8F7B,[char]0x4EAB,[char]0x5171,[char]0x4EAB,[char]0x6587,[char]0x4EF6,[char]0x5939); $sh=$env:QS_SHARE; $p=Join-Path ([Environment]::GetFolderPath('Desktop')) ($N+'.lnk'); $ws=New-Object -ComObject WScript.Shell; $s=$ws.CreateShortcut($p); $s.TargetPath=$sh; $s.Description=$N; $s.Save(); Write-Host ('  已创建：'+$p)"

echo   [2/2] 打开共享文件夹 ...
echo.
echo   完成。以后只用桌面的「轻享共享文件夹」。
echo   拖进去 = 别人可见可下载；拖出来 = 存到本机。
echo.
explorer "%QS_SHARE%"
ping -n 4 127.0.0.1 >nul
exit /b 0

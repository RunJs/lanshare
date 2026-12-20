@echo off
chcp 936 >nul 2>&1
title 轻享 - 推送到 GitHub
setlocal

rem ===== 如果你的仓库名不是 lanshare，改这一行 =====
set "REPO=lanshare"
set "USER=RunJs"

cd /d "%~dp0"
if not exist app.py (
  echo   找不到 LanShare 目录，请把本文件放在 AIDraft 文件夹里。
  pause
  exit /b 1
)

echo.
echo   ==========================================================
echo    轻享 - 推送到 GitHub
echo    仓库：https://github.com/%USER%/%REPO%
echo   ==========================================================
echo.

git rev-parse --git-dir >nul 2>&1
if errorlevel 1 (
  echo   这里不是 git 仓库，已中止。
  pause
  exit /b 1
)

rem 部分网络访问不到证书吊销服务器，schannel 会报 CRYPT_E_NO_REVOCATION_CHECK
rem 关掉吊销检查（仍校验证书链），只对 github.com 生效
git config --global http.https://github.com/.sslBackend schannel >nul 2>&1
git config --global http.https://github.com/.schannelCheckRevoke false >nul 2>&1

git remote remove origin >nul 2>&1
git remote add origin https://github.com/%USER%/%REPO%.git

echo   正在推送（首次会弹出 GitHub 登录窗口，请点 Authorize）...
echo.
git push -u origin main
if errorlevel 1 goto fail

git push origin v1.0.0
if errorlevel 1 goto fail

echo.
echo   完成！仓库：https://github.com/%USER%/%REPO%
echo   标签 v1.0.0 已推送。
echo.
echo   可选下一步：到 Releases 页面新建 v1.0.0，
echo   把 轻享-v1.0.0.exe 作为附件上传，方便别人直接下载。
echo.
pause
exit /b 0

:fail
echo.
echo   推送失败。请按顺序检查：
echo     1. 是否已在 https://github.com/new 建好空仓库 %REPO%
echo        （不要勾 README / .gitignore / License，保持全空）
echo     2. 仓库名是否与脚本里 REPO 一致（默认 lanshare）
echo     3. 登录弹窗里是否点了取消
echo     4. 若提示输入密码：GitHub 不支持密码，需用 Personal Access Token
echo.
pause
exit /b 1

@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

if not exist "tools\publish_commodity.py" (
  echo 找不到 tools\publish_commodity.py，请在 shushu-s-harmonica 仓库目录内运行本脚本。
  pause
  exit /b 1
)

"%PY%" "tools\publish_commodity.py" %*
set "CODE=%ERRORLEVEL%"
echo.
if "%CODE%"=="0" (
  echo 发布完成。
) else (
  echo 发布未完全成功，退出码 %CODE%，请查看上面的提示。
)
pause
exit /b %CODE%

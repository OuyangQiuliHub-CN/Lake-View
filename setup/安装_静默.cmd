@echo off
chcp 65001 >nul
setlocal
set "SETUP=%~dp0setup\release\Lake View_1.8.2.20261212.exe"
if not exist "%SETUP%" (
  echo 找不到安装包：%SETUP%
  pause
  exit /b 1
)
echo 正在静默安装 Lake View 1.8.2 ...
echo （如需 UAC 提示，请点「是」）
"%SETUP%" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /LOG="%TEMP%\lakeview_install.log"
if errorlevel 1 (
  echo 安装失败，错误码 %errorlevel%，日志：%TEMP%\lakeview_install.log
  pause
  exit /b 1
)
echo 安装完成。
timeout /t 2 >nul

@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

:: 优先使用项目虚拟环境，否则回退到系统 python
if exist "venv\Scripts\python.exe" (
    set "PY=venv\Scripts\python.exe"
) else (
    set "PY=python"
)

echo 使用 Python: %PY%
"%PY%" build.py %*

endlocal
pause

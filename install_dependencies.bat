@echo off
chcp 65001 >nul
echo ==========================================
echo       lake_view 依赖安装脚本
echo ==========================================
echo.

:: 检查 Python 是否安装
python --version >nul 2>&1
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.10 或更高版本
    echo 下载地址: https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [检查] Python 环境正常
echo.

:: 获取脚本所在目录
set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

:: 选择镜像源
echo 请选择 pip 镜像源:
echo   1. 阿里云镜像 (https://mirrors.aliyun.com/pypi/simple/)
echo   2. 清华镜像 (https://pypi.tuna.tsinghua.edu.cn/simple/)
echo   3. 腾讯云镜像 (https://mirrors.cloud.tencent.com/pypi/simple/)
echo   4. 华为云镜像 (https://repo.huaweicloud.com/repository/pypi/simple/)
echo   5. 官方源 (https://pypi.org/simple/)
echo.
set "MIRROR_CHOICE="
set /p MIRROR_CHOICE=请选择 (1-5, 默认1): 

set "PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/"
if "%MIRROR_CHOICE%"=="2" set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple/"
if "%MIRROR_CHOICE%"=="3" set "PIP_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple/"
if "%MIRROR_CHOICE%"=="4" set "PIP_INDEX_URL=https://repo.huaweicloud.com/repository/pypi/simple/"
if "%MIRROR_CHOICE%"=="5" set "PIP_INDEX_URL=https://pypi.org/simple/"

echo [配置] 使用镜像源: %PIP_INDEX_URL%
echo.

:: 创建虚拟环境（可选）
set "CREATE_VENV="
set /p CREATE_VENV=是否创建虚拟环境? (Y/N, 默认N): 
if /i "%CREATE_VENV%"=="Y" (
    echo.
    echo [安装] 正在创建虚拟环境...
    python -m venv venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败
        pause
        exit /b 1
    )

    echo [安装] 正在激活虚拟环境...
    call venv\Scripts\activate.bat

    :: 升级 pip
    echo [安装] 正在升级 pip...
    python -m pip install --upgrade pip -i %PIP_INDEX_URL%
)

echo.
echo [安装] 正在安装依赖包...
echo.
pip install -r requirements.txt -i %PIP_INDEX_URL%

if errorlevel 1 (
    echo.
    echo [错误] 依赖安装失败
    pause
    exit /b 1
)

echo.
echo ==========================================
echo       依赖安装完成！
echo ==========================================
echo.
echo 提示: 运行项目请执行 python viewer.py
echo.
pause

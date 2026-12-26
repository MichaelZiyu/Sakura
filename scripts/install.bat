@echo off
setlocal
chcp 65001 > nul
cd /d "%~dp0.." || exit /b 1
set "PYTHON_EXE=%CD%\runtime\python.exe"
set "PYTHONUTF8=1"
if not defined PIP_INDEX_URL set "PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple"

echo [1/4] 准备 Sakura Python Runtime...
if exist "%PYTHON_EXE%" goto configure
call :host_python scripts\bootstrap_runtime.py
if errorlevel 1 goto failed
goto check_pip

:configure
"%PYTHON_EXE%" scripts\bootstrap_runtime.py
if errorlevel 1 goto failed

:check_pip
"%PYTHON_EXE%" -m pip --version >nul 2>&1
if not errorlevel 1 goto install
echo 正在为嵌入式 Python 安装 pip...
call :host_python -m pip install --disable-pip-version-check --no-warn-script-location --only-binary=:all: --no-deps --no-compile --target "runtime\Lib\site-packages" pip
if errorlevel 1 goto failed

:install
echo [2/4] 安装 Core Python 依赖...
"%PYTHON_EXE%" -m pip install -r requirements.txt --no-warn-script-location
if errorlevel 1 goto failed

echo [3/4] 准备并验证官方插件隔离依赖...
"%PYTHON_EXE%" tools\development_plugin_dependencies.py
if errorlevel 1 goto failed

echo [4/4] 验证 Core 关键依赖...
"%PYTHON_EXE%" -c "import app, harness, yaml, py7zz, PIL; print('[OK] Core dependencies ready')"
if errorlevel 1 goto failed
echo [OK] 安装完成，运行 scripts\start.bat 启动
exit /b 0

:host_python
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m pip --version >nul 2>&1
    if not errorlevel 1 goto use_venv
)
py -3 -m pip --version >nul 2>&1
if not errorlevel 1 goto use_py
python -m pip --version >nul 2>&1
if errorlevel 1 (
    echo [错误] 首次安装需要可用的 Python 3 和 pip，请安装后重试。
    exit /b 1
)
python %*
exit /b %errorlevel%
:use_py
py -3 %*
exit /b %errorlevel%
:use_venv
".venv\Scripts\python.exe" %*
exit /b %errorlevel%

:failed
echo [错误] 安装未完成，请检查上方错误。
exit /b 1

@echo off
setlocal EnableExtensions
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "QT_QPA_PLATFORM=offscreen"
set "PY=.venv-x86\Scripts\python.exe"
if exist "%PY%" goto :build
if /i "%~1"=="--ci" (
    python -m venv .venv-x86 || goto :error
) else (
    py -3.10-32 -m venv .venv-x86 || goto :error
)
:build
"%PY%" -c "import sys,sysconfig; assert sys.version_info[:2]==(3,10) and sysconfig.get_platform()=='win32', 'Install Python 3.10 32-bit'" || goto :error
"%PY%" -m pip install --only-binary=:all: -r requirements-x86.txt || goto :error
"%PY%" -m pip install --no-deps basic-pitch==0.4.0 || goto :error
"%PY%" -m tools.stage_audio || goto :error
"%PY%" -m unittest discover -s tests -v || goto :error
"%PY%" -m PyInstaller --noconfirm --clean --windowed --exclude-module PySide6 --collect-binaries onnxruntime --add-data build/audio_model:core/model --distpath build/packaged-x86 --name HarmonicaPlayer main.py || goto :error
"%PY%" -m tools.package_windows_build --from-build --x86 || goto :error
echo Success. See dist-x86
popd
if /i not "%~1"=="--ci" pause
exit /b 0
:error
echo Build failed. Check Python 3.10 32-bit and the messages above.
popd
if /i not "%~1"=="--ci" pause
exit /b 1

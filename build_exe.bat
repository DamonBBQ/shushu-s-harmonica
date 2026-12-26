@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
set "BUILD_STATUS=1"
pushd "%~dp0" || goto :directory_error

set "BUILD_LOG=build_exe.log"
set "PYTHONUTF8=1"
set "PYTHON_EXE="
set "PYTHON_ARGS="
> "%BUILD_LOG%" echo HarmonicaPlayer Windows x64 build
if errorlevel 1 goto :log_error
echo Build log "%CD%\%BUILD_LOG%"

set "STEP=checking the source folder"
if not exist "main.py" (
    >> "%BUILD_LOG%" echo Extract the full source ZIP before running build_exe.bat.
    goto :failed
)
if not exist "requirements.txt" (
    >> "%BUILD_LOG%" echo requirements.txt is missing. Extract the full source ZIP and try again.
    goto :failed
)
if not exist "tools\package_windows_build.py" (
    >> "%BUILD_LOG%" echo The packaging tool is missing. Download and extract the latest full source ZIP.
    goto :failed
)

set "STEP=finding Windows x64 Python"
if exist ".venv\Scripts\python.exe" call :try_python ".venv\Scripts\python.exe"
if not defined PYTHON_EXE call :try_python "py" "-3.12"
if not defined PYTHON_EXE call :try_python "py" "-3"
if not defined PYTHON_EXE call :try_python "python"
if not defined PYTHON_EXE (
    >> "%BUILD_LOG%" echo Install 64-bit Python 3.12 for Windows with the Python launcher or add Python to PATH.
    goto :failed
)
"%PYTHON_EXE%" %PYTHON_ARGS% -c "import sys; print(sys.executable); print(sys.version)" >> "%BUILD_LOG%" 2>&1

set "STEP=installing Python dependencies"
echo [1/5] Installing Python dependencies...
"%PYTHON_EXE%" %PYTHON_ARGS% -m pip --version >> "%BUILD_LOG%" 2>&1
if errorlevel 1 (
    "%PYTHON_EXE%" %PYTHON_ARGS% -m ensurepip --upgrade >> "%BUILD_LOG%" 2>&1
    if errorlevel 1 goto :failed
)
"%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r requirements.txt "pyinstaller>=6.2" >> "%BUILD_LOG%" 2>&1
if errorlevel 1 goto :failed

set "AI_ARGS=--exclude-module onnxruntime"
if /i "%~1"=="--ai" goto :audio
if /i not "%~2"=="--ai" goto :tests
:audio
set "STEP=preparing offline AI model"
"%PYTHON_EXE%" %PYTHON_ARGS% -m pip install "onnxruntime==1.20.1" >> "%BUILD_LOG%" 2>&1
if errorlevel 1 goto :failed
"%PYTHON_EXE%" %PYTHON_ARGS% -m pip install --no-deps "basic-pitch==0.4.0" >> "%BUILD_LOG%" 2>&1
if errorlevel 1 goto :failed
"%PYTHON_EXE%" %PYTHON_ARGS% -m tools.stage_audio >> "%BUILD_LOG%" 2>&1
if errorlevel 1 goto :failed
set "AI_ARGS=--collect-binaries onnxruntime --add-data build/audio_model:core/model"
:tests
set "STEP=running regression tests"
echo [2/5] Running regression tests...
set "QT_QPA_PLATFORM=offscreen"
"%PYTHON_EXE%" %PYTHON_ARGS% -m unittest discover -s tests -v >> "%BUILD_LOG%" 2>&1
if errorlevel 1 goto :failed
set "QT_QPA_PLATFORM="

set "STEP=building the EXE with PyInstaller"
echo [3/5] Building the EXE...
"%PYTHON_EXE%" %PYTHON_ARGS% -m PyInstaller --noconfirm --clean --windowed --distpath build\packaged --name HarmonicaPlayer %AI_ARGS% --optimize 1 main.py >> "%BUILD_LOG%" 2>&1
if errorlevel 1 goto :failed

set "STEP=assembling the release package"
echo [4/5] Assembling the release package...
"%PYTHON_EXE%" %PYTHON_ARGS% -m tools.package_windows_build --from-build >> "%BUILD_LOG%" 2>&1
if errorlevel 1 goto :failed

set "STEP=verifying the integrity manifest"
echo [5/5] Verifying the integrity manifest...
"%PYTHON_EXE%" %PYTHON_ARGS% -m tools.verify_build_integrity >> "%BUILD_LOG%" 2>&1
if errorlevel 1 goto :failed

echo.
echo Build completed. Open "dist\HarmonicaPlayer\HarmonicaPlayer.exe".
echo The ZIP and SHA-256 files are in "dist".
set "BUILD_STATUS=0"
goto :finish

:failed
>> "%BUILD_LOG%" echo Build failed while %STEP%.
type "%BUILD_LOG%"
echo.
echo Build log "%CD%\%BUILD_LOG%"
goto :finish

:log_error
echo Could not write build_exe.log. Extract the source into a writable folder.
goto :finish

:directory_error
echo Could not open the source folder. Extract the source ZIP and run the BAT again.
goto :end

:finish
popd

:end
if /i not "%~1"=="--no-pause" pause
exit /b %BUILD_STATUS%

:try_python
"%~1" %~2 -c "import sys, sysconfig; sys.exit(not (sys.version_info[:2] >= (3, 9) and sysconfig.get_platform() == 'win-amd64'))" >> "%BUILD_LOG%" 2>&1
if errorlevel 1 exit /b 1
set "PYTHON_EXE=%~1"
set "PYTHON_ARGS=%~2"
exit /b 0

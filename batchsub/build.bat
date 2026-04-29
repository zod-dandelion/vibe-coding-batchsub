@echo off
setlocal

REM Windows onedir build script

set PROJECT_ROOT=%~dp0
pushd "%PROJECT_ROOT%"

set PYTHON_EXE=.venv\Scripts\python.exe
if not exist "%PYTHON_EXE%" (
  set PYTHON_EXE=..\.venv\Scripts\python.exe
)

if not exist "%PYTHON_EXE%" (
  echo [ERROR] Python executable not found. Checked: .venv\Scripts\python.exe and ..\.venv\Scripts\python.exe
  popd
  exit /b 1
)

echo [1/3] Installing/updating build dependency...
"%PYTHON_EXE%" -m pip install -U pyinstaller
if errorlevel 1 goto :fail

echo [pre] Checking optional GUI drag-drop dependency (windnd)...
"%PYTHON_EXE%" -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('windnd') else 1)"
if errorlevel 1 (
  echo [pre] windnd not found. GUI drag-drop will be unavailable in packaged app.
) else (
  echo [pre] windnd found. GUI drag-drop support will be included.
)

if not exist "%PROJECT_ROOT%bin\ffmpeg.exe" (
  echo [ERROR] Required runtime file missing: bin\ffmpeg.exe
  popd
  exit /b 1
)

if not exist "%PROJECT_ROOT%models\" (
  if exist "%PROJECT_ROOT%models.zip" (
    echo [pre] models\ missing, expanding models.zip...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "Expand-Archive -Path 'models.zip' -DestinationPath '.' -Force"
    if errorlevel 1 goto :fail
  ) else if exist "%PROJECT_ROOT%dist\models.zip" (
    echo [pre] models\ missing, expanding dist\models.zip...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "Expand-Archive -Path 'dist\\models.zip' -DestinationPath '.' -Force"
    if errorlevel 1 goto :fail
  ) else (
    echo [ERROR] Required runtime directory missing: models\
    popd
    exit /b 1
  )
)

echo [2/3] Cleaning previous build artifacts...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [3/3] Running onedir packaging...
"%PYTHON_EXE%" -m PyInstaller --noconfirm batchsub.spec
if errorlevel 1 goto :fail

set DIST_DIR=%PROJECT_ROOT%dist\batchsub
set MODELS_ZIP=%PROJECT_ROOT%dist\models.zip
set APP_ZIP=%PROJECT_ROOT%dist\batchsub.zip

echo [post] Copying required runtime assets...
copy /Y "%PROJECT_ROOT%configs\config.example.yaml" "%DIST_DIR%\config.example.yaml" >nul
if errorlevel 1 goto :fail

if exist "%PROJECT_ROOT%README.dist.md" (
  copy /Y "%PROJECT_ROOT%README.dist.md" "%DIST_DIR%\README.md" >nul
  if errorlevel 1 goto :fail
  echo [post] Copied user-facing README.md.
) else (
  echo [ERROR] Missing user-facing README.dist.md
  goto :fail
)

echo [post] Creating standalone models archive...
if exist "%MODELS_ZIP%" del /f /q "%MODELS_ZIP%" >nul 2>nul
pushd "%PROJECT_ROOT%"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Compress-Archive -Path 'models' -DestinationPath 'dist\\models.zip' -Force"
if errorlevel 1 (
  popd
  goto :fail
)
popd
if not exist "%MODELS_ZIP%" (
  echo [ERROR] Failed to create models archive: %MODELS_ZIP%
  goto :fail
)

echo [post] Creating runtime archive...
if exist "%APP_ZIP%" del /f /q "%APP_ZIP%" >nul 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Compress-Archive -Path 'dist\\batchsub' -DestinationPath 'dist\\batchsub.zip' -Force"
if errorlevel 1 goto :fail
if not exist "%APP_ZIP%" (
  echo [ERROR] Failed to create runtime archive: %APP_ZIP%
  goto :fail
)

echo [post] Pruning development-only artifacts in runtime bundle...
for /d /r "%DIST_DIR%\_internal" %%D in (tests test testing __pycache__) do (
  if exist "%%D" rmdir /s /q "%%D"
)
del /s /q "%DIST_DIR%\_internal\*.pyc" >nul 2>nul

echo [post] Verifying required runtime assets...
if not exist "%DIST_DIR%\_internal\bin\ffmpeg.exe" (
  echo [ERROR] Packaged ffmpeg missing: %DIST_DIR%\_internal\bin\ffmpeg.exe
  goto :fail
)
if not exist "%MODELS_ZIP%" (
  echo [ERROR] Packaged models archive missing: %MODELS_ZIP%
  goto :fail
)

echo.
echo Build completed. Output directory: %DIST_DIR%
popd
exit /b 0

:fail
echo.
echo Build failed. Please check logs above.
popd
exit /b 1


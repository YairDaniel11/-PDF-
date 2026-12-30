@echo off
setlocal ENABLEDELAYEDEXPANSION
chcp 65001 > nul
title בנייה ללא התקנת Python

echo ============================================
echo   בניית מציג PDF מתקדם (ללא Python מותקן)
echo ============================================
echo.

set "ROOT_DIR=%~dp0"
cd /d "%ROOT_DIR%"

set "PY_PORTABLE_DIR=%ROOT_DIR%tools\python-portable"
set "PYTHON_EXE=%PY_PORTABLE_DIR%\python.exe"
set "GETPIP_FILE=%ROOT_DIR%tools\get-pip.py"
set "REQ_FILE=%ROOT_DIR%requirements-build.txt"

if not exist "%ROOT_DIR%tools" mkdir "%ROOT_DIR%tools"

if not exist "%PYTHON_EXE%" (
    echo [1/5] מוריד Python נייד...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "$ErrorActionPreference='Stop';" ^
      "$dest='%ROOT_DIR%tools\python-portable.zip';" ^
      "Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip' -OutFile $dest"
    if errorlevel 1 (
        echo שגיאה: נכשל בהורדת Python נייד.
        pause
        exit /b 1
    )

    if exist "%PY_PORTABLE_DIR%" rmdir /s /q "%PY_PORTABLE_DIR%"
    mkdir "%PY_PORTABLE_DIR%"

    echo [2/5] מחלץ Python נייד...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "$ErrorActionPreference='Stop'; Expand-Archive -Path '%ROOT_DIR%tools\python-portable.zip' -DestinationPath '%PY_PORTABLE_DIR%' -Force"
    if errorlevel 1 (
        echo שגיאה: נכשל בחילוץ Python נייד.
        pause
        exit /b 1
    )

    echo [2.1/5] מאפשר site-packages ב-embeddable Python...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "$ErrorActionPreference='Stop';" ^
      "$pth = Join-Path '%PY_PORTABLE_DIR%' 'python311._pth';" ^
      "$c = Get-Content -Path $pth;" ^
      "$c = $c | ForEach-Object { if ($_ -eq '#import site') { 'import site' } else { $_ } };" ^
      "Set-Content -Path $pth -Value $c -Encoding ASCII"
    if errorlevel 1 (
        echo שגיאה: נכשל בעדכון python311._pth.
        pause
        exit /b 1
    )
)

if not exist "%PYTHON_EXE%" (
    echo שגיאה: python.exe לא נמצא בתיקיית Python הנייד.
    pause
    exit /b 1
)

if not exist "%GETPIP_FILE%" (
    echo [3/5] מוריד get-pip.py...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "$ErrorActionPreference='Stop'; Invoke-WebRequest -Uri 'https://bootstrap.pypa.io/get-pip.py' -OutFile '%GETPIP_FILE%'"
    if errorlevel 1 (
        echo שגיאה: נכשל בהורדת get-pip.py.
        pause
        exit /b 1
    )
)

echo [4/5] מתקין/מעדכן pip...
"%PYTHON_EXE%" "%GETPIP_FILE%" --no-warn-script-location
if errorlevel 1 (
    echo שגיאה: התקנת pip נכשלה.
    pause
    exit /b 1
)

echo [4.1/5] מתקין תלויות לבנייה...
"%PYTHON_EXE%" -m pip install --upgrade pip wheel setuptools --no-warn-script-location
if errorlevel 1 (
    echo שגיאה: עדכון pip/setuptools/wheel נכשל.
    pause
    exit /b 1
)

"%PYTHON_EXE%" -m pip install -r "%REQ_FILE%" --no-warn-script-location
if errorlevel 1 (
    echo שגיאה: התקנת התלויות נכשלה.
    pause
    exit /b 1
)

echo [5/5] מוריד את PDF.js ובונה עם PyInstaller...
"%PYTHON_EXE%" tools\fetch_pdfjs.py
if errorlevel 1 (
    echo שגיאה: הורדת PDF.js נכשלה.
    pause
    exit /b 1
)
if exist "build" rmdir /s /q "build"
if exist "dist\AdvancedPDF" rmdir /s /q "dist\AdvancedPDF"

"%PYTHON_EXE%" -m PyInstaller AdvancedPDF.spec --noconfirm
if errorlevel 1 (
    echo.
    echo ============================================
    echo   שגיאה בבניה! בדוק את הפלט למעלה.
    echo ============================================
    pause
    exit /b 1
)

echo.
echo ============================================
echo   הבניה הושלמה בהצלחה!
echo   הקובץ נמצא בתיקיית dist\
echo ============================================
echo.

if exist "dist" explorer "dist"
exit /b 0

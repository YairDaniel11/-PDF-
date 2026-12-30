@echo off
chcp 65001 > nul
title בניית מציג PDF מתקדם
cd /d "%~dp0"

python --version > nul 2>&1
if errorlevel 1 (
    echo שגיאה: Python לא נמצא. יש להתקין Python 3.10 ומעלה.
    pause
    exit /b 1
)

echo [1/4] מתקין ספריות...
python -m pip install -r requirements-build.txt || goto :fail

echo [2/4] מוריד את PDF.js...
python tools\fetch_pdfjs.py || goto :fail

echo [3/4] בונה את התוכנה...
if exist build rmdir /s /q build
if exist dist\AdvancedPDF rmdir /s /q dist\AdvancedPDF
python -m PyInstaller AdvancedPDF.spec --noconfirm || goto :fail

echo [4/4] בונה תוכנת התקנה (אם Inno Setup מותקן)...
set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" ("%ISCC%" installer.iss || goto :fail) else echo Inno Setup לא נמצא, מדלג. התוכנה מוכנה ב-dist\AdvancedPDF

echo.
echo הבנייה הושלמה. הקבצים בתיקייה dist
explorer dist
exit /b 0

:fail
echo.
echo שגיאה בבנייה. בדקו את ההודעות למעלה.
pause
exit /b 1

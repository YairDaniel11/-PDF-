@echo off
chcp 65001 > nul
title בניית מציג PDF מתקדם

echo ============================================
echo        בניית מציג PDF מתקדם
echo ============================================
echo.

REM בדיקה שפייתון מותקן
python --version > nul 2>&1
if errorlevel 1 (
    echo שגיאה: פייתון לא נמצא! אנא התקן Python ונסה שוב.
    pause
    exit /b 1
)

REM בדיקה שPyInstaller מותקן
python -m PyInstaller --version > nul 2>&1
if errorlevel 1 (
    echo מתקין PyInstaller...
    pip install pyinstaller
    if errorlevel 1 (
        echo שגיאה בהתקנת PyInstaller!
        pause
        exit /b 1
    )
)

REM ניקוי תיקיות בניה ישנות
echo מנקה קבצי בניה ישנים...
if exist "build" rmdir /s /q "build"
if exist "dist" rmdir /s /q "dist"

echo.
echo מתחיל בניה... (זה יכול לקחת כמה דקות)
echo.

REM בניה עם הקובץ spec - עם --clean לניקוי cache מלא
python -m PyInstaller app.spec --noconfirm --clean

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
echo.
echo   הערה: לשימוש ב-OCR יש להתקין Tesseract:
echo   https://github.com/UB-Mannheim/tesseract/wiki
echo ============================================
echo.

REM פתיחת תיקיית dist
explorer dist

pause

@echo off
title TRENDODAK - Google Trends & YouTube Shorts Otomatik Haber Sistemi
echo ===============================================================
echo   TRENDODAK - Google Trends Tabanli Haber & Shorts Portali
echo   Ana Sayfa:          http://127.0.0.1:8000/
echo   YouTube Shorts:     http://127.0.0.1:8000/shorts/
echo   Otomasyon Paneli:   http://127.0.0.1:8000/panel/
echo   Django Admin:       http://127.0.0.1:8000/admin/ (admin / admin123)
echo ===============================================================

netstat -ano | findstr ":8000 " | findstr "LISTENING" >nul
if %errorlevel%==0 (
    echo [UYARI] Sunucu zaten 8000 portunda calisiyor! Tekrarli sunucu acilmadi.
    start http://127.0.0.1:8000/panel/
    pause
    exit /b 0
)

start http://127.0.0.1:8000/
python manage.py runserver 127.0.0.1:8000
pause

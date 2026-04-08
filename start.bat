@echo off
chcp 65001 >nul
title Video Cleaner - Server

:: Загрузка переменных из .env
if not exist .env (
    echo [ОШИБКА] Файл .env не найден!
    echo Скопируйте .env.example в .env и заполните ключи.
    pause
    exit /b 1
)

for /f "usebackq tokens=1,* delims==" %%a in (".env") do (
    if not "%%a"=="" if not "%%a"=="#" set "%%a=%%b"
)

echo ============================================
echo    Video Cleaner - Запуск сервера
echo ============================================
echo.
echo Сервер запускается на http://localhost:8000
echo Нажмите Ctrl+C для остановки.
echo.
uvicorn app:app --host 0.0.0.0 --port 8000 --reload

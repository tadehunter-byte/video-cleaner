@echo off
chcp 65001 >nul
title Video Cleaner - Setup

echo ============================================
echo    Video Cleaner - Автоматическая установка
echo ============================================
echo.

:: -----------------------------------------------
:: 1. Python 3.12
:: -----------------------------------------------
echo [1/6] Проверка Python 3.12...
where python >nul 2>&1
if %errorlevel% neq 0 (
    echo       Python не найден. Устанавливаю через winget...
    winget install Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
    if %errorlevel% neq 0 (
        echo [ОШИБКА] Не удалось установить Python. Установите вручную: https://python.org
        pause
        exit /b 1
    )
    echo       Python 3.12 установлен. Перезапустите setup.bat чтобы PATH обновился.
    pause
    exit /b 0
) else (
    python --version
    echo       OK
)
echo.

:: -----------------------------------------------
:: 2. Node.js
:: -----------------------------------------------
echo [2/6] Проверка Node.js...
where node >nul 2>&1
if %errorlevel% neq 0 (
    echo       Node.js не найден. Устанавливаю через winget...
    winget install OpenJS.NodeJS --silent --accept-package-agreements --accept-source-agreements
    if %errorlevel% neq 0 (
        echo [ОШИБКА] Не удалось установить Node.js. Установите вручную: https://nodejs.org
        pause
        exit /b 1
    )
    echo       Node.js установлен.
) else (
    node --version
    echo       OK
)
echo.

:: -----------------------------------------------
:: 3. Claude Code
:: -----------------------------------------------
echo [3/6] Установка Claude Code...
call npm install -g @anthropic-ai/claude-code
if %errorlevel% neq 0 (
    echo [ПРЕДУПРЕЖДЕНИЕ] Не удалось установить Claude Code. Можно продолжить без него.
) else (
    echo       Claude Code установлен.
)
echo.

:: -----------------------------------------------
:: 4. ffmpeg
:: -----------------------------------------------
echo [4/6] Проверка ffmpeg...
where ffmpeg >nul 2>&1
if %errorlevel% neq 0 (
    echo       ffmpeg не найден. Скачиваю...

    set "FFMPEG_URL=https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
    set "FFMPEG_ZIP=%TEMP%\ffmpeg.zip"
    set "FFMPEG_DIR=C:\ffmpeg"

    powershell -Command "Invoke-WebRequest -Uri '%FFMPEG_URL%' -OutFile '%FFMPEG_ZIP%'"
    if %errorlevel% neq 0 (
        echo [ОШИБКА] Не удалось скачать ffmpeg.
        pause
        exit /b 1
    )

    echo       Распаковываю в C:\ffmpeg...
    powershell -Command "Remove-Item -Recurse -Force 'C:\ffmpeg' -ErrorAction SilentlyContinue; Expand-Archive -Path '%FFMPEG_ZIP%' -DestinationPath 'C:\ffmpeg_temp' -Force; $sub = Get-ChildItem 'C:\ffmpeg_temp' | Select-Object -First 1; Move-Item $sub.FullName 'C:\ffmpeg'; Remove-Item 'C:\ffmpeg_temp' -Recurse -Force"

    :: Добавляем в системный PATH
    powershell -Command "[Environment]::SetEnvironmentVariable('Path', [Environment]::GetEnvironmentVariable('Path','Machine') + ';C:\ffmpeg\bin', 'Machine')"
    set "PATH=%PATH%;C:\ffmpeg\bin"

    del "%FFMPEG_ZIP%" 2>nul
    echo       ffmpeg установлен в C:\ffmpeg\bin
) else (
    ffmpeg -version 2>&1 | findstr "version"
    echo       OK
)
echo.

:: -----------------------------------------------
:: 5. Зависимости Python
:: -----------------------------------------------
echo [5/6] Установка Python-зависимостей...
pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo [ОШИБКА] Не удалось установить зависимости. Проверьте requirements.txt
    pause
    exit /b 1
)
echo       Зависимости установлены.
echo.

:: -----------------------------------------------
:: 6. Создание start.bat и .env.example
:: -----------------------------------------------
echo [6/6] Создаю вспомогательные файлы...

:: start.bat
(
echo @echo off
echo chcp 65001 ^>nul
echo title Video Cleaner - Server
echo.
echo :: Загрузка переменных из .env
echo if not exist .env ^(
echo     echo [ОШИБКА] Файл .env не найден!
echo     echo Скопируйте .env.example в .env и заполните ключи.
echo     pause
echo     exit /b 1
echo ^)
echo.
echo for /f "usebackq tokens=1,* delims==" %%%%a in ^(".env"^) do ^(
echo     if not "%%%%a"=="" if not "%%%%a:~0,1"=="#" set "%%%%a=%%%%b"
echo ^)
echo.
echo echo ============================================
echo echo    Video Cleaner - Запуск сервера
echo echo ============================================
echo echo.
echo echo Сервер запускается на http://localhost:8000
echo echo Нажмите Ctrl+C для остановки.
echo echo.
echo uvicorn app:app --host 0.0.0.0 --port 8000 --reload
) > start.bat

echo       start.bat создан.

:: .env.example
if not exist .env.example (
    (
        echo # API ключи для Video Cleaner
        echo # Скопируйте этот файл в .env и заполните значения
        echo.
        echo GROQ_API_KEY=
        echo ANTHROPIC_API_KEY=
    ) > .env.example
    echo       .env.example создан.
) else (
    echo       .env.example уже существует, пропускаю.
)

echo.
echo ============================================
echo    Установка завершена!
echo ============================================
echo.
echo Что делать дальше:
echo.
echo   1. Скопируйте .env.example в .env:
echo      copy .env.example .env
echo.
echo   2. Откройте .env и впишите ваши API ключи:
echo      - GROQ_API_KEY    — получить на https://console.groq.com
echo      - ANTHROPIC_API_KEY — получить на https://console.anthropic.com
echo.
echo   3. Запустите сервер:
echo      start.bat
echo.
echo   4. Откройте в браузере:
echo      http://localhost:8000
echo.
echo ============================================
pause

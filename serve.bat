@echo off
setlocal
cd /d "%~dp0"
echo.

if not exist "data\spells.db" (
  echo  Собираю базу data\spells.db ...
  python build_spells_db.py
  if errorlevel 1 (
    echo  Ошибка сборки БД.
    pause
    exit /b 1
  )
)

if not exist ".env" (
  if exist ".env.example" copy /Y ".env.example" ".env" >nul
)

REM Docker Compose only if the engine is actually running.
where docker >nul 2>&1
if %errorlevel%==0 (
  docker info >nul 2>&1
  if %errorlevel%==0 (
    echo  Docker Compose: поднимаю db + web...
    docker compose up --build
    if errorlevel 1 pause
    exit /b %errorlevel%
  )
)

echo  Режим: локальный PostgreSQL + python server.py
echo  Открывай:
echo    http://127.0.0.1:8080/login
echo    http://127.0.0.1:8080/
echo  Остановка: Ctrl+C
echo.
set PYTHONUNBUFFERED=1
python -u server.py
if errorlevel 1 pause

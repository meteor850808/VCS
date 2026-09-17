@echo off
rem ============================================================
rem  VCS ?????? ? Windows ???? / ??
rem  ?Redis ????? Windows ???PostgreSQL ?????
rem  ????? Redis/PG ? venv ? ?? ? ?? ? ??
rem        uvicorn(API) + celery worker + flower(??)
rem ============================================================
title VCS One-Click Deploy (Windows)
color 0A

set PORT=45679
set PROJECT_DIR=%~dp0
set VENV_DIR=%PROJECT_DIR%.venv
set PYTHON=%VENV_DIR%\Scripts\python.exe
set PIP=%VENV_DIR%\Scripts\pip.exe
set UVICORN=%VENV_DIR%\Scripts\uvicorn.exe
set CELERY=%VENV_DIR%\Scripts\celery.exe
set FLOWER=%VENV_DIR%\Scripts\flower.exe
set ALEMBIC=%VENV_DIR%\Scripts\alembic.exe

set OLDPORT1=45678
set OLDPORT2=45679
set OLDPORT3=45680

echo.
echo ========================================
echo   VCS v2.19.5 One-Click Deploy (Windows)
echo   Code : %PROJECT_DIR%app
echo   Port : %PORT%
echo ========================================
echo.

:: ?? Step 1: ?? PostgreSQL ?? ????????????????????????????
echo [1/8] Checking PostgreSQL service...
sc query postgresql-x64-16 >nul 2>&1
if %errorlevel% equ 0 (
    for /f "tokens=4" %%a in ('sc query postgresql-x64-16 ^| findstr STATE') do (
        if not "%%a"=="RUNNING" (
            echo       Starting PostgreSQL...
            net start postgresql-x64-16 >nul 2>&1
        )
    )
    echo       OK - PostgreSQL running
) else (
    echo       WARN - PostgreSQL service not found (postgresql-x64-16)
    echo       Install: run scripts\install_postgres.ps1 as Administrator
)

:: ?? Step 2: ?? Redis ?? ?????????????????????????????????
echo [2/8] Checking Redis service...
sc query Redis >nul 2>&1
if %errorlevel% equ 0 (
    for /f "tokens=4" %%a in ('sc query Redis ^| findstr STATE') do (
        if not "%%a"=="RUNNING" (
            echo       Starting Redis...
            net start Redis >nul 2>&1
        )
    )
    echo       OK - Redis running
) else (
    echo       WARN - Redis service not found
    echo       Windows ???: "redis-server --service-install redis.windows-service.conf --service-name Redis"
)

:: ?? Step 3: Python venv ?????????????????????????????????????
echo [3/8] Checking Python venv...
if not exist "%PYTHON%" (
    echo       Creating venv...
    where python >nul 2>&1
    if %errorlevel% neq 0 (
        echo ERROR: Python not found in PATH
        goto :fail
    )
    python -m venv "%VENV_DIR%"
    if %errorlevel% neq 0 (
        echo ERROR: Failed to create venv
        goto :fail
    )
    echo       OK - venv created
) else (
    echo       OK - venv exists
)

:: ?? Step 4: ?? ????????????????????????????????????????????
echo [4/8] Checking dependencies...
"%PYTHON%" -c "import fastapi" >nul 2>&1
if %errorlevel% neq 0 (
    echo       Installing dependencies...
    "%PIP%" install -r "%PROJECT_DIR%requirements.txt" -q
    if %errorlevel% neq 0 (
        echo ERROR: Failed to install dependencies
        goto :fail
    )
    echo       OK - installed
) else (
    echo       OK - ready
)

:: ?? Step 5: ????? ?????????????????????????????????????
echo [5/8] Stopping old processes...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*app.main:app*' } | ForEach-Object { & taskkill.exe /f /t /pid $_.ProcessId 2>&1 | Out-Null }"
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*celery*worker*' } | ForEach-Object { & taskkill.exe /f /t /pid $_.ProcessId 2>&1 | Out-Null }"
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*flower*' } | ForEach-Object { & taskkill.exe /f /t /pid $_.ProcessId 2>&1 | Out-Null }"
ping -n 4 127.0.0.1 >nul
for %%p in (%OLDPORT1% %OLDPORT2% %OLDPORT3%) do (
    for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr LISTENING ^| findstr ":%%p"') do (
        taskkill /f /t /pid %%a >nul 2>&1
    )
)
for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr LISTENING ^| findstr ":5555"') do (
    taskkill /f /t /pid %%a >nul 2>&1
)
echo       Done

:: ?? Step 6: ???? + ?? ????????????????????????????????
echo [6/8] Preparing data directories...
if not exist "%PROJECT_DIR%data\uploads" mkdir "%PROJECT_DIR%data\uploads"
if not exist "%PROJECT_DIR%data\outputs" mkdir "%PROJECT_DIR%data\outputs"
if not exist "%PROJECT_DIR%data\quality_reports" mkdir "%PROJECT_DIR%data\quality_reports"
echo       OK

echo [7/8] Running database migration...
cd /d "%PROJECT_DIR%"
"%ALEMBIC%" upgrade head >nul 2>&1
if %errorlevel% equ 0 (
    echo       OK - migration done
) else (
    echo       WARN - migration issue, stamping current state...
    "%ALEMBIC%" stamp head >nul 2>&1
    echo       OK - stamped
)

:: ?? Step 8: ???? ???????????????????????????????????????
echo [8/8] Starting services on port %PORT%...
cd /d "%PROJECT_DIR%"

rem API ????? Job Object?????????????
powershell -NoProfile -Command "Start-Process -FilePath '%PYTHON%' -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','%PORT%' -WindowStyle Hidden -RedirectStandardOutput '%PROJECT_DIR%server_out.log' -RedirectStandardError '%PROJECT_DIR%server_err.log'"

rem Celery Worker?????/?????
powershell -NoProfile -Command "Start-Process -FilePath '%CELERY%' -ArgumentList '-A','app.workers.celery_app','worker','--loglevel=info','--pool=solo' -WindowStyle Hidden -RedirectStandardOutput '%PROJECT_DIR%worker_out.log' -RedirectStandardError '%PROJECT_DIR%worker_err.log'"

rem Flower?Celery ???5555?
rem Flower (Celery monitor 5555) - flower 2.x registers as celery sub-command
"%PYTHON%" -c "import flower" >nul 2>&1
if %errorlevel% neq 0 (
    echo       Installing flower...
    "%PIP%" install flower -q >nul 2>&1
)
powershell -NoProfile -Command "Start-Process -FilePath '%PYTHON%' -ArgumentList '-m','celery','-A','app.workers.celery_app','flower','--port=5555' -WindowStyle Hidden -RedirectStandardOutput '%PROJECT_DIR%flower_out.log' -RedirectStandardError '%PROJECT_DIR%flower_err.log'"

echo       Waiting for startup...
ping -n 10 127.0.0.1 >nul

:: ?? ?? ???????????????????????????????????????????????????
curl -s -m 5 http://127.0.0.1:%PORT%/health >nul 2>&1
if %errorlevel% equ 0 (
    echo.
    echo ========================================
    echo   SUCCESS - Service is running!
    echo   Frontend : http://127.0.0.1:%PORT%/app/
    echo   API Docs : http://127.0.0.1:%PORT%/docs
    echo   Flower   : http://127.0.0.1:5555
    echo ========================================
    curl -s -m 5 http://127.0.0.1:%PORT%/health
    echo.
    start http://127.0.0.1:%PORT%/app/
    ping -n 4 127.0.0.1 >nul
    exit /b 0
) else (
    echo.
    echo ========================================
    echo   FAILED - check server_err.log for details
    echo   Try manually: "%UVICORN%" app.main:app --host 127.0.0.1 --port %PORT%
    echo ========================================
)

goto :end

:fail
echo.
echo ERROR - see message above
pause
exit /b 1

:end
pause

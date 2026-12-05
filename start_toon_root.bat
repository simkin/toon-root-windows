@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "NO_ELEVATE=0"
set "APP_ARGS="

:parse_args
if "%~1"=="" goto after_args
if /I "%~1"=="--no-elevate" (
    set "NO_ELEVATE=1"
) else (
    set "APP_ARGS=%APP_ARGS% %~1"
)
shift
goto parse_args

:after_args
if "%NO_ELEVATE%"=="0" (
    net session >nul 2>&1
    if errorlevel 1 (
        echo Administrator-rechten aanvragen voor DNS-poort UDP/53...
        powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '--no-elevate%APP_ARGS%' -Verb RunAs" >nul 2>&1
        if not errorlevel 1 exit /b 0
        echo [WAARSCHUWING] Gestart zonder Administrator-rechten; UDP/53 kan geweigerd worden.
    )
)

set "PYTHON_EXE="
set "TK_PYTHON_EXE="

call :try_python "%~dp0.venv\Scripts\python.exe"
if defined PYTHON_EXE goto found_python

call :try_python "%LOCALAPPDATA%\Python\bin\python.exe"
if defined PYTHON_EXE goto found_python

for %%D in (Python314 Python313 Python312 Python311) do (
    call :try_python "%LOCALAPPDATA%\Programs\Python\%%D\python.exe"
    if defined PYTHON_EXE goto found_python
)

for /f "delims=" %%P in ('where python 2^>nul') do (
    echo %%P | findstr /I /C:"WindowsApps" >nul
    if errorlevel 1 (
        call :try_python "%%P"
        if defined PYTHON_EXE goto found_python
    )
)

where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "import requests, tkinter" >nul 2>&1
    if not errorlevel 1 (
        echo Python launcher 'py -3' gevonden.
        py -3 -B "%~dp0toon_root_windows.py"%APP_ARGS%
        goto check_exit
    )
)

if defined TK_PYTHON_EXE (
    echo [INFO] Benodigde bibliotheek ontbreekt voor "%TK_PYTHON_EXE%". Automatisch installeren via pip...
    "%TK_PYTHON_EXE%" -m pip install -r "%~dp0requirements.txt"
    "%TK_PYTHON_EXE%" -c "import requests, tkinter" >nul 2>&1
    if not errorlevel 1 (
        set "PYTHON_EXE=%TK_PYTHON_EXE%"
        goto found_python
    )
    echo [FOUT] Automatische installatie via pip is mislukt. Controleer internet of voer uit:
    echo        "%TK_PYTHON_EXE%" -m pip install -r "%~dp0requirements.txt"
    pause
    exit /b 1
)

where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "import tkinter" >nul 2>&1
    if not errorlevel 1 (
        echo [INFO] Benodigde bibliotheek ontbreekt voor 'py -3'. Automatisch installeren via pip...
        py -3 -m pip install -r "%~dp0requirements.txt"
        py -3 -c "import requests, tkinter" >nul 2>&1
        if not errorlevel 1 (
            py -3 -B "%~dp0toon_root_windows.py"%APP_ARGS%
            goto check_exit
        )
        echo [FOUT] Automatische installatie via pip is mislukt. Controleer internet of voer uit:
        echo        py -3 -m pip install -r "%~dp0requirements.txt"
        pause
        exit /b 1
    )
)

echo [FOUT] Geen werkende Python-installatie met 'tkinter' gevonden.
echo Installeer Python 3.11+ (inclusief tcl/tk) en probeer opnieuw.
pause
exit /b 1

:found_python
echo Starten met: "%PYTHON_EXE%"
"%PYTHON_EXE%" -B "%~dp0toon_root_windows.py"%APP_ARGS%

:check_exit
if errorlevel 1 (
    echo.
    echo [FOUT] Programma afgesloten met foutcode %ERRORLEVEL%.
    pause
    exit /b %ERRORLEVEL%
)
exit /b 0

:try_python
if not exist "%~1" exit /b 1
"%~1" -c "import tkinter" >nul 2>&1
if errorlevel 1 exit /b 1
if not defined TK_PYTHON_EXE set "TK_PYTHON_EXE=%~1"
"%~1" -c "import requests, tkinter" >nul 2>&1
if errorlevel 1 exit /b 1
set "PYTHON_EXE=%~1"
exit /b 0

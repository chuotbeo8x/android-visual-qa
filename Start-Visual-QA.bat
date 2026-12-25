@echo off
chcp 65001 >nul
title UI Visual QA - Bang dieu khien
cd /d "%~dp0"

if exist "%~dp0platform-tools\adb.exe" (
    set "PATH=%~dp0platform-tools;%PATH%"
)

if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY="%~dp0.venv\Scripts\python.exe""
) else (
    where py >nul 2>&1
    if %errorlevel%==0 (
        set "PY=py -3"
    ) else (
        where python >nul 2>&1
        if %errorlevel%==0 (
            set "PY=python"
        ) else (
            echo [LOI] Khong tim thay Python 3.10+.
            echo Hay cai Python tu https://www.python.org/downloads/ ^(tich "Add python.exe to PATH"^)
            echo hoac tai ban chay ngay UiVisualQA.exe tu trang GitHub Releases.
            pause
            exit /b 1
        )
    )
)

%PY% -c "import PIL" >nul 2>&1
if %errorlevel% neq 0 (
    echo Dang cai dat thu vien Pillow...
    %PY% -m pip install -r requirements.txt
    if %errorlevel% neq 0 (
        echo [LOI] Cai Pillow that bai. Kiem tra ket noi mang hoac thu tao .venv.
        pause
        exit /b 1
    )
)

%PY% -c "import playwright" >nul 2>&1
if %errorlevel% neq 0 (
    echo Dang cai dat Playwright de ho tro kiem thu Web ^(dung Chrome/Edge san co^)...
    %PY% -m pip install playwright
    if %errorlevel% neq 0 (
        echo [CANH BAO] Chua cai duoc Playwright. Van tiep tuc mo bang dieu khien cho Android.
    )
)

echo Dang mo bang dieu khien UI Visual QA...
%PY% -u -m ui_visual_qa ui
pause

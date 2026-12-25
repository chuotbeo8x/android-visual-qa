@echo off
chcp 65001 >nul
title UI Visual QA - Bang dieu khien
cd /d "%~dp0"

if exist "%~dp0platform-tools\adb.exe" (
    set "PATH=%~dp0platform-tools;%PATH%"
)

where py >nul 2>&1
if %errorlevel%==0 (
    set "PY=py -3"
) else (
    where python >nul 2>&1
    if %errorlevel%==0 (
        set "PY=python"
    ) else (
        echo [LOI] Khong tim thay Python. Cai Python 3.10+ hoac dung ban UiVisualQA.exe.
        pause
        exit /b 1
    )
)

%PY% -c "import PIL" >nul 2>&1
if %errorlevel% neq 0 (
    echo Dang cai dat thu vien Pillow...
    %PY% -m pip install -r requirements.txt
)

echo Dang mo bang dieu khien UI Visual QA...
%PY% -m ui_visual_qa ui
pause

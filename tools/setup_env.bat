@echo off
chcp 65001 >nul
REM สร้าง Python virtual environment สำหรับ scale_scanner.py (Windows)
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
if not exist .venv (
    %PY% -m venv .venv || (echo สร้าง venv ไม่สำเร็จ - ติดตั้ง Python 3.9+ ก่อน & exit /b 1)
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
echo.
echo เสร็จแล้ว ทดสอบด้วย:  .venv\Scripts\python scale_scanner.py --list

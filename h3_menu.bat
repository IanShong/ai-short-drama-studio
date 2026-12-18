@echo off
chcp 65001 >nul
cd /d "%~dp0"
python h3_batch.py
if errorlevel 1 pause
exit

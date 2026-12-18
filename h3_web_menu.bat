@echo off
chcp 65001 >nul
cd /d "%~dp0"
title H3 網頁功能表（這個視窗不要關）
python h3_web.py --open
if errorlevel 1 pause

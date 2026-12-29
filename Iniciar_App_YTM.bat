@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo A iniciar o painel YouTube Music Playlist Studio...
.\venv\Scripts\streamlit.exe run app_ytm.py
pause

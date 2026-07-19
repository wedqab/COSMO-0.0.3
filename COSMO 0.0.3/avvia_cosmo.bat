@echo off
chcp 65001 >nul
title COSMO 0.0.2
color 0B
cd /d "%~dp0"

echo ============================================
echo COSMO 0.0.2 - Avvio
echo ============================================
echo.

echo [1/3] Verifico Ollama...
tasklist /fi "IMAGENAME eq ollama.exe" 2>nul | find /i "ollama.exe" >nul
if errorlevel 1 (
    echo Avvio Ollama in una nuova finestra...
    start "COSMO Ollama" cmd /c "ollama serve"
    timeout /t 4 /nobreak >nul
) else (
    echo OK - Ollama gia' in esecuzione
)

echo.
echo [2/3] Avvio backend COSMO...
echo (al primo avvio con la voce attiva scarica il modello Whisper: attendi)
start "COSMO Backend" cmd /k "python -m backend.server"
timeout /t 2 /nobreak >nul

echo.
echo [3/3] Apro l'HUD...
start "" "%~dp0cosmo.html"

echo.
echo ============================================
echo COSMO OPERATIVO
echo ============================================
echo Backend:  ws://127.0.0.1:8765
echo Dati:     data\cosmo.db
echo Per fermare tutto: ferma_cosmo.bat
echo.
timeout /t 5 >nul

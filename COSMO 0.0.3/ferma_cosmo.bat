@echo off
chcp 65001 >nul
title COSMO 0.0.2 - Arresto
color 0C

echo ============================================
echo COSMO 0.0.2 - Arresto
echo ============================================
echo.

echo Chiudo COSMO Backend...
taskkill /f /fi "WINDOWTITLE eq COSMO Backend*" >nul 2>&1 && echo   Chiuso || echo   Non in esecuzione

echo Chiudo Ollama...
taskkill /f /fi "WINDOWTITLE eq COSMO Ollama*" >nul 2>&1 && echo   Chiuso || echo   Non in esecuzione

echo.
echo Servizi chiusi. I dati restano in data\cosmo.db
timeout /t 3 /nobreak >nul

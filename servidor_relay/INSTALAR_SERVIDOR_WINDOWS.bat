@echo off
rem Instala el servidor intermediario de Puente Remoto en esta PC (Windows).
rem Herramienta creada por Federico Bangher
cd /d "%~dp0"
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar_servidor_windows.ps1" %*

@echo off
rem Instala el servidor intermediario de Puente Remoto en esta PC (Windows).
rem Herramienta creada por Federico Bangher
title Servidor intermediario de Puente Remoto
cd /d "%~dp0"
if not exist "%~dp0instalar_servidor_windows.ps1" (
  echo.
  echo  Falta el archivo instalar_servidor_windows.ps1 al lado de este.
  echo  Primero DESCOMPRIMI la carpeta completa ^(clic derecho en el .7z ^> Extraer todo^)
  echo  y despues ejecuta INSTALAR.bat desde la carpeta descomprimida.
  echo.
  pause
  exit /b 1
)
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Pidiendo permiso de administrador...
  powershell -NoProfile -Command "try { Start-Process -FilePath '%~f0' -Verb RunAs -ErrorAction Stop; exit 0 } catch { exit 1 }"
  if errorlevel 1 (
    echo.
    echo  Hace falta aceptar el permiso de administrador.
    pause
  )
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar_servidor_windows.ps1" 
if errorlevel 1 (
  echo.
  echo  La instalacion no termino bien. Mira el mensaje de arriba.
  pause
)

@echo off
setlocal
cd /d "%~dp0"
title Instalador de Puente Remoto
set "MODO="
if /i "%~1"=="/S" set "MODO=-Silencioso"
net session >nul 2>&1
if %errorlevel% equ 0 goto instalar
if defined MODO (
  echo La instalacion silenciosa necesita permisos de administrador.
  exit /b 5
)
echo Pidiendo permisos de administrador (firewall y carpeta de politicas)...
powershell -NoProfile -Command "try { Start-Process -FilePath '%~f0' -Verb RunAs -ErrorAction Stop; exit 0 } catch { exit 1 }"
if %errorlevel% equ 0 exit /b 0
echo Se instala sin permisos de administrador.
:instalar
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalador\instalar.ps1" %MODO%
exit /b %errorlevel%

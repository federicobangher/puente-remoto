@echo off
cd /d "%~dp0"
title Crear Puente Remoto portable
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalador\crear_exe.ps1"

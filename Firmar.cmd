@echo off
rem ==========================================================================
rem  Puente Remoto - FIRMA la ultima version publicada en GitHub con tu clave
rem  (que nunca sube a GitHub). Los equipos se actualizan solos solo con
rem  versiones firmadas. Doble clic. La primera vez crea la clave (pide una
rem  contrasena), guarda un respaldo y sube la clave PUBLICA al proyecto.
rem     Firmar.cmd -Version 2.3.0       otra version
rem     Firmar.cmd -Respaldo E:\        guarda el respaldo de la clave en E:\
rem     Firmar.cmd -SoloLista          firma solo la lista de servidores
rem  Herramienta creada por Federico Bangher
rem ==========================================================================
setlocal EnableExtensions
cd /d "%~dp0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0herramientas\Firmar.ps1" %*
set "RC=%ERRORLEVEL%"
echo(%cmdcmdline%| findstr /i /c:"%~nx0" >nul && pause
exit /b %RC%

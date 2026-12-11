# Crea la versión portable (PuenteRemoto.exe): funciona en cualquier PC con
# Windows 10/11 de 64 bits sin instalar Python.
# Herramienta creada por Federico Bangher
$ErrorActionPreference = 'Continue'
$Host.UI.RawUI.WindowTitle = 'Crear Puente Remoto portable'
$raiz = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$app = Join-Path $raiz 'app'
$trabajo = Join-Path $env:TEMP 'PuenteRemoto_build'
$salida = Join-Path $raiz 'portable'

function Fallar($t) {
    Write-Host "ERROR: $t" -ForegroundColor Red
    Read-Host 'Presioná Enter para salir' | Out-Null
    exit 1
}

Write-Host '==> Preparando Python...' -ForegroundColor Red
$vpy = Join-Path $env:LOCALAPPDATA 'Programs\PuenteRemoto\venv\Scripts\python.exe'
if (-not (Test-Path $vpy)) { Fallar 'Primero ejecutá INSTALAR.bat en esta PC.' }
Remove-Item $trabajo -Recurse -Force -ErrorAction SilentlyContinue
& $vpy -m venv (Join-Path $trabajo 'venv')
$bpy = Join-Path $trabajo 'venv\Scripts\python.exe'
& $bpy -m pip install --disable-pip-version-check -q --require-hashes --only-binary=:all: -r (Join-Path $app 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Fallar 'No se pudieron instalar las librerías.' }
& $bpy -m pip install --disable-pip-version-check -q 'pyinstaller==6.22.3'
if ($LASTEXITCODE -ne 0) { Fallar 'No se pudo instalar PyInstaller.' }

Write-Host '==> Armando PuenteRemoto.exe (1 o 2 minutos)...' -ForegroundColor Red
Remove-Item $salida -Recurse -Force -ErrorAction SilentlyContinue
$ico = Join-Path $app 'puente\icono.ico'
$png = Join-Path $app 'puente\icono.png'
& $bpy -m PyInstaller --noconfirm --clean --windowed --onedir --name PuenteRemoto `
    --icon $ico --add-data "$ico;." --add-data "$png;." `
    --paths $app --collect-submodules puente --hidden-import pystray._win32 `
    --distpath $salida --workpath (Join-Path $trabajo 'work') --specpath $trabajo `
    (Join-Path $app 'puente_remoto.py')
$exe = Join-Path $salida 'PuenteRemoto\PuenteRemoto.exe'
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $exe)) { Fallar 'PyInstaller no pudo crear el programa.' }

$hash = (Get-FileHash $exe -Algorithm SHA256).Hash
$zip = Join-Path $raiz 'PuenteRemoto_portable.zip'
Remove-Item $zip -Force -ErrorAction SilentlyContinue
Compress-Archive -Path (Join-Path $salida 'PuenteRemoto') -DestinationPath $zip
$hashZip = (Get-FileHash $zip -Algorithm SHA256).Hash
"PuenteRemoto.exe  SHA256 $hash`r`nPuenteRemoto_portable.zip  SHA256 $hashZip" | Set-Content (Join-Path $raiz 'portable_SHA256.txt') -Encoding UTF8
Remove-Item $trabajo -Recurse -Force -ErrorAction SilentlyContinue

Write-Host ''
Write-Host 'Listo:' -ForegroundColor Green
Write-Host "  Carpeta: $salida\PuenteRemoto  (abrí PuenteRemoto.exe)"
Write-Host "  ZIP para llevar a otra PC: $zip"
Write-Host "  Huellas SHA-256: portable_SHA256.txt"
Write-Host ''
Write-Host 'Para uso empresarial se recomienda firmar PuenteRemoto.exe con un certificado'
Write-Host 'de firma de código (signtool). Si Avast lo marca, es un falso positivo típico de'
Write-Host 'PyInstaller: agregá la carpeta como excepción.'
Read-Host 'Presioná Enter para cerrar' | Out-Null

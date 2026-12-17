# Instala el servidor intermediario de Puente Remoto en Windows (por ejemplo,
# en la PC que hace de servidor de la casa, junto con Vigía).
#   - Arranca solo con Windows (tarea programada con la cuenta limitada Servicio local), aunque nadie
#     inicie sesión, y se reinicia solo si falla.
#   - Abre el puerto TCP en el firewall de Windows.
#   - Opcional: avisa la IP pública a DuckDNS (nombre fijo en internet).
#
# Uso (como administrador):
#   powershell -ExecutionPolicy Bypass -File instalar_servidor_windows.ps1
#       [-Puerto 7075] [-PuertoWS 7076] [-Clave CLAVE] [-DuckDNSDominio nombre] [-DuckDNSToken token]
#       [-Certificado cert.pem -ClaveTLS clave_tls.pem] [-Silencioso]
#   ... -Desinstalar
#
# Herramienta creada por Federico Bangher
param(
    [int]$Puerto = 7075,
    [int]$PuertoWS = 7076,
    [string]$Clave = '',
    [string]$DuckDNSDominio = '',
    [string]$DuckDNSToken = '',
    [string]$Certificado = '',
    [string]$ClaveTLS = '',
    [switch]$Silencioso,
    [switch]$Desinstalar
)
$ErrorActionPreference = 'Stop'
$Tarea = 'Puente Remoto - Servidor intermediario'
$Regla = 'Puente Remoto - Servidor intermediario (TCP)'
$Dir = Join-Path $env:ProgramData 'PuenteRemotoServidor'
$Origen = Split-Path -Parent $MyInvocation.MyCommand.Path

# Edición rápida de la consola: con un clic en la ventana, Windows "selecciona" y
# PAUSA el programa hasta que se toca una tecla (parecía trabado). Se desactiva.
function Sin-Edicion-Rapida {
    try {
        if (-not ('PuenteRemoto.Consola' -as [type])) {
            Add-Type -Namespace PuenteRemoto -Name Consola -ErrorAction Stop -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern IntPtr GetStdHandle(int n);
[DllImport("kernel32.dll")] public static extern bool GetConsoleMode(IntPtr h, out uint m);
[DllImport("kernel32.dll")] public static extern bool SetConsoleMode(IntPtr h, uint m);
'@
        }
        $h = [PuenteRemoto.Consola]::GetStdHandle(-10)
        $modo = [uint32]0
        if ([PuenteRemoto.Consola]::GetConsoleMode($h, [ref]$modo)) {
            # ENABLE_EXTENDED_FLAGS (0x80) sí, ENABLE_QUICK_EDIT_MODE (0x40) no
            $nuevo = [uint32]((([int64]$modo) -bor 0x80) -band (4294967295 - 0x40))
            [void][PuenteRemoto.Consola]::SetConsoleMode($h, $nuevo)
        }
    } catch { }
}
if (-not $Silencioso) { Sin-Edicion-Rapida }

function Paso($t) { Write-Host "==> $t" -ForegroundColor White }
function Bien($t) { Write-Host "    OK  $t" -ForegroundColor Green }
# Windows PowerShell 5.1 con 'Stop' corta todo si un programa externo escribe en stderr
# (por ejemplo schtasks cuando la tarea todavía no existe). Estos dos ayudantes lo evitan.
function Callado {
    $ErrorActionPreference = 'Continue'
    $resto = @(); if ($args.Count -gt 1) { $resto = $args[1..($args.Count - 1)] }
    & $args[0] @resto 2>$null
}
function Mostrando {
    $ErrorActionPreference = 'Continue'
    $resto = @(); if ($args.Count -gt 1) { $resto = $args[1..($args.Count - 1)] }
    & $args[0] @resto 2>&1 | ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { Write-Host "    $($_.Exception.Message)" -ForegroundColor DarkGray } else { $_ } }
}
function Aviso($t) { Write-Host "    !   $t" -ForegroundColor Red }
function Fallar($t) {
    Write-Host ''
    Write-Host "ERROR: $t" -ForegroundColor Red
    if (-not $Silencioso) { Read-Host 'Presioná Enter para salir' | Out-Null }
    exit 1
}

$esAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $esAdmin) { Fallar 'Hay que ejecutarlo como administrador (clic derecho > Ejecutar como administrador).' }
if (-not $Silencioso) { $Host.UI.RawUI.WindowTitle = 'Servidor intermediario de Puente Remoto' }

# ---------------------------------------------------------------- desinstalar
if ($Desinstalar) {
    Paso 'Quitando el servidor intermediario...'
    Callado schtasks.exe /End /TN $Tarea | Out-Null
    Callado schtasks.exe /Delete /TN $Tarea /F | Out-Null
    Get-NetFirewallRule -DisplayName $Regla -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*PuenteRemotoServidor*relay.py*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Remove-Item $Dir -Recurse -Force -ErrorAction SilentlyContinue
    Bien 'Servidor intermediario quitado'
    if (-not $Silencioso) { Read-Host 'Presioná Enter para salir' | Out-Null }
    exit 0
}

# ---------------------------------------------------------------- Python
Paso 'Buscando Python...'
function Info-Python([string]$exe) {
    try {
        $s = @(Callado $exe -c "import sys,struct; print(sys.executable); print('%d.%d.%d' % sys.version_info[:3]); print(8*struct.calcsize('P')); print(1 if getattr(sys, '_is_gil_enabled', lambda: True)() else 0)")
        if ($LASTEXITCODE -eq 0 -and $s -and $s.Count -ge 4) {
            return [pscustomobject]@{ Ruta = $s[0].Trim(); Version = [version]$s[1].Trim(); Bits = $s[2].Trim(); Gil = ($s[3].Trim() -eq '1') }
        }
    } catch { }
    return $null
}
$rutas = New-Object System.Collections.Generic.List[string]
if (Get-Command py -ErrorAction SilentlyContinue) {
    foreach ($l in (Callado py -0p)) { if ($l -match '([A-Za-z]:\\.*?python\.exe)') { $rutas.Add($matches[1].Trim()) } }
}
foreach ($base in @('HKLM:\Software\Python', 'HKCU:\Software\Python')) {
    foreach ($e in (Get-ChildItem $base -ErrorAction SilentlyContinue)) {
        foreach ($v in (Get-ChildItem $e.PSPath -ErrorAction SilentlyContinue)) {
            $ip = Get-ItemProperty (Join-Path $v.PSPath 'InstallPath') -ErrorAction SilentlyContinue
            if ($ip -and $ip.ExecutablePath) { $rutas.Add($ip.ExecutablePath) }
        }
    }
}
foreach ($patron in @("$env:ProgramFiles\Python3*\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
                      "$env:SystemDrive\Python3*\python.exe")) {
    Get-ChildItem $patron -ErrorAction SilentlyContinue | ForEach-Object { $rutas.Add($_.FullName) }
}
Get-Command python.exe -All -ErrorAction SilentlyContinue | ForEach-Object {
    if ($_.Source -and $_.Source -notlike '*\WindowsApps\*') { $rutas.Add($_.Source) }
}
$python = $rutas | Where-Object { $_ -and (Test-Path $_) } | Select-Object -Unique |
    ForEach-Object { Info-Python $_ } | Where-Object { $_ -and $_.Bits -eq '64' -and $_.Gil -and $_.Version -ge [version]'3.12' -and $_.Version -lt [version]'3.16' } |
    Sort-Object Version -Descending | Select-Object -First 1
if (-not $python) {
    Fallar 'No se encontró Python 3.12 a 3.15 de 64 bits (la edición normal, no la "sin GIL"). Instalalo desde python.org (o instalá Puente Remoto, que lo instala solo) y volvé a ejecutar esto.'
}
Bien "Python $($python.Version) en $($python.Ruta)"

# ---------------------------------------------------------------- archivos
Paso "Instalando en $Dir..."
Callado schtasks.exe /End /TN $Tarea | Out-Null
New-Item -ItemType Directory -Force -Path $Dir, "$Dir\registros", "$Dir\datos" | Out-Null
# Acá están la clave y el certificado: control total sólo SYSTEM y Administradores. El servidor corre
# con la cuenta limitada «Servicio local» (S-1-5-19): puede LEER sus archivos y escribir sólo en
# registros\ y datos\. Si alguna vez se encontrara una falla en el servidor, desde internet no se
# podría tomar el control de esta PC.
Mostrando icacls.exe $Dir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-19:(OI)(CI)RX' | Out-Null
Mostrando icacls.exe "$Dir\registros" /grant:r '*S-1-5-19:(OI)(CI)M' | Out-Null
Mostrando icacls.exe "$Dir\datos" /grant:r '*S-1-5-19:(OI)(CI)M' | Out-Null
if ((Test-Path "$Dir\ids_registrados.json") -and -not (Test-Path "$Dir\datos\ids_registrados.json")) {
    Move-Item "$Dir\ids_registrados.json" "$Dir\datos\ids_registrados.json"    # de versiones anteriores
}
Copy-Item (Join-Path $Origen 'relay.py') "$Dir\relay.py" -Force
Copy-Item (Join-Path $Origen 'requirements.txt') "$Dir\requirements.txt" -Force

$venv = "$Dir\venv"
$vpy = "$venv\Scripts\python.exe"
# Se rehace si se creó con otro Python (por ejemplo una edición "sin GIL" de un intento anterior)
$cfgVenv = if (Test-Path "$venv\pyvenv.cfg") { Get-Content "$venv\pyvenv.cfg" -Raw } else { '' }
if (-not (Test-Path $vpy) -or -not $cfgVenv.ToLower().Contains($python.Ruta.ToLower())) {
    Remove-Item $venv -Recurse -Force -ErrorAction SilentlyContinue
    Mostrando $python.Ruta -m venv $venv | Out-Host
    if ($LASTEXITCODE -ne 0) { Fallar 'No se pudo crear el entorno de Python.' }
}
Paso 'Instalando librerías (verificadas con hash)...'
Mostrando $vpy -m pip install --disable-pip-version-check --no-warn-script-location -q --require-hashes --only-binary=:all: -r "$Dir\requirements.txt"
if ($LASTEXITCODE -ne 0) { Fallar 'No se pudieron instalar las librerías (cryptography).' }
Bien 'Librerías instaladas'

# ---------------------------------------------------------------- configuración
$confRuta = "$Dir\config.json"
$conf = @{}
if (Test-Path $confRuta) {
    (Get-Content $confRuta -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $conf[$_.Name] = $_.Value }
}
if ($Clave) { $conf.clave = $Clave }
if (-not $conf.clave) {
    $bytes = New-Object byte[] 24
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $conf.clave = ([Convert]::ToBase64String($bytes) -replace '[^A-Za-z0-9]', '').Substring(0, 24)
}
if ($Certificado -and $ClaveTLS) {
    Copy-Item $Certificado "$Dir\cert.pem" -Force
    Copy-Item $ClaveTLS "$Dir\clave_tls.pem" -Force
}
$conf.cert = "$Dir\cert.pem"
$conf.clave_tls = "$Dir\clave_tls.pem"
$conf.puerto = $Puerto
$conf.puerto_ws = $PuertoWS      # sólo en 127.0.0.1: lo usa cloudflared (Cloudflare Tunnel)
$conf.archivo_ids = "$Dir\datos\ids_registrados.json"
$conf.registro = "$Dir\registros\relay.log"
if ($DuckDNSDominio) { $conf.duckdns_dominio = $DuckDNSDominio }
if ($DuckDNSToken) { $conf.duckdns_token = $DuckDNSToken }
$conf | ConvertTo-Json | Set-Content -LiteralPath $confRuta -Encoding UTF8
$huella = (Mostrando $vpy "$Dir\relay.py" --generar-certificado --cert "$Dir\cert.pem" --clave-tls "$Dir\clave_tls.pem" | Select-Object -Last 1)
if ($LASTEXITCODE -ne 0 -or $huella -notmatch '^[0-9a-f]{64}$') { Fallar 'No se pudo crear o leer el certificado TLS.' }
Bien 'Clave y certificado TLS listos'

# ---------------------------------------------------------------- firewall
Paso "Abriendo el puerto TCP $Puerto en el firewall de Windows (sólo para la red local)..."
Get-NetFirewallRule -DisplayName $Regla -ErrorAction SilentlyContinue | Remove-NetFirewallRule
# Sólo equipos de la red local. Desde internet se entra por Cloudflare Tunnel (puerto $PuertoWS en
# 127.0.0.1), que no necesita ninguna regla porque la conexión sale desde esta PC.
New-NetFirewallRule -DisplayName $Regla -Direction Inbound -Protocol TCP -LocalPort $Puerto -Action Allow -Profile Any `
    -RemoteAddress LocalSubnet | Out-Null
Bien 'Firewall listo (sólo red local)'

# ---------------------------------------------------------------- arranque con Windows
Paso 'Configurando el arranque automático...'
$pyw = "$venv\Scripts\pythonw.exe"
$accion = New-ScheduledTaskAction -Execute $pyw -Argument "`"$Dir\relay.py`" --config `"$confRuta`"" -WorkingDirectory $Dir
$disparador = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\LOCAL SERVICE' -LogonType ServiceAccount -RunLevel Limited
$ajustes = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $Tarea -Action $accion -Trigger $disparador -Principal $principal -Settings $ajustes `
    -Description 'Servidor intermediario de Puente Remoto. Herramienta creada por Federico Bangher.' -Force | Out-Null
Start-ScheduledTask -TaskName $Tarea
Start-Sleep -Seconds 4

$escucha = Get-NetTCPConnection -LocalPort $Puerto -State Listen -ErrorAction SilentlyContinue
if (-not $escucha) {
    Get-Content "$Dir\registros\relay.log" -Tail 20 -ErrorAction SilentlyContinue
    Fallar "El servidor no quedó escuchando en el puerto $Puerto (arriba está su registro)."
}
Bien "Funcionando en el puerto $Puerto"
if ($PuertoWS -gt 0) {
    if (-not (Get-NetTCPConnection -LocalPort $PuertoWS -State Listen -ErrorAction SilentlyContinue)) {
        Get-Content "$Dir\registros\relay.log" -Tail 20 -ErrorAction SilentlyContinue
        Fallar "El servidor no quedó escuchando en el puerto local $PuertoWS (para Cloudflare)."
    }
    Bien "Listo para Cloudflare Tunnel: http://localhost:$PuertoWS"
}

$ips = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {
    $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' }).IPAddress -join ', '
Write-Host ''
Write-Host '==============================================================' -ForegroundColor White
Write-Host ' Servidor intermediario de Puente Remoto funcionando' -ForegroundColor Green
Write-Host "   IPs de esta PC : $ips      Puerto: $Puerto (TCP)"
Write-Host "   Clave          : $($conf.clave)"
Write-Host "   Huella TLS     : $huella"
if ($conf.duckdns_dominio) { Write-Host "   Nombre         : $($conf.duckdns_dominio).duckdns.org" }
Write-Host '==============================================================' -ForegroundColor White
Write-Host " Para internet: Cloudflare Tunnel -> servicio HTTP localhost:$PuertoWS"
Write-Host "   (o en el router: redirigí el puerto TCP $Puerto hacia la IP de esta PC)."
Write-Host " Registro: $Dir\registros\relay.log"
Write-Host ''
if (-not $Silencioso) { Read-Host 'Presioná Enter para salir' | Out-Null }

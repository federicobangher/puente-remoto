# Desinstalador de Puente Remoto 2
# Herramienta creada por Federico Bangher
#   -Silencioso : sin preguntas (conserva la configuración del usuario)
param([switch]$Silencioso, [switch]$BorrarConfiguracion)

$ErrorActionPreference = 'Continue'
$destino = Join-Path $env:LOCALAPPDATA 'Programs\PuenteRemoto'
$esAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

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

if (-not $esAdmin -and -not $Silencioso) {
    # Se pide administrador sólo para borrar las reglas del firewall
    try {
        Start-Process powershell.exe -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$($MyInvocation.MyCommand.Path)`"" -ErrorAction Stop
        exit 0
    } catch {
        Write-Host 'Sigo sin permisos de administrador (las reglas del firewall quedarán).' -ForegroundColor Gray
    }
}

if (-not $Silencioso) {
    $Host.UI.RawUI.WindowTitle = 'Desinstalar Puente Remoto'
    Write-Host '============================================' -ForegroundColor Red
    Write-Host '   Desinstalar Puente Remoto'
    Write-Host '   Herramienta creada por Federico Bangher'
    Write-Host '============================================' -ForegroundColor Red
    $r = Read-Host '¿Seguro que querés desinstalar Puente Remoto? (S/N)'
    if ($r -notmatch '^[sS]') { exit 0 }
}

Set-Location $env:TEMP
Write-Host 'Cerrando el programa...'
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*puente_remoto.py*' -or $_.Name -eq 'PuenteRemoto.exe' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 700

Write-Host 'Borrando accesos directos...'
Remove-Item (Join-Path ([Environment]::GetFolderPath('Programs')) 'Puente Remoto') -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Puente Remoto.lnk') -Force -ErrorAction SilentlyContinue
Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'PuenteRemoto' -ErrorAction SilentlyContinue
foreach ($t in @('Puente Remoto', 'Puente Remoto (segundo plano)', 'Puente Remoto (inicio con Windows)')) {
    & schtasks.exe /Delete /TN $t /F 2>$null | Out-Null
}

if ($esAdmin) {
    Write-Host 'Borrando reglas del firewall...'
    Remove-NetFirewallRule -DisplayName 'Puente Remoto*' -ErrorAction SilentlyContinue
}
Remove-Item 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PuenteRemoto' -Recurse -Force -ErrorAction SilentlyContinue

$cfg = Join-Path $env:APPDATA 'PuenteRemoto'
if (Test-Path $cfg) {
    $borrar = $BorrarConfiguracion
    if (-not $Silencioso) {
        $r = Read-Host '¿Borrar también tu configuración, identidad e historial? (S/N)'
        $borrar = $r -match '^[sS]'
    }
    if ($borrar) { Remove-Item $cfg -Recurse -Force -ErrorAction SilentlyContinue }
}

Write-Host 'Borrando archivos del programa...'
Remove-Item $destino -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path $destino) {
    Start-Process cmd.exe -ArgumentList "/c timeout /t 3 >nul & rmdir /s /q `"$destino`"" -WindowStyle Hidden
}
Write-Host 'Puente Remoto fue desinstalado.' -ForegroundColor Green
if (-not $Silencioso) {
    Write-Host '(Los archivos recibidos siguen en Descargas\Puente Remoto)'
    Read-Host 'Presioná Enter para cerrar' | Out-Null
}
exit 0

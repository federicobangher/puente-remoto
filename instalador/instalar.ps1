# Instalador de Puente Remoto 2
# Herramienta creada por Federico Bangher
#
#   INSTALAR.bat           instalación normal (con ventanas)
#   INSTALAR.bat /S        instalación silenciosa (para desplegar en muchas PCs;
#                          ejecutar como administrador; código de salida 0 = OK)
#   -Abrir [-Minimizado]   (lo usa la actualización automática) abre el programa al terminar
#   -ArchivoEstado <ruta>  (lo usa la actualización) deja ahí cómo terminó
param([switch]$Silencioso, [switch]$Abrir, [switch]$Minimizado, [string]$ArchivoEstado = '')

$ErrorActionPreference = 'Continue'
$raiz = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
# La versión sale del propio programa (antes estaba escrita a mano y quedó en 2.6.1)
$version = '?'
try {
    $m = Select-String -Path (Join-Path $raiz 'app\puente\__init__.py') -Pattern '^VERSION\s*=\s*"([^"]+)"' -ErrorAction Stop | Select-Object -First 1
    if ($m) { $version = $m.Matches[0].Groups[1].Value }
} catch { }
$destino = Join-Path $env:LOCALAPPDATA 'Programs\PuenteRemoto'
$registroInst = Join-Path $env:TEMP 'PuenteRemoto_instalacion.log'
$esAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
try { Start-Transcript -Path $registroInst -Force | Out-Null } catch { }
if (-not $Silencioso) { $Host.UI.RawUI.WindowTitle = $(if ($ArchivoEstado) { 'Actualizando Puente Remoto' } else { 'Instalador de Puente Remoto' }) }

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

function Paso($t)   { Write-Host ''; Write-Host "==> $t" -ForegroundColor Red }
function Bien($t)   { Write-Host "    $t" -ForegroundColor Green }
function Aviso($t)  { Write-Host "    $t" -ForegroundColor Gray }
function Guardar-Estado([string]$resultado, [string]$mensaje) {
    if (-not $ArchivoEstado) { return }
    try {
        @{ version = $version; resultado = $resultado; mensaje = $mensaje; log = $registroInst;
           fecha = (Get-Date).ToString('s') } | ConvertTo-Json | Set-Content -LiteralPath $ArchivoEstado -Encoding UTF8
    } catch { }
}
function Fallar($t) {
    Guardar-Estado 'error' $t
    Write-Host ''
    Write-Host "ERROR: $t" -ForegroundColor Red
    Write-Host "Detalle completo en: $registroInst"
    try { Stop-Transcript | Out-Null } catch { }
    if (-not $Silencioso) { Read-Host 'Presioná Enter para salir' | Out-Null }
    exit 1
}

# Versiones de Python con librerías verificadas (hashes en requirements.txt)
$minSoportada = [version]'3.12'
$maxSoportada = [version]'3.15'

function Menor([version]$v) { return [version]"$($v.Major).$($v.Minor)" }

function Info-Python([string]$exe) {
    try {
        $salida = & $exe -c "import sys,struct,importlib.util as u; print(sys.executable); print('%d.%d.%d' % sys.version_info[:3]); print(8*struct.calcsize('P')); print(1 if u.find_spec('tkinter') else 0); print(1 if getattr(sys, '_is_gil_enabled', lambda: True)() else 0)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $salida -and $salida.Count -ge 5) {
            return [pscustomobject]@{
                Ruta = $salida[0].Trim(); Version = [version]$salida[1].Trim()
                Bits = $salida[2].Trim(); Tk = ($salida[3].Trim() -eq '1'); Gil = ($salida[4].Trim() -eq '1')
            }
        }
    } catch { }
    return $null
}

function Pythons-Instalados {
    # Busca TODAS las instalaciones: lanzador py, registro (PEP 514), carpetas comunes y PATH
    $rutas = New-Object System.Collections.Generic.List[string]
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($l in (& py -0p 2>$null)) {
            if ($l -match '([A-Za-z]:\\.*?python\.exe)') { $rutas.Add($matches[1].Trim()) }
        }
    }
    foreach ($base in @('HKCU:\Software\Python', 'HKLM:\Software\Python')) {
        foreach ($empresa in (Get-ChildItem $base -ErrorAction SilentlyContinue)) {
            foreach ($ver in (Get-ChildItem $empresa.PSPath -ErrorAction SilentlyContinue)) {
                $ip = Get-ItemProperty (Join-Path $ver.PSPath 'InstallPath') -ErrorAction SilentlyContinue
                if ($ip -and $ip.ExecutablePath) { $rutas.Add($ip.ExecutablePath) }
                elseif ($ip -and $ip.'(default)') { $rutas.Add((Join-Path $ip.'(default)' 'python.exe')) }
            }
        }
    }
    foreach ($patron in @("$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:ProgramFiles\Python3*\python.exe",
                          "$env:SystemDrive\Python3*\python.exe", "$env:LOCALAPPDATA\Python\pythoncore-3*\python.exe")) {
        Get-ChildItem $patron -ErrorAction SilentlyContinue | ForEach-Object { $rutas.Add($_.FullName) }
    }
    Get-Command python.exe -All -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.Source -and $_.Source -notlike '*\Microsoft\WindowsApps\python.exe') { $rutas.Add($_.Source) }
    }
    $vistos = @{}
    $lista = @()
    foreach ($r in $rutas) {
        if (-not $r -or -not (Test-Path $r) -or $vistos.ContainsKey($r.ToLower())) { continue }
        $vistos[$r.ToLower()] = $true
        $i = Info-Python $r
        if ($i -and -not $vistos.ContainsKey('#' + $i.Ruta.ToLower())) {
            $vistos['#' + $i.Ruta.ToLower()] = $true
            $lista += $i
        }
    }
    return @($lista | Sort-Object Version -Descending)
}

function Elegir-Python($lista) {
    # La versión MÁS NUEVA instalada que sea de 64 bits, con tkinter y soportada
    return $lista | Where-Object {
        $_.Bits -eq '64' -and $_.Tk -and $_.Gil -and $_.Version -ge $minSoportada -and (Menor $_.Version) -le $maxSoportada
    } | Select-Object -First 1
}

$script:versionesPython = $null
function Ultima-Python {
    # Consulta en python.org cuál es la última versión estable publicada (una sola vez)
    if ($null -ne $script:versionesPython) { return $script:versionesPython }
    $script:versionesPython = @()
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $rel = Invoke-RestMethod 'https://www.python.org/api/v2/downloads/release/?is_published=true&pre_release=false' -UseBasicParsing -TimeoutSec 15
        $versiones = foreach ($x in $rel) {
            if ($x.name -match '^Python 3\.(\d+)\.(\d+)$') { [version]"3.$($matches[1]).$($matches[2])" }
        }
        $script:versionesPython = @($versiones | Sort-Object -Descending -Unique)
        return $script:versionesPython
    } catch {
        Aviso "No se pudo consultar python.org: $($_.Exception.Message)"
        return @()
    }
}

function Instalar-Ultima-Python {
    $todas = Ultima-Python
    $ultima = $todas | Select-Object -First 1
    $candidata = $todas | Where-Object { (Menor $_) -le $maxSoportada -and $_ -ge $minSoportada } | Select-Object -First 1
    if ($ultima -and $candidata -and (Menor $ultima) -gt $maxSoportada) {
        Aviso "La última de python.org es $ultima, pero las librerías todavía no están verificadas para ella: se instala $candidata."
    }
    if ($candidata) {
        Aviso "Instalando Python $candidata (la versión estable más nueva) desde python.org..."
        $instalador = Join-Path $env:TEMP "python-$candidata-amd64.exe"
        try {
            Invoke-WebRequest "https://www.python.org/ftp/python/$candidata/python-$candidata-amd64.exe" -OutFile $instalador -UseBasicParsing
            $firma = Get-AuthenticodeSignature $instalador
            if ($firma.Status -ne 'Valid' -or $firma.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
                Remove-Item $instalador -Force -ErrorAction SilentlyContinue
                Fallar 'El instalador de Python descargado NO tiene una firma digital válida. Se canceló por seguridad.'
            }
            Bien 'Firma digital de Python verificada'
            $p = Start-Process $instalador -ArgumentList '/quiet InstallAllUsers=0 PrependPath=1 Include_tcltk=1 Include_launcher=1 InstallLauncherAllUsers=0 Include_test=0' -Wait -PassThru
            Remove-Item $instalador -Force -ErrorAction SilentlyContinue
            if ($p.ExitCode -eq 0 -or $p.ExitCode -eq 3010) { return }
            Aviso "El instalador de Python terminó con código $($p.ExitCode)."
        } catch {
            Aviso "No se pudo descargar desde python.org: $($_.Exception.Message)"
        }
    }
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        # plan B: winget, empezando por la versión soportada más nueva
        for ($m = $maxSoportada.Minor; $m -ge $minSoportada.Minor; $m--) {
            Aviso "Probando con winget: Python 3.$m ..."
            & winget install -e --id "Python.Python.3.$m" --scope user --silent --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -eq 0) { return }
        }
    }
}

Write-Host '============================================' -ForegroundColor Red
Write-Host "   Puente Remoto $version - Instalación"
Write-Host '   Herramienta creada por Federico Bangher'
Write-Host '============================================' -ForegroundColor Red

if (-not (Test-Path (Join-Path $raiz 'app\puente_remoto.py'))) {
    Fallar 'No encuentro la carpeta "app". Descomprimí todo el paquete antes de instalar.'
}
if (-not [Environment]::Is64BitOperatingSystem) { Fallar 'Puente Remoto necesita Windows de 64 bits.' }

# ---------------------------------------------------------------- Python
Paso 'Buscando Python instalado...'
$instalados = Pythons-Instalados
foreach ($p in $instalados) {
    $nota = ''
    if ($p.Bits -ne '64') { $nota = ' (32 bits: no sirve)' }
    elseif (-not $p.Tk) { $nota = ' (sin tkinter: no sirve)' }
    elseif (-not $p.Gil) { $nota = ' (edición sin GIL: no sirve)' }
    elseif ((Menor $p.Version) -gt $maxSoportada) { $nota = " (todavía no verificada; se verifica hasta $maxSoportada)" }
    elseif ($p.Version -lt $minSoportada) { $nota = ' (muy vieja)' }
    Aviso "Encontrado: Python $($p.Version)$nota  -  $($p.Ruta)"
}
$elegido = Elegir-Python $instalados
if (-not $elegido) {
    Aviso 'No hay un Python que sirva. Se instala la última versión.'
    Instalar-Ultima-Python
    $elegido = Elegir-Python (Pythons-Instalados)
    if (-not $elegido) { Fallar 'No se pudo instalar Python. Instalá la última versión de 64 bits desde python.org y volvé a ejecutar INSTALAR.bat' }
}
$py = $elegido.Ruta
Bien "Se usa Python $($elegido.Version) (la más nueva instalada que sirve)"
$ultimaOficial = Ultima-Python | Where-Object { (Menor $_) -le $maxSoportada } | Select-Object -First 1
if ($ultimaOficial -and $ultimaOficial -gt $elegido.Version) {
    Aviso "Hay una versión más nueva de Python: $ultimaOficial (podés actualizar cuando quieras; Puente Remoto se adapta solo al reinstalar)."
}

# ---------------------------------------------------------------- cerrar si está abierto
Paso 'Cerrando Puente Remoto si está abierto...'
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*puente_remoto.py*' -or $_.Name -eq 'PuenteRemoto.exe' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 300

# ---------------------------------------------------------------- copiar
Paso "Copiando archivos a $destino ..."
New-Item -ItemType Directory -Force -Path $destino | Out-Null
Remove-Item "$destino\app" -Recurse -Force -ErrorAction SilentlyContinue
Copy-Item -Path (Join-Path $raiz 'app') -Destination $destino -Recurse -Force
Copy-Item -Path (Join-Path $raiz 'instalador\desinstalar.ps1') -Destination $destino -Force
Get-ChildItem "$destino\app" -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
Bien 'Listo'

# ---------------------------------------------------------------- entorno y librerías
Paso 'Preparando el entorno de Python y las librerías (verificadas con SHA-256)...'
$vpy = "$destino\venv\Scripts\python.exe"
if (Test-Path $vpy) {
    # Se reusa sólo si se armó con ESTE mismo Python y no con la edición "sin GIL"
    # (las dos pueden estar en la misma carpeta: python.exe y python3.15t.exe).
    $infoVenv = & $vpy -c "import sys; print(getattr(sys,'_base_executable',sys.executable).lower()); print(1 if getattr(sys,'_is_gil_enabled',lambda: True)() else 0)" 2>$null
    $mismo = ($LASTEXITCODE -eq 0 -and $infoVenv -and $infoVenv.Count -ge 2 -and
              $infoVenv[0].Trim() -eq $py.ToLower() -and $infoVenv[1].Trim() -eq '1')
    if (-not $mismo) {
        Aviso 'El entorno anterior usaba otro Python: se rehace con el elegido.'
        Remove-Item "$destino\venv" -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Preparar-Entorno {
    if (-not (Test-Path $vpy)) {
        & $py -m venv "$destino\venv"
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $vpy)) { Fallar 'No se pudo crear el entorno de Python.' }
    }
    # Sin actualizar pip (no hace falta y sería una descarga sin verificar)
    Aviso 'Descargando e instalando las librerías (puede tardar un par de minutos)...'
    & $vpy -m pip install --disable-pip-version-check --no-input -q --require-hashes --only-binary=:all: -r "$destino\app\requirements.txt"
    if ($LASTEXITCODE -ne 0) { Fallar 'No se pudieron instalar las librerías (¿hay internet? ¿proxy? ¿el antivirus las bloqueó?).' }
}

function Texto-Salida($salida) {
    # PowerShell 5.1 envuelve cada línea de error de Python en un ErrorRecord
    # ("System.Management.Automation.RemoteException"): se recupera el texto real.
    $lineas = foreach ($l in $salida) {
        if ($l -is [System.Management.Automation.ErrorRecord]) {
            if ($l.TargetObject -is [string]) { $l.TargetObject } else { $l.Exception.Message }
        } else { "$l" }
    }
    return (($lineas | Where-Object { $_ -ne 'System.Management.Automation.RemoteException' }) -join "`n")
}

function Probar-Librerias([string]$modulos) {
    # Devuelve '' si todo importa bien; si no, el error de Python (para mostrarlo)
    $salida = & $vpy -c "import $modulos; print('ok')" 2>&1
    $codigo = $LASTEXITCODE
    if ($codigo -eq 0) { return '' }
    $texto = Texto-Salida $salida
    if (-not $texto.Trim()) { $texto = "Python terminó con el código $codigo" }
    return $texto
}

function Ultima-Linea([string]$t) {
    return ($t -split "`n" | Where-Object { $_.Trim() } | Select-Object -Last 1).Trim()
}

# numpy sólo acelera la detección de cambios de pantalla: si no carga, el programa
# usa otro método casi igual de rápido. Las demás librerías sí son imprescindibles.
$esenciales = 'mss, PIL, cryptography, spake2, tkinter'
# Si el entorno ya tiene exactamente estas librerías (mismo requirements.txt y mismo
# Python), no se vuelve a descargar nada: sólo se comprueba que carguen.
$marcaLibrerias = "$destino\venv\puente_librerias.txt"
$huellaLibrerias = "$((Get-FileHash "$destino\app\requirements.txt" -Algorithm SHA256).Hash)|$($py.ToLower())"
$yaListas = (Test-Path $vpy) -and (Test-Path $marcaLibrerias) -and
            ("$(Get-Content $marcaLibrerias -Raw -ErrorAction SilentlyContinue)").Trim() -eq $huellaLibrerias
if ($yaListas) {
    Aviso 'Las librerías ya estaban instaladas y verificadas: no hace falta descargarlas.'
} else {
    Remove-Item $marcaLibrerias -Force -ErrorAction SilentlyContinue
    Preparar-Entorno
}
$errorLib = Probar-Librerias $esenciales
if ($errorLib) {
    Aviso 'Algunas librerías no cargaron. Se rehace el entorno desde cero y se prueba otra vez...'
    Write-Host $errorLib -ForegroundColor DarkGray
    Remove-Item "$destino\venv" -Recurse -Force -ErrorAction SilentlyContinue
    Preparar-Entorno
    $errorLib = Probar-Librerias $esenciales
}
# numpy: rehacer el entorno no lo arregla (es la PC, no la instalación), así que no se insiste
$errorNumpy = Probar-Librerias 'numpy'
if ($errorLib) {
    Write-Host $errorLib -ForegroundColor DarkGray
    Fallar "Las librerías no quedaron bien instaladas: $(Ultima-Linea $errorLib)"
}
if ($errorNumpy) {
    $cpu = try { (Get-CimInstance Win32_Processor -ErrorAction Stop | Select-Object -First 1).Name.Trim() } catch { 'desconocido' }
    Aviso "numpy no funciona en esta PC ($(Ultima-Linea $errorNumpy))"
    Aviso "Procesador: $cpu"
    Aviso 'No hace falta: Puente Remoto usa otro método para detectar los cambios de pantalla.'
}
Set-Content -Path $marcaLibrerias -Value $huellaLibrerias -Encoding ASCII
Bien 'Librerías instaladas y verificadas'

# ---------------------------------------------------------------- autoprueba
Paso 'Autoprueba de seguridad...'
& $vpy -c "import sys; sys.path.insert(0, r'$destino\app'); from puente import protocolo as P, secretos as S; assert S.METODO == 'dpapi'; assert S.desproteger(S.proteger(b'ok')) == b'ok'; assert P.es_password_temporal('abcd-ef23'); print('ok')"
if ($LASTEXITCODE -ne 0) { Fallar 'La autoprueba falló (DPAPI / módulos).' }
Bien 'DPAPI y módulos de cifrado funcionando'

# ---------------------------------------------------------------- accesos directos
Paso 'Creando accesos directos...'
$ws = New-Object -ComObject WScript.Shell
$pyw = "$destino\venv\Scripts\pythonw.exe"
function Crear-Acceso([string]$ruta, [string]$exe, [string]$argumentos, [string]$descripcion) {
    $l = $ws.CreateShortcut($ruta)
    $l.TargetPath = $exe
    $l.Arguments = $argumentos
    $l.WorkingDirectory = "$destino\app"
    $l.IconLocation = "$destino\app\puente\icono.ico,0"
    $l.Description = $descripcion
    $l.Save()
}
$carpetaMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Puente Remoto'
New-Item -ItemType Directory -Force -Path $carpetaMenu | Out-Null
$accesoMenu = Join-Path $carpetaMenu 'Puente Remoto.lnk'
Crear-Acceso $accesoMenu $pyw "`"$destino\app\puente_remoto.py`"" 'Puente Remoto - control remoto seguro'
Crear-Acceso (Join-Path $carpetaMenu 'Desinstalar Puente Remoto.lnk') "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" "-NoProfile -ExecutionPolicy Bypass -File `"$destino\desinstalar.ps1`"" 'Desinstalar Puente Remoto'
Crear-Acceso (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Puente Remoto.lnk') $pyw "`"$destino\app\puente_remoto.py`"" 'Puente Remoto - control remoto seguro'
Bien 'Menú Inicio y Escritorio'

# ---------------------------------------------------------------- siempre como administrador
# Tareas programadas con "máximos privilegios": el programa se abre siempre como
# administrador (acceso total, también sobre ventanas de administrador) sin que
# Windows pregunte cada vez.
Paso 'Configurando para que abra siempre como administrador...'
$run = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$conWindows = [bool](Get-ItemProperty -Path $run -Name 'PuenteRemoto' -ErrorAction SilentlyContinue)
$tareaInicio = Get-ScheduledTask -TaskName 'Puente Remoto (inicio con Windows)' -ErrorAction SilentlyContinue
if ($tareaInicio -and $tareaInicio.Settings.Enabled) { $conWindows = $true }
$tareasOk = $false
if ($esAdmin) {
    $argsTareas = @("$destino\app\puente_remoto.py", '--instalar-tareas')
    if ($conWindows) { $argsTareas += '--inicio' }
    & $vpy @argsTareas 2>$null
    if ($LASTEXITCODE -eq 0) {
        $tareasOk = $true
        Bien 'Listo: abre como administrador sin preguntar'
    } else {
        Aviso 'No se pudieron crear las tareas; Windows va a pedir permiso al abrir el programa.'
    }
} else {
    Aviso 'Sin permisos de administrador: Windows va a pedir permiso cada vez que se abra el programa.'
}
if (-not $tareasOk -and $conWindows) {
    Set-ItemProperty -Path $run -Name 'PuenteRemoto' -Value "`"$pyw`" `"$destino\app\puente_remoto.py`" --minimizado"
}

# ---------------------------------------------------------------- firewall y política
Paso 'Configurando el Firewall de Windows...'
if ($esAdmin) {
    Remove-NetFirewallRule -DisplayName 'Puente Remoto*' -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName 'Puente Remoto (conexiones TCP 47070-47079)' -Direction Inbound -Protocol TCP -LocalPort 47070-47079 -Action Allow -Profile Private,Domain | Out-Null
    New-NetFirewallRule -DisplayName 'Puente Remoto (búsqueda UDP 7071)' -Direction Inbound -Protocol UDP -LocalPort 7071 -Action Allow -Profile Private,Domain | Out-Null
    $base = & $vpy -c "import sys,os; print(os.path.dirname(getattr(sys,'_base_executable',sys.executable)))" 2>$null
    foreach ($exe in @("$base\python.exe", "$base\pythonw.exe")) {
        if (Test-Path $exe) {
            New-NetFirewallRule -DisplayName "Puente Remoto (programa $([IO.Path]::GetFileName($exe)))" -Direction Inbound -Program $exe -Action Allow -Profile Private,Domain | Out-Null
        }
    }
    Bien 'Reglas creadas (sólo redes privadas y de dominio)'
    # Carpeta de política: sólo administradores pueden escribirla
    $pol = Join-Path $env:ProgramData 'PuenteRemoto'
    New-Item -ItemType Directory -Force -Path $pol | Out-Null
    & icacls $pol /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
    Bien "Carpeta de política protegida: $pol"
} else {
    Aviso 'Sin permisos de administrador: cuando Windows pregunte por el firewall, tocá "Permitir".'
}

# ---------------------------------------------------------------- registro de desinstalación
Paso 'Registrando en "Aplicaciones instaladas"...'
$k = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PuenteRemoto'
New-Item -Path $k -Force | Out-Null
Set-ItemProperty -Path $k -Name DisplayName -Value 'Puente Remoto'
Set-ItemProperty -Path $k -Name DisplayVersion -Value $version
Set-ItemProperty -Path $k -Name Publisher -Value 'Federico Bangher'
Set-ItemProperty -Path $k -Name DisplayIcon -Value "$destino\app\puente\icono.ico"
Set-ItemProperty -Path $k -Name InstallLocation -Value $destino
Set-ItemProperty -Path $k -Name UninstallString -Value "`"$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe`" -NoProfile -ExecutionPolicy Bypass -File `"$destino\desinstalar.ps1`""
Set-ItemProperty -Path $k -Name QuietUninstallString -Value "`"$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe`" -NoProfile -ExecutionPolicy Bypass -File `"$destino\desinstalar.ps1`" -Silencioso"
New-ItemProperty -Path $k -Name NoModify -Value 1 -PropertyType DWord -Force | Out-Null
New-ItemProperty -Path $k -Name NoRepair -Value 1 -PropertyType DWord -Force | Out-Null
Bien 'Listo'

Write-Host ''
Write-Host '============================================' -ForegroundColor Red
Write-Host "   Puente Remoto $version quedó instalado." -ForegroundColor Green
Write-Host '============================================' -ForegroundColor Red
try { Stop-Transcript | Out-Null } catch { }
Guardar-Estado 'ok' ''
if (-not $Silencioso -or $Abrir) {
    $tarea = if ($Minimizado) { 'Puente Remoto (segundo plano)' } else { 'Puente Remoto' }
    if ($tareasOk) {
        # se abre como administrador por la tarea programada
        & schtasks.exe /Run /TN $tarea | Out-Null
    } elseif ($esAdmin) {
        Start-Process explorer.exe -ArgumentList "`"$accesoMenu`""
    } else {
        $argumentos = "`"$destino\app\puente_remoto.py`""
        if ($Minimizado) { $argumentos += ' --minimizado' }
        Start-Process $pyw -ArgumentList $argumentos -WorkingDirectory "$destino\app"
    }
    if (-not $Silencioso) { Start-Sleep -Seconds 3 }
}
exit 0

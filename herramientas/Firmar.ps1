<#
.SYNOPSIS
    Firma una versión publicada de Puente Remoto con TU clave (la que nunca sube a GitHub). Doble clic en Firmar.cmd.

.DESCRIPTION
    GitHub arma y publica cada versión; cada equipo se actualiza solo SÓLO si esa versión está firmada con una clave
    que el programa trae adentro (app/puente/claves_de_firma.txt). La clave privada queda en esta PC (almacén de
    certificados de Windows, protegida con contraseña): aunque alguien entre a la cuenta de GitHub, no puede firmar
    una versión falsa. Es el mismo sistema que Actualizador.

    La primera vez crea la clave (pide una contraseña), ofrece guardar un respaldo (.pfx con contraseña: en un
    pendrive) y sube la clave PÚBLICA al proyecto para que la versión siguiente la traiga adentro.
    Cada versión: muestra qué se va a firmar, baja las entregas publicadas, comprueba su SHA-256, las firma (pide la
    contraseña de la clave) y sube «<entrega>.firma» al lado de cada una. Firmá sólo versiones que sabés que pediste.

.EXAMPLE
    Firmar.cmd                      la última versión publicada
    Firmar.cmd -Version 2.6.1
    Firmar.cmd -Respaldo E:\        guarda (otra vez) el respaldo de la clave en E:\
    Firmar.cmd -SoloLista           firma sólo la lista de servidores (servidores.json), por ejemplo
                                    después de agregar o cambiar un servidor (subí también "version")

    Herramienta creada por Federico Bangher
#>
[CmdletBinding()]
param(
    [string]$Version,
    [string]$Repo = 'federicobangher/puente-remoto',
    [string]$Respaldo,
    [switch]$SoloLista
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. (Join-Path $PSScriptRoot 'Firma.ps1')

if ($Repo -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$') { throw "Proyecto no válido: $Repo" }

# --- GitHub CLI
$gh = Find-GhFirma
if (-not $gh) {
    Write-Host 'No está GitHub CLI: se instala con winget (GitHub.cli)...'
    $w = Find-Winget
    if ($w) { & $w install --id GitHub.cli --exact --silent --accept-package-agreements --accept-source-agreements }
    $gh = Find-GhFirma
    if (-not $gh) { throw 'No se pudo instalar GitHub CLI. Instalalo desde https://cli.github.com y volvé a ejecutar Firmar.cmd.' }
}
function Invoke-Gh([string[]]$Argumentos) {
    $antes = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $salida = & $gh @Argumentos 2>&1 | ForEach-Object { [string]$_ }; return @{ Ok = ($LASTEXITCODE -eq 0); Texto = ($salida -join "`n") } }
    finally { $ErrorActionPreference = $antes }
}
if (-not (Invoke-Gh @('auth', 'status', '--hostname', 'github.com')).Ok) {
    Write-Host 'Iniciá sesión en GitHub (una sola vez): se abre el navegador.' -ForegroundColor Red
    $antes = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $gh auth login --hostname github.com --git-protocol https --web } finally { $ErrorActionPreference = $antes }
    if (-not (Invoke-Gh @('auth', 'status', '--hostname', 'github.com')).Ok) { throw 'No se inició sesión en GitHub.' }
}

# --- La clave
$cert = Get-ClaveDeFirma $NombreClaveFirma
if (-not $cert) {
    Write-Paso 'Primera vez: no hay clave de firma de Puente Remoto en esta PC'
    Write-Host 'Se crea ahora. Windows te va a pedir una contraseña para protegerla: elegí una que no olvides (se pide cada vez que firmás).'
    Write-Host 'Si perdés la clave (y su respaldo), los equipos dejan de actualizarse solos hasta instalar a mano una versión con una clave nueva.' -ForegroundColor Red
    $r = Read-Host '¿Crear la clave de firma? [S/n]'
    if ($r -match '^(n|no)$') { throw 'No se creó la clave: no se firmó nada.' }
    $cert = New-ClaveDeFirma -Nombre $NombreClaveFirma
    Write-Host "Clave creada. Identificador: $((Get-LineaClavePublica $cert).Split(' ')[0])" -ForegroundColor Green
    Write-Paso 'Respaldo de la clave'
    Write-Host 'Guardá un respaldo (archivo .pfx con contraseña) en un pendrive y guardalo aparte. Sin respaldo, si se rompe esta PC no se puede firmar más.'
    if (-not $Respaldo) { $Respaldo = Read-Host 'Carpeta para el respaldo (Enter = Escritorio; después copialo a un pendrive)' }
    if (-not $Respaldo) { $Respaldo = [Environment]::GetFolderPath('Desktop') }
}
if ($Respaldo) { Save-RespaldoClave -Cert $cert -Carpeta $Respaldo }

# La clave pública tiene que estar en el proyecto (si ya está, no hace nada)
Write-Paso "Clave pública en $Repo"
Publish-ClavePublica -Linea (Get-LineaClavePublica $cert) -Repo $Repo

if ($SoloLista) {
    Publish-FirmaLista -Cert $cert -Repo $Repo
    return
}

# --- Qué versión
if (-not $Version) {
    $v = Invoke-Gh @('release', 'view', '--repo', $Repo, '--json', 'tagName', '--jq', '.tagName')
    if (-not $v.Ok -or -not $v.Texto) { throw "No se pudo leer la última versión publicada en $Repo." }
    $Version = $v.Texto.Trim().TrimStart('v')
}
$Version = $Version.Trim().TrimStart('v')
if ($Version -notmatch '^\d{1,4}(\.\d{1,6}){2}$') { throw "Versión no válida: $Version" }
$tag = "v$Version"
$info = Invoke-Gh @('release', 'view', $tag, '--repo', $Repo, '--json', 'name,publishedAt,author,assets', '--jq',
                    '.name + " | publicada " + .publishedAt + " por " + .author.login + " | " + ([.assets[].name] | join(", "))')
if (-not $info.Ok) { throw "No existe la versión $tag en $Repo." }
Write-Paso "Versión a firmar: $tag"
Write-Host $info.Texto
Write-Host 'Firmala sólo si es una versión que pediste (si no la reconocés, no la firmes y avisá).' -ForegroundColor Red
$r = Read-Host "¿Firmar Puente Remoto $Version? [s/N]"
if ($r -notmatch '^(s|si|sí|y|yes)$') { throw 'No se firmó nada.' }

# --- Bajar, comprobar, firmar y subir
$tmp = Join-Path ([IO.Path]::GetTempPath()) ('PuenteRemoto-firma-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null
try {
    $d = Invoke-Gh @('release', 'download', $tag, '--repo', $Repo, '--dir', $tmp, '--pattern', '*.zip', '--pattern', '*.7z', '--pattern', '*.sha256')
    if (-not $d.Ok) { throw "No se pudieron bajar las entregas de $tag`n$($d.Texto)" }
    $firmas = New-Object System.Collections.ArrayList
    $entregas = @(Get-ChildItem -LiteralPath $tmp -File | Where-Object { $_.Extension -eq '.zip' -or $_.Extension -eq '.7z' } | Sort-Object Name)
    if ($entregas.Count -eq 0) { throw "La versión $tag no tiene entregas (.zip o .7z)." }
    foreach ($e in $entregas) {
        if ($e.Name -notmatch ('^PuenteRemoto-' + [regex]::Escape($Version) + '(-portable)?\.(zip|7z)$')) { Write-Host "  (se saltea $($e.Name): no es una entrega de esta versión)"; continue }
        $sha = (Get-FileHash -LiteralPath $e.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        $shaArchivo = Join-Path $tmp ($e.Name + '.sha256')
        if (-not (Test-Path -LiteralPath $shaArchivo)) { throw "$($e.Name) no tiene su .sha256 publicado: no se firma nada." }
        $publicado = ([IO.File]::ReadAllText($shaArchivo) -split '\s+')[0].ToLowerInvariant()
        if ($publicado -ne $sha) { throw "$($e.Name) no coincide con su .sha256 publicado: no se firma nada." }
        $texto = New-TextoFirma -Cert $cert -Archivo $e.Name -Version $Version -Sha256 $sha
        if (-not (Test-FirmaPropia -Cert $cert -Archivo $e.Name -Version $Version -Sha256 $sha -Texto $texto)) {
            throw "La firma recién hecha de $($e.Name) no se pudo verificar."
        }
        $destino = Join-Path $tmp ($e.Name + '.firma')
        [IO.File]::WriteAllText($destino, $texto, (New-Object Text.UTF8Encoding($false)))
        [void]$firmas.Add($destino)
        Write-Host "  $($e.Name)  SHA-256 $sha  firmada" -ForegroundColor Green
    }
    if ($firmas.Count -eq 0) { throw 'No se firmó ninguna entrega.' }
    Write-Paso "Subiendo las firmas a $tag"
    $u = Invoke-Gh (@('release', 'upload', $tag) + @($firmas.ToArray()) + @('--repo', $Repo, '--clobber'))
    if (-not $u.Ok) { throw "GitHub no aceptó las firmas`n$($u.Texto)" }
    Write-Paso "Listo: Puente Remoto $Version firmado. Los equipos se actualizan solos la próxima vez que busquen actualizaciones."
    Publish-FirmaLista -Cert $cert -Repo $Repo
} finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}

# Funciones de la firma propia de las versiones de Puente Remoto (el mismo sistema que Actualizador).
# Las usan Firmar.ps1 y la prueba automática de GitHub. Windows PowerShell 5.1.
# Herramienta creada por Federico Bangher

$NombreClaveFirma = 'Puente Remoto - firma de versiones'
$NombreClavePrueba = 'Puente Remoto - firma de PRUEBA'
$RutaClavesEnProyecto = 'app/puente/claves_de_firma.txt'

function Write-Paso([string]$Texto) {
    Write-Host ''
    Write-Host "=== $Texto" -ForegroundColor Red
}

function Find-Winget {
    $c = Get-Command winget.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) { return $c.Source }
    if ($env:LOCALAPPDATA) {
        $alias = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\winget.exe'
        if (Test-Path -LiteralPath $alias) { return $alias }
    }
    return $null
}

function Find-GhFirma {
    $c = Get-Command gh -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($p in @((Join-Path $env:ProgramFiles 'GitHub CLI\gh.exe'), (Join-Path ${env:ProgramFiles(x86)} 'GitHub CLI\gh.exe'), (Join-Path $env:LOCALAPPDATA 'Programs\GitHub CLI\gh.exe'))) {
        if ($p -and (Test-Path -LiteralPath $p)) { return $p }
    }
    return $null
}

function Get-IdClave([byte[]]$Modulo) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash($Modulo)).Replace('-', '').Substring(0, 16).ToLowerInvariant()) } finally { $sha.Dispose() }
}

# La clave (certificado con su clave privada) en el almacén de esta cuenta; la más nueva si hubiera varias.
function Get-ClaveDeFirma([string]$Nombre) {
    return Get-ChildItem -Path 'Cert:\CurrentUser\My' | Where-Object { $_.FriendlyName -eq $Nombre -and $_.HasPrivateKey } |
           Sort-Object NotBefore -Descending | Select-Object -First 1
}

# RSA de 3072 bits en el proveedor de claves de Windows. Con contraseña (ProtectHigh): Windows la pide al crearla y en cada firma.
function New-ClaveDeFirma([string]$Nombre, [switch]$SinContrasena) {
    $p = @{
        Subject = 'CN=' + $Nombre; FriendlyName = $Nombre; Type = 'CodeSigningCert'
        KeyAlgorithm = 'RSA'; KeyLength = 3072; HashAlgorithm = 'SHA256'; KeyUsage = 'DigitalSignature'
        KeyExportPolicy = 'Exportable'; Provider = 'Microsoft Software Key Storage Provider'
        CertStoreLocation = 'Cert:\CurrentUser\My'; NotAfter = (Get-Date).AddYears(30)
    }
    if (-not $SinContrasena) { $p.KeyProtection = 'ProtectHigh' }
    return New-SelfSignedCertificate @p
}

function Get-ClavePublicaRsa($Cert) {
    $pub = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPublicKey($Cert)
    try { return $pub.ExportParameters($false) } finally { $pub.Dispose() }
}

# «identificador módulo-base64 exponente-base64 comentario»: la línea para claves_de_firma.txt.
function Get-LineaClavePublica($Cert) {
    $p = Get-ClavePublicaRsa $Cert
    return (Get-IdClave $p.Modulus) + ' ' + [Convert]::ToBase64String($p.Modulus) + ' ' + [Convert]::ToBase64String($p.Exponent) +
           ' Fede ' + (Get-Date -Format 'yyyy-MM-dd')
}

function Get-MensajeFirma([string]$Archivo, [string]$Version, [string]$Sha256) {
    return 'PuenteRemoto|1|' + $Archivo.Trim() + '|' + $Version.Trim() + '|' + $Sha256.Trim().ToLowerInvariant()
}

# El contenido de «<entrega>.firma» (lo verifica puente/actualizacion.py).
function New-TextoFirma($Cert, [string]$Archivo, [string]$Version, [string]$Sha256) {
    $p = Get-ClavePublicaRsa $Cert
    $datos = [Text.Encoding]::UTF8.GetBytes((Get-MensajeFirma $Archivo $Version $Sha256))
    $rsa = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($Cert)
    try { $firma = $rsa.SignData($datos, [Security.Cryptography.HashAlgorithmName]::SHA256, [Security.Cryptography.RSASignaturePadding]::Pkcs1) }
    finally { $rsa.Dispose() }
    return (@("Puente Remoto firma de versi$([char]0x00F3)n 1",
              "archivo: $Archivo",
              "version: $Version",
              ('sha256: ' + $Sha256.ToLowerInvariant()),
              ('clave: ' + (Get-IdClave $p.Modulus)),
              ('firma: ' + [Convert]::ToBase64String($firma))) -join "`n") + "`n"
}

# Comprueba una firma recién hecha con la misma clave (antes de subirla).
function Test-FirmaPropia($Cert, [string]$Archivo, [string]$Version, [string]$Sha256, [string]$Texto) {
    $p = Get-ClavePublicaRsa $Cert
    $linea = ($Texto.Split("`n") | Where-Object { $_ -like 'firma: *' } | Select-Object -First 1)
    if (-not $linea) { return $false }
    $bytes = [Convert]::FromBase64String($linea.Substring(7).Trim())
    $rsa = New-Object Security.Cryptography.RSACryptoServiceProvider
    try {
        $rsa.ImportParameters($p)
        $datos = [Text.Encoding]::UTF8.GetBytes((Get-MensajeFirma $Archivo $Version $Sha256))
        return $rsa.VerifyData($datos, 'SHA256', $bytes)
    } finally { $rsa.Dispose() }
}

# Respaldo .pfx con contraseña (la clave privada; guardalo en un pendrive, aparte).
function Save-RespaldoClave($Cert, [string]$Carpeta) {
    if (-not (Test-Path -LiteralPath $Carpeta -PathType Container)) { New-Item -ItemType Directory -Path $Carpeta -Force | Out-Null }
    $archivo = Join-Path $Carpeta ('PuenteRemoto-clave-de-firma-' + (Get-Date -Format 'yyyyMMdd') + '.pfx')
    $pw = Read-Host 'Contraseña para el respaldo (no se muestra)' -AsSecureString
    $pw2 = Read-Host 'Repetila' -AsSecureString
    $a = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw))
    $b = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw2))
    if ($a -cne $b -or $a.Length -lt 8) { throw 'Las contraseñas no coinciden o tienen menos de 8 caracteres: no se guardó el respaldo (volvé a ejecutar Firmar.cmd -Respaldo <carpeta>).' }
    Export-PfxCertificate -Cert $Cert -FilePath $archivo -Password $pw | Out-Null
    Write-Host "Respaldo guardado: $archivo" -ForegroundColor Green
    Write-Host 'Copialo a un pendrive y borralo de esta PC si querés. Para recuperarlo en otra PC: doble clic en el .pfx (almacén «Usuario actual»).'
}

# Agrega la clave pública al proyecto en GitHub (una confirmación en main, sin versión nueva). Si ya está, no hace nada.
function Publish-ClavePublica([string]$Linea, [string]$Repo) {
    $ruta = $RutaClavesEnProyecto
    $actual = Invoke-Gh @('api', "repos/$Repo/contents/$ruta", '--jq', '.sha + " " + .content')
    if (-not $actual.Ok) { throw "No se pudo leer $ruta en $Repo`n$($actual.Texto)" }
    $partes = $actual.Texto.Trim().Split(' ', 2)
    $texto = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String(($partes[1] -replace '\\n', '' -replace '\s', '')))
    $id = $Linea.Split(' ')[0]
    if ($texto -match ('(?m)^' + $id + '\s')) { Write-Host 'La clave pública ya está en el proyecto.'; return }
    $nuevo = $texto.TrimEnd("`r", "`n") + "`n" + $Linea + "`n"
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($nuevo))
    $r = Invoke-Gh @('api', '-X', 'PUT', "repos/$Repo/contents/$ruta", '-f', "message=Clave pública de firma de versiones ($id)", '-f', "content=$b64", '-f', "sha=$($partes[0])", '-f', 'branch=main')
    if (-not $r.Ok) { throw "GitHub no aceptó la clave pública`n$($r.Texto)" }
    Write-Host "Clave pública $id agregada a $ruta. La próxima versión la trae adentro." -ForegroundColor Green
}

# Contenido de servidores.json en GitHub (bytes exactos), su SHA-256 y su número de versión.
function Get-ListaServidores([string]$Repo) {
    $a = Invoke-Gh @('api', "repos/$Repo/contents/servidores.json", '--jq', '.content')
    if (-not $a.Ok) { throw "No se pudo leer servidores.json en $Repo`n$($a.Texto)" }
    $bytes = [Convert]::FromBase64String(($a.Texto -replace '\\n', '' -replace '\s', ''))
    $h = [Security.Cryptography.SHA256]::Create()
    try { $sha = ([BitConverter]::ToString($h.ComputeHash($bytes)).Replace('-', '')).ToLowerInvariant() } finally { $h.Dispose() }
    $json = [Text.Encoding]::UTF8.GetString($bytes).TrimStart([char]0xFEFF) | ConvertFrom-Json
    $n = 0
    if ($json.PSObject.Properties.Name -contains 'version') { $n = [int]$json.version }
    return @{ Bytes = $bytes; Sha256 = $sha; Version = "lista-$n"; Json = $json }
}

# Firma servidores.json (los equipos con claves de firma sólo aceptan la lista firmada) y sube servidores.json.firma.
function Publish-FirmaLista($Cert, [string]$Repo, [switch]$SinPreguntar) {
    Write-Paso 'Lista de servidores (servidores.json)'
    $l = Get-ListaServidores $Repo
    $anterior = Invoke-Gh @('api', "repos/$Repo/contents/servidores.json.firma", '--jq', '.sha + " " + .content')
    $shaFirma = $null
    if ($anterior.Ok -and $anterior.Texto.Trim()) {
        $partes = $anterior.Texto.Trim().Split(' ', 2)
        $shaFirma = $partes[0]
        $texto = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String(($partes[1] -replace '\\n', '' -replace '\s', '')))
        if (Test-FirmaPropia -Cert $Cert -Archivo 'servidores.json' -Version $l.Version -Sha256 $l.Sha256 -Texto $texto) {
            Write-Host 'La lista de servidores ya está firmada con tu clave.' -ForegroundColor Green
            return
        }
    }
    Write-Host "Servidores de la lista ($($l.Version)):"
    foreach ($s in @($l.Json.servidores)) {
        $donde = if ($s.PSObject.Properties.Name -contains 'url') { $s.url } else { "$($s.host):$($s.puerto)" }
        Write-Host "  - $($s.nombre): $donde"
    }
    Write-Host 'Firmala sólo si estos son TUS servidores (si no los reconocés, no la firmes y avisá).' -ForegroundColor Red
    if (-not $SinPreguntar) {
        $r = Read-Host '¿Firmar la lista de servidores? [s/N]'
        if ($r -notmatch '^(s|si|sí|y|yes)$') { Write-Host 'No se firmó la lista.'; return }
    }
    $texto = New-TextoFirma -Cert $Cert -Archivo 'servidores.json' -Version $l.Version -Sha256 $l.Sha256
    if (-not (Test-FirmaPropia -Cert $Cert -Archivo 'servidores.json' -Version $l.Version -Sha256 $l.Sha256 -Texto $texto)) {
        throw 'La firma recién hecha de la lista no se pudo verificar.'
    }
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($texto))
    $args2 = @('api', '-X', 'PUT', "repos/$Repo/contents/servidores.json.firma", '-f', "message=Firma de la lista de servidores ($($l.Version))",
               '-f', "content=$b64", '-f', 'branch=main')
    if ($shaFirma) { $args2 += @('-f', "sha=$shaFirma") }
    $r = Invoke-Gh $args2
    if (-not $r.Ok) { throw "GitHub no aceptó la firma de la lista`n$($r.Texto)" }
    Write-Host 'Lista de servidores firmada y subida (servidores.json.firma).' -ForegroundColor Green
}

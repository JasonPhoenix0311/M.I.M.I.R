# Instalador de M.I.M.I.R para Windows 10/11.
# Deja un Mimir NUEVO: sin memoria, notas, tokens ni datos de nadie. Cada persona empieza desde cero.
#
# Dos formas de usarlo:
#   1) Sin descargar nada, en PowerShell:
#        irm https://raw.githubusercontent.com/JasonPhoenix0311/M.I.M.I.R/main/instalar.ps1 | iex
#      (descarga Mimir en %USERPROFILE%\Mimir; cambia la carpeta con $env:MIMIR_DESTINO)
#   2) Desde una copia del repositorio (git clone o ZIP): doble clic en instalar.bat
#
# Nunca borra nada: si encuentra datos o configuracion previos, los guarda aparte como respaldo.

$ErrorActionPreference = "Stop"
$Repo = "https://github.com/JasonPhoenix0311/M.I.M.I.R"
$Destino = if ($env:MIMIR_DESTINO) { $env:MIMIR_DESTINO } else { Join-Path $env:USERPROFILE "Mimir" }

function Paso($t)  { Write-Host ""; Write-Host "==> $t" -ForegroundColor Cyan }
function Ok($t)    { Write-Host "    $t" -ForegroundColor Green }
function Aviso($t) { Write-Host "    $t" -ForegroundColor Yellow }
function Preguntar($t, $porDefecto = "s") {
    $op = if ($porDefecto -eq "s") { "S/n" } else { "s/N" }
    $r = Read-Host "    $t [$op]"
    if (-not $r) { $r = $porDefecto }
    return ($r -match '^[sSyY]')
}
function Fallar($t) {
    Write-Host ""
    Write-Host "    ERROR: $t" -ForegroundColor Red
    throw $t
}

Write-Host ""
Write-Host "  M.I.M.I.R - instalador" -ForegroundColor Cyan
Write-Host "  Mentor con IA para tu PC. Esta instalacion empieza desde cero: usuario y memoria nuevos."

# ------------------------------------------------------------------ 1. el codigo
$aqui = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
if ($aqui -and (Test-Path (Join-Path $aqui "mimir\server.py"))) {
    $Root = $aqui
} elseif (Test-Path (Join-Path $Destino "mimir\server.py")) {
    $Root = $Destino
    Paso "Mimir ya esta descargado en $Root"
} else {
    Paso "Descargando Mimir en $Destino"
    if ((Test-Path $Destino) -and (Get-ChildItem $Destino -Force | Select-Object -First 1)) {
        Fallar "La carpeta $Destino ya existe y no esta vacia. Elige otra con `$env:MIMIR_DESTINO = 'C:\otra\carpeta'."
    }
    $zip = Join-Path $env:TEMP "mimir-main.zip"
    $tmp = Join-Path $env:TEMP ("mimir-" + [guid]::NewGuid().ToString("N"))
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest "$Repo/archive/refs/heads/main.zip" -OutFile $zip -UseBasicParsing
    Expand-Archive $zip $tmp
    $interno = Get-ChildItem $tmp -Directory | Select-Object -First 1
    New-Item -ItemType Directory -Force $Destino | Out-Null
    Get-ChildItem $interno.FullName -Force | Move-Item -Destination $Destino
    Remove-Item $tmp -Recurse -Force
    Remove-Item $zip -Force
    $Root = $Destino
    Ok "Descargado."
}
Set-Location $Root

# ------------------------------------------------------------------ 2. Python
Paso "Buscando Python 3.12 o superior"
function Buscar-Python {
    foreach ($cand in @(@("py", "-3"), @("python"))) {
        $exe = $cand[0]
        $extra = @($cand | Select-Object -Skip 1)
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        try {
            $v = & $exe @extra -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $v -and ([version]$v -ge [version]"3.12")) {
                return ,(@($exe) + $extra)
            }
        } catch {}
    }
    return $null
}
$py = Buscar-Python
if (-not $py) {
    Aviso "No encontre Python 3.12+."
    if ((Get-Command winget -ErrorAction SilentlyContinue) -and (Preguntar "Instalo Python 3.13 con winget (solo para tu usuario)?")) {
        winget install -e --id Python.Python.3.13 --scope user --accept-package-agreements --accept-source-agreements
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
        $py = Buscar-Python
    }
    if (-not $py) { Fallar "Instala Python 3.12 o superior desde https://www.python.org/downloads/ (marca 'Add python.exe to PATH') y vuelve a ejecutar el instalador." }
}
$pyExe = $py[0]
$pyArgs = @($py | Select-Object -Skip 1)
Ok ("Python " + (& $pyExe @pyArgs -c "import platform; print(platform.python_version())"))

# ------------------------------------------------------------------ 3. dependencias
Paso "Instalando dependencias (la primera vez tarda varios minutos)"
$venvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    & $pyExe @pyArgs -m venv .venv
    if ($LASTEXITCODE -ne 0) { Fallar "No se pudo crear el entorno virtual (.venv)." }
}
& $venvPy -m pip install --upgrade pip --disable-pip-version-check -q --retries 5 --timeout 60
# PyPI a veces falla un momento ("from versions: none"): reintentamos antes de rendirnos.
for ($intento = 1; $intento -le 3; $intento++) {
    & $venvPy -m pip install -r requirements.txt --disable-pip-version-check --retries 5 --timeout 60
    if ($LASTEXITCODE -eq 0) { break }
    if ($intento -lt 3) { Aviso "Fallo la descarga (intento $intento de 3). Reintentando en 10 s..."; Start-Sleep -Seconds 10 }
}
if ($LASTEXITCODE -ne 0) { Fallar "Fallo la instalacion de dependencias. Revisa tu conexion y vuelve a ejecutar el instalador (retoma donde se quedo)." }
Ok "Dependencias listas."

# ------------------------------------------------------------------ 4. memoria nueva
Paso "Preparando un Mimir nuevo (memoria vacia)"
$sello = Get-Date -Format "yyyyMMdd_HHmmss"
if ((Test-Path "data") -and (Get-ChildItem "data" -Force | Select-Object -First 1)) {
    Aviso "Esta carpeta ya tiene datos de Mimir (memoria, notas, tareas, tokens)."
    if (Preguntar "Los guardo aparte como respaldo y empiezo desde cero?") {
        try {
            Rename-Item "data" "data_respaldo_$sello"
            Ok "Datos anteriores guardados en data_respaldo_$sello"
        } catch {
            Fallar "No pude mover la carpeta data (Mimir esta abierto?). Cierralo desde el icono de la bandeja y vuelve a intentarlo."
        }
    } else {
        Aviso "Se conservan los datos existentes: Mimir NO empezara desde cero."
    }
}
New-Item -ItemType Directory -Force "data" | Out-Null
Ok "Memoria vacia lista."

# ------------------------------------------------------------------ 5. configuracion (.env)
Paso "Configuracion"
$crearEnv = $true
if (Test-Path ".env") {
    Aviso "Ya existe un archivo .env (puede tener claves de otra persona)."
    if (Preguntar "Creo una configuracion nueva? (la actual se guarda como .env.respaldo_$sello)") {
        Rename-Item ".env" ".env.respaldo_$sello"
    } else {
        $crearEnv = $false
        Aviso "Se conserva el .env actual."
    }
}
if ($crearEnv) {
    $nombre = (Read-Host "    Como quieres que Mimir te llame?").Trim()
    if (-not $nombre) { $nombre = "TuNombre" }
    Write-Host ""
    Write-Host "    Mimir usa Gemini de Google. La clave es gratuita: https://aistudio.google.com/apikey"
    if (Preguntar "Abro esa pagina en el navegador para que copies tu clave?") {
        Start-Process "https://aistudio.google.com/apikey"
    }
    $seguro = Read-Host "    Pega tu clave de Gemini (no se mostrara; Enter para ponerla despues)" -AsSecureString
    $clave = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($seguro)).Trim()

    $lineas = Get-Content ".env.example" -Encoding UTF8
    $lineas = $lineas | ForEach-Object {
        if ($_ -match '^MIMIR_USER_NAME=') { "MIMIR_USER_NAME=$nombre" }
        elseif ($_ -match '^GEMINI_API_KEY=' -and $clave) { "GEMINI_API_KEY=$clave" }
        else { $_ }
    }
    [IO.File]::WriteAllLines((Join-Path $Root ".env"), [string[]]$lineas, (New-Object Text.UTF8Encoding $false))
    $clave = $null
    Ok "Configuracion creada para $nombre."
    if (-not $seguro.Length) { Aviso "Falta la clave de Gemini: abre $Root\.env y pegala en GEMINI_API_KEY." }
}

# ------------------------------------------------------------------ 6. accesos directos
Paso "Accesos directos"
$pyw = Join-Path $Root ".venv\Scripts\pythonw.exe"
$icono = Join-Path $Root "web\mimir.ico"
function Crear-Acceso($ruta) {
    New-Item -ItemType Directory -Force (Split-Path $ruta) | Out-Null
    $sh = New-Object -ComObject WScript.Shell
    $lnk = $sh.CreateShortcut($ruta)
    $lnk.TargetPath = $pyw
    $lnk.Arguments = '"' + (Join-Path $Root "desktop.py") + '"'
    $lnk.WorkingDirectory = $Root
    if (Test-Path $icono) { $lnk.IconLocation = $icono }
    $lnk.Description = "M.I.M.I.R"
    $lnk.Save()
}
$menu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Mimir.lnk"
Crear-Acceso $menu
Ok "Mimir aparece en el menu Inicio."
if (Preguntar "Creo tambien un acceso directo en el escritorio?") {
    Crear-Acceso (Join-Path ([Environment]::GetFolderPath("Desktop")) "Mimir.lnk")
    Ok "Acceso directo en el escritorio."
}

# ------------------------------------------------------------------ listo
Paso "Listo"
Write-Host "    Mimir quedo instalado en $Root, con memoria nueva."
Write-Host "    - La primera vez que uses la voz descargara el modelo de reconocimiento (~150 MB)."
Write-Host "    - Gmail, Google Calendar, Spotify y el acceso desde el celular se configuran despues en .env"
Write-Host "      (ver README). Para que arranque con Windows: clic derecho en su icono de la bandeja."
if (Preguntar "Abro Mimir ahora?") {
    Start-Process -FilePath $pyw -ArgumentList ('"' + (Join-Path $Root "desktop.py") + '"') -WorkingDirectory $Root
    Ok "Mimir se esta abriendo (icono en la bandeja, junto al reloj)."
}

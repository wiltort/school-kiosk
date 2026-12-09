<#
    install-cert.ps1 — генерация и установка самоподписанного HTTPS-сертификата
    киоска School Kiosk.

    Запускается из NSIS-хука POSTINSTALL (см. windows/hooks.nsh) — то есть и
    при обычной установке, и при автообновлении. Идемпотентен: если сертификат
    уже есть, он не перегенерируется, поэтому обновления не «сбрасывают»
    доверие к нему.

    Шаги:
      1. Каталог данных: %APPDATA%\com.schoolkiosk.app\https.
      2. Если cert.pem/key.pem нет — генерируем через bundled python-backend.exe
         (--generate-cert); SAN (localhost, имя ПК, <имя>.local, LAN IPv4) модуль
         certgen собирает автоматически на этой машине.
      3. Добавляем сертификат в доверенные текущего пользователя
         (certutil -user -addstore Root) — без прав администратора.

    Параметр -InstallDir — каталог, куда установлен kiosk.exe и
    python-backend.exe (передаётся из NSIS как $INSTDIR).
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = 'Stop'

function Write-Info([string]$Message) { Write-Host "[install-cert] $Message" }

$dataDir  = Join-Path $env:APPDATA 'com.schoolkiosk.app'
$httpsDir = Join-Path $dataDir 'https'
$certPath = Join-Path $httpsDir 'cert.pem'
$keyPath  = Join-Path $httpsDir 'key.pem'

New-Item -ItemType Directory -Force -Path $httpsDir | Out-Null

if ((Test-Path $certPath) -and (Test-Path $keyPath)) {
    Write-Info "сертификат уже существует: $certPath"
} else {
    $backend = Join-Path $InstallDir 'python-backend.exe'
    if (-not (Test-Path $backend)) {
        throw "не найден $backend — нечем сгенерировать сертификат"
    }
    Write-Info "генерация сертификата через $backend"
    & $backend --generate-cert $httpsDir
    if ($LASTEXITCODE -ne 0) {
        throw "python-backend.exe --generate-cert завершился с кодом $LASTEXITCODE"
    }
}

if (-not (Test-Path $certPath)) {
    throw "сертификат не создан: $certPath"
}

Write-Info "добавление сертификата в доверенные (CurrentUser\Root)"
& certutil.exe -user -f -addstore Root $certPath | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "certutil завершился с кодом $LASTEXITCODE"
}

Write-Info "готово: $certPath"

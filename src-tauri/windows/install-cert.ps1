<#
    install-cert.ps1 — генерация, проверка и установка самоподписанного
    HTTPS-сертификата киоска School Kiosk.

    Запускается из NSIS-хука POSTINSTALL (см. windows/hooks.nsh) — то есть и
    при обычной установке, и при автообновлении. Идемпотентен: если сертификат
    уже есть И проходит проверку, он не перегенерируется, поэтому обновления
    не «сбрасывают» доверие к нему.

    Шаги:
      1. Каталог данных: %APPDATA%\com.schoolkiosk.app\https.
      2. Проверяем существующую пару cert.pem/key.pem:
           - сертификат разбирается, самоподписан, CN=School Kiosk и срок
             действия ещё не истёк;
           - приватный ключ согласован с сертификатом (совпадает RSA-модуль).
      3. Если проверка не пройдена (файлы отсутствуют/повреждены/несовместимы) —
         перегенерируем пару через bundled python-backend.exe (--generate-cert
         --force; SAN модуль certgen собирает автоматически на этой машине).
         Если и после этого пара невалидна — прерываем установку с ошибкой.
      4. Только после успешной проверки добавляем сертификат в доверенные
         текущего пользователя (certutil -user -addstore Root) — без прав
         администратора. Непроверенный сертификат в доверенные не попадает.

    Параметр -InstallDir — каталог, куда установлен kiosk.exe и
    python-backend.exe (передаётся из NSIS как $INSTDIR).
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = 'Stop'

function Write-Info([string]$Message) { Write-Host "[install-cert] $Message" }

# --- Разбор PEM/DER ---------------------------------------------------------

function Read-DerLength {
    # Читает ASN.1 DER length по смещению: возвращает длину и сдвигает смещение.
    param([byte[]]$Data, [ref]$Offset)
    $len = [int]$Data[$Offset.Value]
    $Offset.Value = $Offset.Value + 1
    if (($len -band 0x80) -ne 0) {
        $numBytes = $len -band 0x7F
        $len = 0
        for ($i = 0; $i -lt $numBytes; $i++) {
            $len = ($len -shl 8) -bor [int]$Data[$Offset.Value]
            $Offset.Value = $Offset.Value + 1
        }
    }
    return $len
}

function ConvertFrom-PemBody {
    # Возвращает DER-байты из PEM-файла (заголовки/футер отбрасываются).
    param([string]$Path)
    $pem = Get-Content -LiteralPath $Path -Raw
    $b64 = ($pem -split "`r?`n" |
        Where-Object { $_ -notmatch '-----' -and $_.Trim() -ne '' }) -join ''
    if (-not $b64) { throw "пустой или не-PEM файл: $Path" }
    # Унарная запятая не даёт PowerShell «развернуть» byte[] в Object[] при
    # возврате из функции. Иначе New-Object X509Certificate2 получит Object[]
    # и выберет конструктор от строки (PathTooLongException) — валидация всегда
    # падала бы, а установщик выдавал ложное «не удалось установить сертификат».
    return , [Convert]::FromBase64String($b64)
}

function Get-CertFromPem {
    # Загружает X509-сертификат из PEM-файла. В Windows PowerShell 5.1 нет
    # X509Certificate2.CreateFromPemFile, поэтому декодируем PEM -> DER вручную.
    param([string]$Path)
    $der = ConvertFrom-PemBody -Path $Path
    return New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (, $der)
}

function Get-RsaPrivateKeyModulus {
    # Извлекает RSA-модуль из приватного ключа PKCS#1 (PEM "RSA PRIVATE KEY"),
    # как его пишет certgen (TraditionalOpenSSL). Возвращает big-endian байты.
    param([string]$Path)
    $der = ConvertFrom-PemBody -Path $Path
    if ($der[0] -ne 0x30) { throw "ключ не является DER SEQUENCE: $Path" }
    $offset = 1
    [void](Read-DerLength -Data $der -Offset ([ref]$offset))
    # RSAPrivateKey ::= SEQUENCE { version INTEGER, modulus INTEGER, ... }
    if ($der[$offset] -ne 0x02) { throw "ожидался INTEGER version в ключе: $Path" }
    $offset++
    # Read-DerLength двигает $offset по ref. Нельзя писать
    # `$offset += (Read-DerLength ... ([ref]$offset))`: в составном присваивании
    # PowerShell читает старое значение $offset и теряет сдвиг на длину поля,
    # из-за чего следующий тег читается со смещением. Читаем длину отдельно.
    $versionLen = Read-DerLength -Data $der -Offset ([ref]$offset)
    $offset += $versionLen
    if ($der[$offset] -ne 0x02) { throw "ожидался INTEGER modulus в ключе: $Path" }
    $offset++
    $modLen = Read-DerLength -Data $der -Offset ([ref]$offset)
    $modulus = New-Object byte[] $modLen
    [Array]::Copy($der, $offset, $modulus, 0, $modLen)
    while ($modulus.Length -gt 0 -and $modulus[0] -eq 0) {
        $modulus = $modulus[1..($modulus.Length - 1)]
    }
    return , $modulus
}

# --- Проверки ---------------------------------------------------------------

function Test-KioskCertificate {
    # True, если это наш самоподписанный сертификат и срок действия актуален.
    param([System.Security.Cryptography.X509Certificates.X509Certificate2]$Cert)
    if ($Cert.Subject -notmatch 'CN=School Kiosk') {
        Write-Info "сертификат не наш: subject=$($Cert.Subject)"
        return $false
    }
    if ($Cert.Subject -ne $Cert.Issuer) {
        Write-Info "сертификат не самоподписанный: issuer=$($Cert.Issuer)"
        return $false
    }
    $now = Get-Date
    if ($now -lt $Cert.NotBefore -or $now -gt $Cert.NotAfter) {
        Write-Info "сертификат вне срока действия: $($Cert.NotBefore) .. $($Cert.NotAfter)"
        return $false
    }
    return $true
}

function Test-CertKeyPair {
    # True, если cert.pem/key.pem существуют, сертификат наш и ключ ему
    # соответствует. Любая ошибка разбора -> $false (пару перегенерируем).
    param([string]$CertPath, [string]$KeyPath)
    if (-not (Test-Path -LiteralPath $CertPath) -or -not (Test-Path -LiteralPath $KeyPath)) {
        Write-Info "один из файлов отсутствует — нужна генерация"
        return $false
    }
    try {
        $cert = Get-CertFromPem -Path $CertPath
        if (-not (Test-KioskCertificate -Cert $cert)) { return $false }

        $rsa = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPublicKey($cert)
        if ($null -eq $rsa) {
            Write-Info "не удалось получить публичный ключ из сертификата"
            return $false
        }
        $certMod = [Convert]::ToBase64String($rsa.ExportParameters($false).Modulus)
        $keyMod = [Convert]::ToBase64String((Get-RsaPrivateKeyModulus -Path $KeyPath))
        if ($certMod -ne $keyMod) {
            Write-Info "приватный ключ не соответствует сертификату"
            return $false
        }
        return $true
    } catch {
        Write-Info "пара cert/key невалидна: $($_.Exception.Message)"
        return $false
    }
}

function Invoke-CertGeneration {
    # Перегенерирует пару через bundled python-backend.exe.
    param([string]$BackendExe, [string]$HttpsDir)
    if (-not (Test-Path -LiteralPath $BackendExe)) {
        throw "не найден $BackendExe — нечем сгенерировать сертификат"
    }
    Write-Info "генерация сертификата через $BackendExe"
    # --generate-cert обязан идти ПЕРВЫМ аргументом: run_backend.py маршрутизирует
    # в certgen только по argv[0]. --force обязателен, иначе существующая
    # невалидная пара не перезапишется (ensure_cert пропускает генерацию).
    & $BackendExe --generate-cert $HttpsDir --force
    if ($LASTEXITCODE -ne 0) {
        throw "python-backend.exe --generate-cert завершился с кодом $LASTEXITCODE"
    }
}

# --- Основной поток ---------------------------------------------------------

$dataDir  = Join-Path $env:APPDATA 'com.schoolkiosk.app'
$httpsDir = Join-Path $dataDir 'https'
$certPath = Join-Path $httpsDir 'cert.pem'
$keyPath  = Join-Path $httpsDir 'key.pem'

New-Item -ItemType Directory -Force -Path $httpsDir | Out-Null

if (Test-CertKeyPair -CertPath $certPath -KeyPath $keyPath) {
    Write-Info "сертификат существует и валиден: $certPath"
} else {
    $backend = Join-Path $InstallDir 'python-backend.exe'
    Invoke-CertGeneration -BackendExe $backend -HttpsDir $httpsDir

    if (-not (Test-CertKeyPair -CertPath $certPath -KeyPath $keyPath)) {
        throw "сгенерированная пара cert.pem/key.pem не прошла проверку — в доверенные не добавляю"
    }
    Write-Info "сертификат сгенерирован и проверен: $certPath"
}

Write-Info "добавление сертификата в доверенные (CurrentUser\Root)"
& certutil.exe -user -f -addstore Root $certPath | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "certutil завершился с кодом $LASTEXITCODE"
}

Write-Info "готово: $certPath"

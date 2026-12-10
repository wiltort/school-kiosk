# Временный harness для проверки логики валидации сертификата (не для коммита).
param(
    [Parameter(Mandatory = $true)][string]$CertPath,
    [Parameter(Mandatory = $true)][string]$KeyPath
)

$ErrorActionPreference = 'Stop'

function Read-DerLength {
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

function Get-CertFromPem {
    param([string]$Path)
    $pem = Get-Content -LiteralPath $Path -Raw
    $b64 = ($pem -split "`r?`n" | Where-Object { $_ -notmatch '-----' -and $_.Trim() -ne '' }) -join ''
    $der = [Convert]::FromBase64String($b64)
    return New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (, $der)
}

function Get-RsaPrivateKeyModulus {
    param([string]$Path)
    $pem = Get-Content -LiteralPath $Path -Raw
    $b64 = ($pem -split "`r?`n" | Where-Object { $_ -notmatch '-----' -and $_.Trim() -ne '' }) -join ''
    $der = [Convert]::FromBase64String($b64)
    $offset = 0
    if ($der[0] -ne 0x30) { throw 'not a DER SEQUENCE' }
    $offset = 1
    [void](Read-DerLength -Data $der -Offset ([ref]$offset))
    if ($der[$offset] -ne 0x02) { throw 'expected INTEGER (version)' }
    $offset++
    $vLen = Read-DerLength -Data $der -Offset ([ref]$offset)
    $offset += $vLen
    if ($der[$offset] -ne 0x02) { throw 'expected INTEGER (modulus)' }
    $offset++
    $mLen = Read-DerLength -Data $der -Offset ([ref]$offset)
    $modulus = New-Object byte[] $mLen
    [Array]::Copy($der, $offset, $modulus, 0, $mLen)
    while ($modulus.Length -gt 0 -and $modulus[0] -eq 0) {
        $modulus = $modulus[1..($modulus.Length - 1)]
    }
    return , $modulus
}

$cert = Get-CertFromPem $CertPath
Write-Host "Subject : $($cert.Subject)"
Write-Host "Issuer  : $($cert.Issuer)"
Write-Host "NotBefore: $($cert.NotBefore.ToString('o'))"
Write-Host "NotAfter : $($cert.NotAfter.ToString('o'))"
Write-Host "SelfSigned: $($cert.Subject -eq $cert.Issuer)"
Write-Host "SubjectCN-Match: $($cert.Subject -match 'CN=School Kiosk')"

$rsa = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPublicKey($cert)
$certMod = [Convert]::ToBase64String($rsa.ExportParameters($false).Modulus)
$keyMod = [Convert]::ToBase64String((Get-RsaPrivateKeyModulus $KeyPath))
Write-Host "ModulusMatch: $($certMod -eq $keyMod)"

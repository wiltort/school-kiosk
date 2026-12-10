# Временный harness: функциональная проверка install-cert.ps1 (не для коммита).
# certutil заменяется заглушкой, чтобы НЕ менять хранилище сертификатов.
$ErrorActionPreference = 'Continue'

$root = Join-Path $env:TEMP 'installcert-flow'
Remove-Item -Recurse -Force $root -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $root | Out-Null

# Копия реального скрипта с заглушкой вместо вызова certutil.
$src = 'src-tauri/windows/install-cert.ps1'
$dst = Join-Path $root 'install-cert.stub.ps1'
$text = Get-Content -LiteralPath $src -Raw
$text = $text -replace '& certutil\.exe -user -f -addstore Root \$certPath \| Out-Null', 'Write-Host "[install-cert] certutil (stub) OK"'
Set-Content -LiteralPath $dst -Value $text -Encoding UTF8

$appdata = Join-Path $root 'appdata'
$installDir = Join-Path $root 'appdir'
New-Item -ItemType Directory -Force -Path $installDir | Out-Null
$https = Join-Path $appdata 'com.schoolkiosk.app\https'
New-Item -ItemType Directory -Force -Path $https | Out-Null
$env:APPDATA = $appdata

$valid = Join-Path $env:TEMP 'https-test'
$other = Join-Path $env:TEMP 'https-test-other'

# Case A: валидная существующая пара -> НЕ перегенерируем, добавляем в доверенные.
Copy-Item (Join-Path $valid 'cert.pem') (Join-Path $https 'cert.pem') -Force
Copy-Item (Join-Path $valid 'key.pem') (Join-Path $https 'key.pem') -Force
Write-Host '===== Case A: valid pair ====='
& powershell -NoProfile -ExecutionPolicy Bypass -File $dst -InstallDir $installDir
Write-Host "Case A exit code: $LASTEXITCODE"

# Case B: ключ не соответствует сертификату -> генерация (нет python-backend.exe) -> ошибка.
Copy-Item (Join-Path $other 'key.pem') (Join-Path $https 'key.pem') -Force
Write-Host '===== Case B: mismatched pair ====='
& powershell -NoProfile -ExecutionPolicy Bypass -File $dst -InstallDir $installDir
Write-Host "Case B exit code: $LASTEXITCODE"

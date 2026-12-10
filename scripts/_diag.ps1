$cp = Join-Path $env:TEMP 'installcert-flow/appdata/com.schoolkiosk.app/https/cert.pem'
"exists: $(Test-Path $cp)"
$pem = Get-Content -LiteralPath $cp -Raw
$b64 = (($pem -split "`r?`n") | Where-Object { $_ -notmatch '-----' -and $_.Trim() -ne '' }) -join ''
"b64 len: $($b64.Length)"
$der = [Convert]::FromBase64String($b64)
"der type: $($der.GetType().FullName) len: $($der.Length)"
$c = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (, $der)
"subject: $($c.Subject)"

param([string]$InPath)
$pem = Get-Content -LiteralPath $InPath -Raw
Write-Host "len=$($pem.Length)"

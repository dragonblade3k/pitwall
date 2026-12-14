# Stores one secret in Google Secret Manager from a hidden prompt. Nothing is echoed or written to disk.
param([Parameter(Mandatory=$true)][string]$Name, [string]$Prompt = "Paste the value (hidden)")
$ErrorActionPreference = "Continue"
Write-Host $Prompt -ForegroundColor Cyan
$sec = Read-Host -AsSecureString
$val = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
if (-not $val) { Write-Host "Nothing entered. Nothing stored." -ForegroundColor Red; Read-Host "Enter to close"; exit 1 }
$tmp = [IO.Path]::GetTempFileName()
[IO.File]::WriteAllText($tmp, $val.Trim())
gcloud secrets describe $Name 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { gcloud secrets create $Name --replication-policy=automatic --data-file=$tmp 2>&1 | Out-Null }
else { gcloud secrets versions add $Name --data-file=$tmp 2>&1 | Out-Null }
$ok = $LASTEXITCODE -eq 0
Remove-Item $tmp -Force; $val = $null
if ($ok) { Write-Host "Saved to Secret Manager as $Name." -ForegroundColor Green } else { Write-Host "Saving failed." -ForegroundColor Red }
Read-Host "Enter to close"

# Creates a random secret value if the secret does not exist yet. The value is never printed.
param([Parameter(Mandatory=$true)][string]$Name)
. "$PSScriptRoot\config.ps1"
gcloud secrets describe $Name 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { "exists: $Name"; exit 0 }
$tmp = [IO.Path]::GetTempFileName()
$bytes = New-Object byte[] 18; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
[IO.File]::WriteAllText($tmp, [Convert]::ToBase64String($bytes).Replace('+','A').Replace('/','B'))
G secrets create $Name --replication-policy=automatic --data-file=$tmp
Remove-Item $tmp -Force
G secrets add-iam-policy-binding $Name --member "serviceAccount:$SA" --role roles/secretmanager.secretAccessor --quiet | Out-Null
"created: $Name"

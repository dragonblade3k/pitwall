param([Parameter(Mandatory=$true)][string]$Tag)
. "$PSScriptRoot\config.ps1"
Set-Location (Split-Path -Parent $PSScriptRoot)
G builds submit --tag "${IMAGE_BASE}:$Tag" --region $REGION .

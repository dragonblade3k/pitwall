# Local development: all three agents on this PC, local JSON store, real NIM and OpenF1.
# The NVIDIA key is read from Secret Manager into this process only; it is never printed.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
if (-not (Test-Path .venv)) { python -m venv .venv; .\.venv\Scripts\python -m pip install -q -r requirements.txt }
$env:NVIDIA_API_KEY = (gcloud secrets versions access latest --secret a3-nvidia-api-key 2>$null)
$env:A2A_TOKEN = "local-dev-a2a-token"
$env:APPROVAL_SECRET = "local-dev-approval-secret"
$env:PITWALL_ROLE = "all"
$env:STORE_BACKEND = "local"
$env:TELEMETRY_URL = "http://127.0.0.1:8101"
$env:RULES_URL = "http://127.0.0.1:8102"
$env:PORT = "8100"
$env:PYTHONUNBUFFERED = "1"
.\.venv\Scripts\python -m pitwall.main *> "$root\data\local_server.log"

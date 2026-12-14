# Exercise the spend cut off end to end, then put everything back.
#   .\cutoff-test.ps1 -Step dry      fake 240% budget message with dryRun: only logs
#   .\cutoff-test.ps1 -Step show     fake 100% message: site switches to the showcase
#   .\cutoff-test.ps1 -Step offline  fake 200% message: site goes offline (internal ingress)
#   .\cutoff-test.ps1 -Step restore  clear the showcase flag and reopen ingress
param([ValidateSet("dry", "show", "offline", "restore")][string]$Step = "dry")
. "$PSScriptRoot\config.ps1"
function Msg($o) { G pubsub topics publish pitwall-budget --project $PROJECT_ID --message (($o | ConvertTo-Json -Compress) -replace '"', '\"') }  # native args need escaped quotes in Windows PowerShell
switch ($Step) {
  "dry" { Msg @{ costAmount = 12; budgetAmount = 5; dryRun = $true } }
  "show" { Msg @{ costAmount = 5; budgetAmount = 5 } }
  "offline" { Msg @{ costAmount = 10; budgetAmount = 5 } }
  "restore" {
    $tok = gcloud auth print-access-token
    $url = "https://firestore.googleapis.com/v1/projects/$PROJECT_ID/databases/(default)/documents/ops/status?updateMask.fieldPaths=showcase"
    Invoke-RestMethod -Method Patch -Uri $url -Headers @{ Authorization = "Bearer $tok" } -ContentType "application/json" `
      -Body '{"fields":{"showcase":{"booleanValue":false}}}' | Out-Null
    G run services update pitwall-strategist --ingress all --region $REGION --project $PROJECT_ID --quiet
    Write-Host "Restored: flag cleared, ingress all (the app re-reads the flag within a minute)"
  }
}

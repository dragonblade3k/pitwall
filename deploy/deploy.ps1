# Deploys the three agents as separate Cloud Run services from one image.
param([Parameter(Mandatory=$true)][string]$Tag)
. "$PSScriptRoot\config.ps1"
$img = "${IMAGE_BASE}:$Tag"
$common = @("--region",$REGION,"--image",$img,"--service-account",$SA,"--allow-unauthenticated",
            "--max-instances","2","--memory","1Gi","--cpu","1","--timeout","300")
$llm = "NVIDIA_API_KEY=pitwall-nvidia-api-key:latest"
$a2a = "A2A_TOKEN=pitwall-a2a-token:latest"
$env1 = "STORE_BACKEND=firestore,GOOGLE_CLOUD_PROJECT=$PROJECT_ID"
function Url($svc) { (gcloud run services describe $svc --region $REGION --format "value(status.url)" 2>$null) }

G run deploy pitwall-telemetry @common --set-env-vars "PITWALL_ROLE=telemetry,$env1" --set-secrets $a2a
$tel = Url pitwall-telemetry
G run services update pitwall-telemetry --region $REGION --update-env-vars "PUBLIC_URL=$tel"

G run deploy pitwall-rules @common --set-env-vars "PITWALL_ROLE=rules,$env1" --set-secrets "$a2a,$llm"
$rul = Url pitwall-rules
G run services update pitwall-rules --region $REGION --update-env-vars "PUBLIC_URL=$rul"

$sec = "$a2a,$llm,APPROVAL_SECRET=pitwall-approval-secret:latest,UI_PASSWORD=pitwall-ui-password:latest"
gcloud secrets describe pitwall-telegram-bot-token 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { $sec += ",TELEGRAM_BOT_TOKEN=pitwall-telegram-bot-token:latest" }
gcloud secrets describe pitwall-team-password-suffix 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { $sec += ",TEAM_PASSWORD_SUFFIX=pitwall-team-password-suffix:latest" }   # team logins
# CPU stays allocated after the response because each strategy run continues as a background task.
G run deploy pitwall-strategist @common --no-cpu-throttling `
  --set-env-vars "PITWALL_ROLE=strategist,$env1,TELEMETRY_URL=$tel,RULES_URL=$rul,TELEGRAM_CHAT_ALLOWLIST=$TELEGRAM_CHAT_ALLOWLIST,TELEGRAM_ENGINEER_CHATS=$TELEGRAM_ENGINEER_CHATS" `
  --set-secrets $sec
"telemetry  $tel"; "rules      $rul"; "strategist $(Url pitwall-strategist)"

# Shared settings for the deploy scripts. No secrets here.
$PROJECT_ID = "csci599-a1-shantanu"
$REGION = "us-west1"
$REPO = "pitwall"
$IMAGE_BASE = "$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/pitwall"
$SA_NAME = "pitwall-agent"
$SA = "$SA_NAME@$PROJECT_ID.iam.gserviceaccount.com"
$SECRETS = @("pitwall-nvidia-api-key","pitwall-a2a-token","pitwall-approval-secret","pitwall-ui-password","pitwall-telegram-bot-token")
$TELEGRAM_CHAT_ALLOWLIST = "<owner-chat-id>;<car1-group-id>;<car2-group-id>"   # owner chat; car 1 and car 2 race engineer groups
$TELEGRAM_ENGINEER_CHATS = "<car1-group-id>;<car2-group-id>"
function G { param([Parameter(ValueFromRemainingArguments=$true)]$a) & gcloud @a; if ($LASTEXITCODE -ne 0) { throw "gcloud $($a -join ' ') failed ($LASTEXITCODE)" } }
$ErrorActionPreference = "Continue"

# Spend cut off for the public demo (run once, after deploy.ps1).
# Budget alert ($5/month, email at 50/90/100%) -> Pub/Sub -> pitwall-cutoff service (private) ->
#   at 100%: Firestore ops/status.showcase = true, the site redirects to the static showcase and runs nothing
#   at 200%: pitwall-strategist ingress set to internal only (site offline)
# Also: Firestore TTL on expires_at so guest data deletes itself.
param([string]$Tag = "v35", [string]$BillingAccount = "", [int]$BudgetUsd = 5)
. "$PSScriptRoot\config.ps1"
$CUT_SA = "pitwall-cutoff@$PROJECT_ID.iam.gserviceaccount.com"
$PNUM = (gcloud projects describe $PROJECT_ID --format="value(projectNumber)")
if (-not $BillingAccount) { $BillingAccount = (gcloud billing projects describe $PROJECT_ID --format="value(billingAccountName)") -replace "billingAccounts/", "" }

G services enable billingbudgets.googleapis.com pubsub.googleapis.com --project $PROJECT_ID

# Guest data expiry
foreach ($c in "runs", "notes", "profiles") {
  G firestore fields ttls update expires_at --collection-group=$c --enable-ttl --async --project $PROJECT_ID --quiet
}

# Identity for the listener: write the Firestore flag, update the web service's ingress, nothing else
gcloud iam service-accounts describe $CUT_SA --project $PROJECT_ID 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { G iam service-accounts create pitwall-cutoff --display-name "Pit Wall spend cut off" --project $PROJECT_ID; Start-Sleep 30 }  # new accounts take a moment to propagate
G projects add-iam-policy-binding $PROJECT_ID --member "serviceAccount:$CUT_SA" --role roles/datastore.user --condition=None --quiet
G run services add-iam-policy-binding pitwall-strategist --region $REGION --project $PROJECT_ID --member "serviceAccount:$CUT_SA" --role roles/run.developer --quiet
G iam service-accounts add-iam-policy-binding $SA --member "serviceAccount:$CUT_SA" --role roles/iam.serviceAccountUser --project $PROJECT_ID --quiet

G run deploy pitwall-cutoff --image "$IMAGE_BASE`:$Tag" --region $REGION --project $PROJECT_ID --service-account $CUT_SA `
  --no-allow-unauthenticated --max-instances 1 --memory 512Mi `
  --set-env-vars "PITWALL_ROLE=cutoff,STORE_BACKEND=firestore,GOOGLE_CLOUD_PROJECT=$PROJECT_ID,GCP_PROJECT=$PROJECT_ID,GCP_REGION=$REGION,CUTOFF_SERVICES=pitwall-strategist" --quiet
$CUT_URL = (gcloud run services describe pitwall-cutoff --region $REGION --project $PROJECT_ID --format="value(status.url)")
G run services add-iam-policy-binding pitwall-cutoff --region $REGION --project $PROJECT_ID --member "serviceAccount:$CUT_SA" --role roles/run.invoker --quiet
G iam service-accounts add-iam-policy-binding $CUT_SA --member "serviceAccount:service-$PNUM@gcp-sa-pubsub.iam.gserviceaccount.com" --role roles/iam.serviceAccountTokenCreator --project $PROJECT_ID --quiet

gcloud pubsub topics describe pitwall-budget --project $PROJECT_ID 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { G pubsub topics create pitwall-budget --project $PROJECT_ID }
gcloud pubsub subscriptions describe pitwall-budget-push --project $PROJECT_ID 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
  G pubsub subscriptions create pitwall-budget-push --topic pitwall-budget --project $PROJECT_ID `
    --push-endpoint "$CUT_URL/" --push-auth-service-account $CUT_SA --ack-deadline 60
}

$existing = gcloud billing budgets list --billing-account $BillingAccount --format="value(displayName)" 2>$null
if ($existing -notcontains "Pit Wall demo") {
  G billing budgets create --billing-account $BillingAccount --display-name "Pit Wall demo" --budget-amount "${BudgetUsd}USD" `
    --filter-projects "projects/$PROJECT_ID" --threshold-rule percent=0.5 --threshold-rule percent=0.9 --threshold-rule percent=1.0 `
    --notifications-rule-pubsub-topic "projects/$PROJECT_ID/topics/pitwall-budget"
}
Write-Host "Cut off ready: $CUT_URL"

# One-time Google Cloud setup: APIs, Firestore, Artifact Registry, service account, generated secrets.
. "$PSScriptRoot\config.ps1"
G config set project $PROJECT_ID
G services enable run.googleapis.com firestore.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com
gcloud firestore databases describe --database="(default)" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { G firestore databases create --location=$REGION --type=firestore-native }
gcloud artifacts repositories describe $REPO --location $REGION 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { G artifacts repositories create $REPO --repository-format=docker --location=$REGION }
gcloud iam service-accounts describe $SA 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { G iam service-accounts create $SA_NAME --display-name "Pit Wall agents" }
G projects add-iam-policy-binding $PROJECT_ID --member "serviceAccount:$SA" --role roles/datastore.user --condition=None --quiet
# Machine-generated secrets (nobody needs to know them). Values never touch the console.
foreach ($name in "pitwall-a2a-token","pitwall-approval-secret") {
  gcloud secrets describe $name 2>$null | Out-Null
  if ($LASTEXITCODE -ne 0) {
    $tmp = [IO.Path]::GetTempFileName()
    $bytes = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    [IO.File]::WriteAllText($tmp, [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+','-').Replace('/','_'))
    G secrets create $name --replication-policy=automatic --data-file=$tmp
    Remove-Item $tmp -Force
  }
}
# The NVIDIA key already exists from Assignment 3; copy it under this app's name without printing it.
gcloud secrets describe pitwall-nvidia-api-key 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
  $tmp = [IO.Path]::GetTempFileName()
  gcloud secrets versions access latest --secret a3-nvidia-api-key 2>$null | Set-Content -NoNewline -Encoding ascii $tmp
  G secrets create pitwall-nvidia-api-key --replication-policy=automatic --data-file=$tmp
  Remove-Item $tmp -Force
}
foreach ($name in $SECRETS) {
  gcloud secrets describe $name 2>$null | Out-Null
  if ($LASTEXITCODE -eq 0) { G secrets add-iam-policy-binding $name --member "serviceAccount:$SA" --role roles/secretmanager.secretAccessor --quiet | Out-Null; "secret ready: $name" }
  else { "secret MISSING (run set-secret.ps1): $name" }
}

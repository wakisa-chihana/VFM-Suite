$ErrorActionPreference = "Stop"

$repoPath = "C:\vfmSuite\app"
$venvPath = "$repoPath\venv\Scripts\python.exe"
$nginx    = "C:\nginx\nginx.exe"

Set-Location $repoPath

Write-Host "Checking for new commits..."

git fetch origin

$localHash  = git rev-parse HEAD
$remoteHash = git rev-parse origin/main

if ($localHash -ne $remoteHash) {
    Write-Host "New commits found. Deploying..."

    git pull origin main

    Write-Host "Installing/updating Python dependencies..."
    & $venvPath -m pip install -r requirements.txt

    Write-Host "Running Django deployment checks..."
    & $venvPath manage.py check --deploy

    Write-Host "Running database migrations..."
    & $venvPath manage.py migrate --noinput

    Write-Host "Collecting static files..."
    & $venvPath manage.py collectstatic --noinput

    Write-Host "Restarting VFM services..."
    Restart-Service VFM-Web    -Force
    Restart-Service VFM-Worker -Force
    Restart-Service VFM-Beat   -Force

    # Reload nginx so static file paths and proxy config stay current
    if (Test-Path $nginx) {
        Write-Host "Reloading nginx..."
        & $nginx -s reload
    } else {
        Write-Host "WARNING: nginx not found at $nginx"
        Write-Host "         Run scripts\configure-server.ps1 as Administrator to set it up."
    }

    Write-Host "Waiting for services to start..."
    Start-Sleep -Seconds 5

    Write-Host "Checking service status..."
    Get-Service VFM-Web, VFM-Worker, VFM-Beat | Select-Object Name, Status

    $failedServices = Get-Service VFM-Web, VFM-Worker, VFM-Beat |
        Where-Object { $_.Status -ne "Running" }

    if ($failedServices) {
        Write-Error "Deployment failed: One or more VFM services are not running."
        exit 1
    }

    Write-Host "Deploy complete."
    Write-Host "Commit deployed: $remoteHash"

} else {
    Write-Host "No new commits. Skipping deploy."
    Write-Host "Current commit: $localHash"
}

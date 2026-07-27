#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Configures Windows Firewall and nginx reverse proxy for VFM Suite.
    Run once on the server after first deployment.

.PARAMETER ServerName
    Hostname nginx should respond to. Defaults to _ (any).

.PARAMETER SslCert
    Full path to SSL certificate file (.crt/.pem). Optional.

.PARAMETER SslKey
    Full path to SSL private key file. Optional.

.EXAMPLE
    .\configure-server.ps1
    .\configure-server.ps1 -ServerName vfm.example.com -SslCert C:\certs\vfm.crt -SslKey C:\certs\vfm.key
#>
param(
    [string]$ServerName = $env:NGINX_SERVER_NAME,
    [string]$SslCert    = $env:SSL_CERT_PATH,
    [string]$SslKey     = $env:SSL_KEY_PATH
)

$ErrorActionPreference = "Stop"
$NginxDir   = "C:\nginx"
$AppStatic  = "C:\vfmSuite\app\collected_static"
$AppMedia   = "C:\vfmSuite\app\media"

if (-not $ServerName) { $ServerName = "_" }
$useTls = $SslCert -and $SslKey -and (Test-Path $SslCert) -and (Test-Path $SslKey)

# ---------------------------------------------------------------------------
# 1. Firewall
# ---------------------------------------------------------------------------
Write-Host "==> Configuring firewall rules..."

foreach ($rule in @("VFM-HTTP","VFM-HTTPS","VFM-Daphne-Block-External")) {
    netsh advfirewall firewall delete rule name="$rule" 2>$null | Out-Null
}

netsh advfirewall firewall add rule name="VFM-HTTP"  dir=in action=allow protocol=TCP localport=80  profile=any | Out-Null
netsh advfirewall firewall add rule name="VFM-HTTPS" dir=in action=allow protocol=TCP localport=443 profile=any | Out-Null
# Block direct external access to Daphne — nginx is the only entry point
netsh advfirewall firewall add rule name="VFM-Daphne-Block-External" dir=in action=block protocol=TCP localport=8000 remoteip=!LocalSubnet profile=any | Out-Null

Write-Host "    Firewall: ports 80/443 open, port 8000 blocked externally."

# ---------------------------------------------------------------------------
# 2. Install nginx
# ---------------------------------------------------------------------------
if (-not (Test-Path "$NginxDir\nginx.exe")) {
    Write-Host "==> Downloading nginx 1.26 stable..."
    $zip = "$env:TEMP\nginx.zip"
    Invoke-WebRequest -Uri "https://nginx.org/download/nginx-1.26.3.zip" -OutFile $zip -UseBasicParsing
    Expand-Archive -Path $zip -DestinationPath "C:\" -Force
    $extracted = Get-ChildItem "C:\" -Directory -Filter "nginx-*" | Sort-Object Name -Descending | Select-Object -First 1
    Rename-Item $extracted.FullName $NginxDir -Force
    Remove-Item $zip -Force
    Write-Host "    nginx installed to $NginxDir"
} else {
    Write-Host "==> nginx already present at $NginxDir"
}

# ---------------------------------------------------------------------------
# 3. Write nginx config
# ---------------------------------------------------------------------------
Write-Host "==> Writing nginx config..."

# Shared proxy block — included by both HTTP and HTTPS server blocks
$proxyConf = @"
    # Static files served directly — never hits Daphne
    location /static/ {
        alias $($AppStatic -replace '\\','/')/;
        expires 1y;
        add_header Cache-Control "public, immutable";
        access_log off;
    }

    location /media/ {
        alias $($AppMedia -replace '\\','/')/;
        expires 7d;
        add_header Cache-Control "public";
        access_log off;
    }

    # WebSocket — must pass Upgrade header
    location /ws/ {
        proxy_pass         http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header   Upgrade `$http_upgrade;
        proxy_set_header   Connection "upgrade";
        proxy_set_header   Host `$host;
        proxy_set_header   X-Real-IP `$remote_addr;
        proxy_set_header   X-Forwarded-For `$proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto `$scheme;
        proxy_read_timeout 3600s;
    }

    # All other requests
    location / {
        proxy_pass         http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header   Host `$host;
        proxy_set_header   X-Real-IP `$remote_addr;
        proxy_set_header   X-Forwarded-For `$proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto `$scheme;
        proxy_set_header   Connection "";
        proxy_connect_timeout 10s;
        proxy_send_timeout    60s;
        proxy_read_timeout    60s;
    }
"@

$proxyConf | Set-Content "$NginxDir\conf\vfm-proxy.conf" -Encoding UTF8

if ($useTls) {
    $serverBlock = @"
    server {
        listen 443 ssl;
        server_name $ServerName;
        ssl_certificate     $($SslCert -replace '\\','/');
        ssl_certificate_key $($SslKey  -replace '\\','/');
        ssl_protocols       TLSv1.2 TLSv1.3;
        ssl_ciphers         HIGH:!aNULL:!MD5;
        include             conf/vfm-proxy.conf;
    }
    server {
        listen 80;
        server_name $ServerName;
        return 301 https://`$host`$request_uri;
    }
"@
} else {
    $serverBlock = @"
    server {
        listen 80;
        server_name $ServerName;
        include conf/vfm-proxy.conf;
    }
"@
}

@"
events { worker_connections 1024; }

http {
    include      mime.types;
    default_type application/octet-stream;
    sendfile     on;
    server_tokens off;
    keepalive_timeout        65;
    client_max_body_size     20m;
    client_body_buffer_size  128k;

    gzip on;
    gzip_types text/plain text/css application/json application/javascript text/xml;

$serverBlock
}
"@ | Set-Content "$NginxDir\conf\nginx.conf" -Encoding UTF8

Write-Host "    Config written to $NginxDir\conf\nginx.conf"

# ---------------------------------------------------------------------------
# 4. Validate config
# ---------------------------------------------------------------------------
Write-Host "==> Validating nginx config..."
& "$NginxDir\nginx.exe" -t
if ($LASTEXITCODE -ne 0) { throw "nginx config test failed." }

# ---------------------------------------------------------------------------
# 5. Install nginx as a Windows service and start/reload
# ---------------------------------------------------------------------------
$svc = Get-Service -Name nginx -ErrorAction SilentlyContinue
if (-not $svc) {
    Write-Host "==> Registering nginx as a Windows service..."
    $nssm = (Get-Command nssm -ErrorAction SilentlyContinue)?.Source
    if ($nssm) {
        & nssm install nginx "$NginxDir\nginx.exe"
        & nssm set nginx AppDirectory $NginxDir
        & nssm set nginx Start SERVICE_AUTO_START
    } else {
        sc.exe create nginx binPath= "`"$NginxDir\nginx.exe`"" start= auto DisplayName= "nginx"
    }
    Start-Service nginx
    Write-Host "    nginx service installed and started."
} else {
    Write-Host "==> Reloading nginx..."
    & "$NginxDir\nginx.exe" -s reload
}

# ---------------------------------------------------------------------------
# 6. Remind about Daphne bind address
# ---------------------------------------------------------------------------
Write-Host ""
Write-Host "==> Done."
Write-Host ""
Write-Host "ACTION REQUIRED: Daphne must bind to 127.0.0.1 only (not 0.0.0.0)."
Write-Host "Update your service/startup command to:"
Write-Host "    daphne -b 127.0.0.1 -p 8000 vfmSuite.asgi:application"
Write-Host ""
if ($useTls) {
    Write-Host "VFM Suite is now accessible on https://$ServerName"
} else {
    Write-Host "VFM Suite is now accessible on http://$ServerName"
    Write-Host "No SSL cert provided — add -SslCert and -SslKey to enable HTTPS."
}

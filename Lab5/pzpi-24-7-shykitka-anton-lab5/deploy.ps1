<#
.SYNOPSIS
    Automated deployment and HTTPS verification for EnergyMonitor (Lab 5).
.DESCRIPTION
    1. Ensures .env exists (copies from .env.example if missing).
    2. Ensures TLS certificates exist in energy-monitor/certs/ (mkcert or self-signed X.509).
    3. Builds and starts Docker Compose stack (PostgreSQL 18, FastAPI, Traefik, Mailpit, PgWeb).
    4. Verifies /api/v1/health via HTTPS through Traefik (:8443) and checks DB connectivity.
    5. Runs demo_e2e_deployment.py and checks $LASTEXITCODE.
#>

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppDir = Join-Path $RootDir "energy-monitor"
$CertsDir = Join-Path $AppDir "certs"
$CertFile = Join-Path $CertsDir "energymon.localhost+1.pem"
$KeyFile = Join-Path $CertsDir "energymon.localhost+1-key.pem"

Write-Host "=== [1/5] Checking environment configuration (.env) ===" -ForegroundColor Cyan
$EnvFile = Join-Path $AppDir ".env"
$EnvExample = Join-Path $AppDir ".env.example"
if (-not (Test-Path $EnvFile)) {
    Copy-Item $EnvExample $EnvFile
    Write-Host "Created .env from .env.example."
} else {
    Write-Host "File .env already exists."
}

Write-Host "=== [2/5] Preparing TLS certificates for Traefik ===" -ForegroundColor Cyan
if (-not (Test-Path $CertsDir)) {
    New-Item -ItemType Directory -Force -Path $CertsDir | Out-Null
}
if (-not ((Test-Path $CertFile) -and (Test-Path $KeyFile))) {
    if (Get-Command mkcert -ErrorAction SilentlyContinue) {
        Push-Location $CertsDir
        try {
            mkcert -cert-file $CertFile -key-file $KeyFile "energymon.localhost" "*.energymon.localhost"
            if ($LASTEXITCODE -ne 0) { throw "mkcert failed with exit code $LASTEXITCODE" }
        } finally {
            Pop-Location
        }
    } else {
        Write-Host "mkcert not found, generating self-signed X.509 certificate via Python cryptography..."
        $PyGen = @"
from datetime import UTC, datetime, timedelta
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "energymon.localhost")])
now = datetime.now(UTC)
cert = (
    x509.CertificateBuilder()
    .subject_name(subject)
    .issuer_name(issuer)
    .public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(minutes=5))
    .not_valid_after(now + timedelta(days=365))
    .add_extension(
        x509.SubjectAlternativeName([
            x509.DNSName("energymon.localhost"),
            x509.DNSName("*.energymon.localhost"),
            x509.DNSName("localhost"),
        ]),
        critical=False,
    )
    .sign(key, hashes.SHA256())
)
Path(r"$CertFile").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
Path(r"$KeyFile").write_bytes(
    key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
)
print("Generated self-signed TLS certificate.")
"@
        Push-Location (Join-Path $AppDir "backend")
        try {
            uv run --offline python -c $PyGen
            if ($LASTEXITCODE -ne 0) { throw "Failed to generate TLS certificate." }
        } finally {
            Pop-Location
        }
    }
} else {
    Write-Host "TLS certificates already exist in certs/."
}

Write-Host "=== [3/5] Building and starting Docker Compose stack ===" -ForegroundColor Cyan
Push-Location $AppDir
try {
    docker compose -f compose.yml -f compose.dev.yml up -d --build
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

Write-Host "=== [4/5] Verifying HTTPS healthcheck via Traefik (:8443) ===" -ForegroundColor Cyan
$Ready = $false
for ($i = 1; $i -le 30; $i++) {
    $Out = curl.exe -sk --max-time 3 `
        --resolve "api.energymon.localhost:8443:127.0.0.1" `
        -w "`nHTTP_CODE:%{http_code} TLS_VERSION:%{ssl_verify_result}" `
        "https://api.energymon.localhost:8443/api/v1/health" 2>$null
    if ($LASTEXITCODE -eq 0 -and $Out -match "HTTP_CODE:200" -and $Out -match '"status":"healthy"' -and $Out -match '"database":"connected"') {
        Write-Host "Traefik HTTPS healthcheck OK: $Out" -ForegroundColor Green
        $Ready = $true
        break
    }
    Start-Sleep -Seconds 2
}
if (-not $Ready) {
    throw "Backend did not become healthy via Traefik HTTPS (:8443) within 60 seconds."
}

Write-Host "=== [5/5] Running E2E API demonstration script ===" -ForegroundColor Cyan
$DemoScript = Join-Path $RootDir "scripts\demo_e2e_deployment.py"
Push-Location (Join-Path $AppDir "backend")
try {
    uv run --offline python $DemoScript --base-url "http://127.0.0.1:8000"
    if ($LASTEXITCODE -ne 0) {
        throw "demo_e2e_deployment.py failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

Write-Host "=== EnergyMonitor deployment and verification completed successfully! ===" -ForegroundColor Green

<#
.SYNOPSIS
    Автоматизоване розгортання та перевірка програмної системи EnergyMonitor (ЛР №5).
.DESCRIPTION
    1. Перевіряє наявність .env (копіює з .env.example при відсутності).
    2. Збирає та запускає контейнери PostgreSQL 18, FastAPI Backend (із міграціями Alembic),
       Traefik (HTTPS/TLS), Mailpit та PgWeb.
    3. Очікує готовності /api/v1/health.
    4. Запускає наскрізну перевірку взаємодії IoT-клієнта та сервера.
#>

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppDir = Join-Path $RootDir "energy-monitor"

Write-Host "=== [1/4] Перевірка конфігурації середовища (.env) ===" -ForegroundColor Cyan
$EnvFile = Join-Path $AppDir ".env"
$EnvExample = Join-Path $AppDir ".env.example"
if (-not (Test-Path $EnvFile)) {
    Copy-Item $EnvExample $EnvFile
    Write-Host "Створено .env із шаблону .env.example."
} else {
    Write-Host "Файл .env вже існує."
}

Write-Host "=== [2/4] Збірка та запуск контейнерів Docker Compose ===" -ForegroundColor Cyan
Push-Location $AppDir
try {
    docker compose -f compose.yml -f compose.dev.yml up -d --build
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose завершився з кодом $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

Write-Host "=== [3/4] Очікування готовності FastAPI (/api/v1/health) ===" -ForegroundColor Cyan
$HealthUrl = "http://127.0.0.1:8000/api/v1/health"
$Ready = $false
for ($i = 1; $i -le 30; $i++) {
    try {
        $resp = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 3
        if ($resp.status -eq "healthy" -and $resp.database -eq "connected") {
            Write-Host "Сервер готовий: status=$($resp.status), database=$($resp.database)" -ForegroundColor Green
            $Ready = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 2
    }
}
if (-not $Ready) {
    throw "Сервер не перейшов у стан healthy за 60 секунд."
}

Write-Host "=== [4/4] Запуск наскрізної демонстрації (Бізнес-логіка + Адміністрування + IoT) ===" -ForegroundColor Cyan
$DemoScript = Join-Path $RootDir "scripts\demo_e2e_deployment.py"
uv run --with httpx python $DemoScript --base-url "http://127.0.0.1:8000"
Write-Host "=== Розгортання та перевірка EnergyMonitor завершено успішно! ===" -ForegroundColor Green

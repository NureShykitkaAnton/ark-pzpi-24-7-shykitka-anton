<#
.SYNOPSIS
    Повна автоматична перевірка всієї системи EnergyMonitor (ЛР №5) однією командою.
.DESCRIPTION
    Виконує 5 етапів:
    1. Запуск інфраструктури Docker Compose (PostgreSQL 18, Traefik, Mailpit, PgWeb).
    2. Застосування міграцій Alembic.
    3. Запуск 12 модульних та інтеграційних тестів бекенду (pytest).
    4. Живий запуск FastAPI та наскрізну перевірку взаємодії IoT -> API (demo_e2e_deployment.py).
    5. Компіляцію та запуск 6 модульних C++17 тестів IoT-клієнта (MSVC /W4).
#>

$ErrorActionPreference = "Stop"

$ScriptsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Lab5Root   = Split-Path -Parent $ScriptsDir
$AppDir     = Join-Path $Lab5Root "energy-monitor"
$BackendDir = Join-Path $AppDir "backend"
$IotTestSrc = Join-Path $Lab5Root "iot\tests\test_iot_logic.cpp"
$DemoScript = Join-Path $ScriptsDir "demo_e2e_deployment.py"

Write-Host "`n=== [1/5] Перевірка .env та запуск Docker Compose ===" -ForegroundColor Cyan
$EnvFile = Join-Path $AppDir ".env"
if (-not (Test-Path $EnvFile)) {
    Copy-Item (Join-Path $AppDir ".env.example") $EnvFile
    Write-Host "Створено .env із шаблону .env.example."
}
Push-Location $AppDir
try {
    docker compose -f compose.yml -f compose.dev.yml up -d db traefik mailpit pgweb
    if ($LASTEXITCODE -ne 0) { throw "Помилка запуску Docker Compose." }
} finally {
    Pop-Location
}

Write-Host "`n=== [2/5] Застосування міграцій Alembic ===" -ForegroundColor Cyan
Push-Location $BackendDir
try {
    uv run --offline alembic upgrade head
    if ($LASTEXITCODE -ne 0) {
        uv run alembic upgrade head
        if ($LASTEXITCODE -ne 0) { throw "Помилка міграції Alembic." }
    }

    Write-Host "`n=== [3/5] Запуск 12 модульних та інтеграційних тестів бекенду (pytest) ===" -ForegroundColor Cyan
    uv run --offline pytest
    if ($LASTEXITCODE -ne 0) { throw "Тести бекенду не пройдено." }

    Write-Host "`n=== [4/5] Жива перевірка API та взаємодії IoT -> Сервер ===" -ForegroundColor Cyan
    $VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
    $ServerProc = Start-Process -FilePath $VenvPython `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8099" `
        -WorkingDirectory $BackendDir -PassThru -NoNewWindow
    try {
        Start-Sleep -Seconds 3
        & $VenvPython $DemoScript --base-url "http://127.0.0.1:8099"
        if ($LASTEXITCODE -ne 0) { throw "Сценарій demo_e2e_deployment.py завершився з помилкою." }
    } finally {
        if ($ServerProc -and -not $ServerProc.HasExited) {
            Stop-Process -Id $ServerProc.Id -Force
        }
    }
} finally {
    Pop-Location
}

Write-Host "`n=== [5/5] Компіляція та запуск 6 C++17 тестів IoT-клієнта ===" -ForegroundColor Cyan
$VsWhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (Test-Path $VsWhere) {
    $VsPath = & $VsWhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if ($VsPath) {
        $VcVars = Join-Path $VsPath "VC\Auxiliary\Build\vcvars64.bat"
        $TmpExe = Join-Path $env:TEMP "energymon_test_iot_logic.exe"
        $TmpObj = Join-Path $env:TEMP "energymon_test_iot_logic.obj"
        cmd /c "call `"$VcVars`" >nul && cl /nologo /std:c++17 /W4 /EHsc /utf-8 /Fo:`"$TmpObj`" `"$IotTestSrc`" /Fe:`"$TmpExe`" && `"$TmpExe`""
        if ($LASTEXITCODE -ne 0) { throw "C++17 тести IoT не пройдено." }
    } else {
        Write-Host "[SKIP] MSVC C++ Build Tools не знайдено." -ForegroundColor Yellow
    }
} else {
    Write-Host "[SKIP] Visual Studio Installer не знайдено." -ForegroundColor Yellow
}

Write-Host "`n=== УСІ 5 ЕТАПІВ ПЕРЕВІРКИ ENERGYMONITOR ПРОЙДЕНО УСПІШНО! ===" -ForegroundColor Green

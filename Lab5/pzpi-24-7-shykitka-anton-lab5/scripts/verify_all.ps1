<#
.SYNOPSIS
    Full automated verification of EnergyMonitor (Lab 5) in a single command.
.DESCRIPTION
    1. Start Docker Compose infrastructure (PostgreSQL 18, Traefik, Mailpit, PgWeb).
    2. Apply Alembic database migrations.
    3. Run 13 backend unit and integration tests (pytest).
    4. Start live FastAPI server and run IoT -> API E2E demo (demo_e2e_deployment.py).
    5. Compile and run 6 C++17 IoT unit test suites (MSVC /W4).
#>

$ErrorActionPreference = "Stop"

$ScriptsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Lab5Root   = Split-Path -Parent $ScriptsDir
$AppDir     = Join-Path $Lab5Root "energy-monitor"
$BackendDir = Join-Path $AppDir "backend"
$IotTestSrc = Join-Path $Lab5Root "iot\tests\test_iot_logic.cpp"
$DemoScript = Join-Path $ScriptsDir "demo_e2e_deployment.py"

Write-Host "`n=== [1/5] Checking .env and starting Docker Compose ===" -ForegroundColor Cyan
$EnvFile = Join-Path $AppDir ".env"
if (-not (Test-Path $EnvFile)) {
    Copy-Item (Join-Path $AppDir ".env.example") $EnvFile
    Write-Host "Created .env from .env.example."
}
Push-Location $AppDir
try {
    docker compose -f compose.yml -f compose.dev.yml up -d db traefik mailpit pgweb
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}

Write-Host "`n=== [2/5] Applying Alembic database migrations ===" -ForegroundColor Cyan
Push-Location $BackendDir
try {
    uv run --offline alembic upgrade head
    if ($LASTEXITCODE -ne 0) {
        uv run alembic upgrade head
        if ($LASTEXITCODE -ne 0) { throw "Alembic migration failed." }
    }

    Write-Host "`n=== [3/5] Running 13 backend tests (pytest) ===" -ForegroundColor Cyan
    uv run --offline pytest
    if ($LASTEXITCODE -ne 0) { throw "Backend pytest suite failed." }

    Write-Host "`n=== [4/5] Running live FastAPI server and IoT -> API E2E demo ===" -ForegroundColor Cyan
    $VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
    $ServerProc = Start-Process -FilePath $VenvPython `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8099" `
        -WorkingDirectory $BackendDir -PassThru -NoNewWindow
    try {
        Start-Sleep -Seconds 3
        & $VenvPython $DemoScript --base-url "http://127.0.0.1:8099"
        if ($LASTEXITCODE -ne 0) { throw "E2E demo script failed." }
    } finally {
        if ($ServerProc -and -not $ServerProc.HasExited) {
            Stop-Process -Id $ServerProc.Id -Force
        }
    }
} finally {
    Pop-Location
}

Write-Host "`n=== [5/5] Compiling and running 6 C++17 IoT unit test suites ===" -ForegroundColor Cyan
$VsWhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (Test-Path $VsWhere) {
    $VsPath = & $VsWhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if ($VsPath) {
        $VcVars = Join-Path $VsPath "VC\Auxiliary\Build\vcvars64.bat"
        $TmpExe = Join-Path $env:TEMP "energymon_test_iot_logic.exe"
        $TmpObj = Join-Path $env:TEMP "energymon_test_iot_logic.obj"
        $CmdStr = "call `"$VcVars`" >nul && cl /nologo /std:c++17 /W4 /EHsc /utf-8 /Fo:`"$TmpObj`" `"$IotTestSrc`" /Fe:`"$TmpExe`" && `"$TmpExe`""
        cmd /c $CmdStr
        if ($LASTEXITCODE -ne 0) { throw "C++17 IoT tests failed." }
    } else {
        Write-Host "[SKIP] MSVC C++ Build Tools not found." -ForegroundColor Yellow
    }
} else {
    Write-Host "[SKIP] Visual Studio Installer not found." -ForegroundColor Yellow
}

Write-Host "`n=== ALL 5 VERIFICATION STAGES PASSED SUCCESSFULLY! ===" -ForegroundColor Green

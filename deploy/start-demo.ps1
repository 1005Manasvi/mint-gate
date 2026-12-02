# Public demo from this laptop, $0 and no account: the production images behind a Cloudflare quick tunnel.
#   powershell -ExecutionPolicy Bypass -File deploy\start-demo.ps1          start (prints the public HTTPS URL)
#   powershell -ExecutionPolicy Bypass -File deploy\start-demo.ps1 -Stop    stop everything except Postgres / Redis
# Needs: Docker Desktop running, the images mint-gate-api:dev / mint-gate-worker:dev (docs/deploy.md) or
# MINTGATE_IMAGE_API / MINTGATE_IMAGE_WORKER pointing at GHCR, backend/.env. The URL changes on every start.
# Keep the laptop awake and plugged in while the demo runs. Uses Redis database 1 (database 0 may hold old jobs).
param([switch]$Stop, [int]$PostgresPort = 5433)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $root
$files = @("-f", "docker-compose.yml", "-f", "deploy/compose.prod.yml", "--profile", "tunnel")
$env:POSTGRES_PORT = "$PostgresPort"
$env:MINTGATE_REDIS_DB = "1"

if ($Stop) {
    docker compose @files stop tunnel api worker chain indexer monitor
    Write-Host "Demo stopped (Postgres + Redis keep running; 'docker compose stop' stops them too)." -ForegroundColor Green
    return
}

docker info --format "{{.ServerVersion}}" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not running" }

Write-Host "[1/4] Postgres + Redis" -ForegroundColor Cyan
docker compose up -d --wait postgres redis

Write-Host "[2/4] tunnel" -ForegroundColor Cyan
docker compose @files up -d --force-recreate tunnel
$url = $null
for ($i = 0; $i -lt 40 -and -not $url; $i++) {
    Start-Sleep -Seconds 2
    $m = (docker logs mintgate-tunnel-1 2>&1 | Out-String) | Select-String -Pattern "https://[a-z0-9-]+\.trycloudflare\.com"
    if ($m) { $url = $m.Matches[0].Value }
}
if (-not $url) { throw "the tunnel did not print a URL (docker logs mintgate-tunnel-1)" }
$env:MINTGATE_PUBLIC_URL = $url
$env:MINTGATE_SIWE_DOMAINS = ([uri]$url).Host
$env:HSTS = "1"

Write-Host "[3/4] API, analysis worker, chain worker, indexer, monitor" -ForegroundColor Cyan
docker compose @files up -d --force-recreate migrate api worker chain indexer monitor

Write-Host "[4/4] waiting until it is ready and the models are loaded" -ForegroundColor Cyan
$ready = $false
for ($i = 0; $i -lt 60 -and -not $ready; $i++) {
    Start-Sleep -Seconds 5
    try { $ready = (Invoke-RestMethod -Uri "$url/readyz" -TimeoutSec 15).ok } catch { }
}
for ($i = 0; $i -lt 60; $i++) {
    if ((docker logs mintgate-worker-1 2>&1 | Out-String) -match "pipeline\] ready") { break }
    Start-Sleep -Seconds 5
}
Write-Host ""
Write-Host "Mint-Gate is live at  $url" -ForegroundColor Green
Write-Host "Before recording / sharing: upload one image once (the first analysis after a start is slow)."
Write-Host "Stop with: powershell -ExecutionPolicy Bypass -File deploy\start-demo.ps1 -Stop"

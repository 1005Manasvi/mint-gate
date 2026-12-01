# Deploys Mint-Gate to Azure for Students (idempotent: re-run it to update images or settings).
#
#   powershell -ExecutionPolicy Bypass -File deploy\azure\deploy.ps1                # everything
#   ... -SkipData          infrastructure + apps only (no database / file upload)
#   ... -DataOnly          only (re-)upload the database dump and the files
#   ... -ApiImage ghcr.io/1005manasvi/mint-gate-api:<sha> -WorkerImage ...       # roll out a build
#
# Needs: `az login` with the Azure for Students subscription, Docker (pg_dump / pg_restore run in
# a postgres:16 container), the local compose stack for -Data (source database), backend/.env
# (secrets are read from it and written to Key Vault; nothing is printed).
# Steps: resource group -> core (Bicep pass 1) -> Key Vault secrets -> apps (Bicep pass 2) ->
#        data (pg_dump | pg_restore, Azure Files upload) -> migration job -> smoke test.
param(
    [string]$Location = "centralindia",
    [string]$ResourceGroup = "mintgate-rg",
    [string]$Prefix = "mintgate",
    [string]$ApiImage = "ghcr.io/1005manasvi/mint-gate-api:main",
    [string]$WorkerImage = "ghcr.io/1005manasvi/mint-gate-worker:main",
    [string]$BudgetEmail = "",
    [string]$ChainNetworks = "baseSepolia,sepolia",
    [switch]$AlchemyRpc,          # backend RPCs via Alchemy (key from .env) instead of the public RPCs
    [switch]$SkipData,
    [switch]$DataOnly,
    [switch]$Force                # allow a subscription that is not "Azure for Students"
)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$az = "C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd"
if (-not (Test-Path $az)) { $az = (Get-Command az).Source }
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("mintgate-deploy-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force $tmp | Out-Null

function Invoke-Az {
    # never pass secret values as arguments: they would show up in process lists and error messages
    $out = & $az @args
    if ($LASTEXITCODE -ne 0) { throw "az $($args[0]) $($args[1]) failed (exit $LASTEXITCODE)" }
    return $out
}
function New-Secret([int]$n = 32) {
    $chars = [char[]]"ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    $bytes = New-Object byte[] $n
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
}
function Read-DotEnv([string]$path) {
    $d = @{}
    foreach ($line in Get-Content $path) {
        $l = $line.Trim()
        if ($l -eq "" -or $l.StartsWith("#") -or -not $l.Contains("=")) { continue }
        $k, $v = $l.Split("=", 2)
        $d[$k.Trim()] = $v.Trim().Trim('"').Trim("'")
    }
    return $d
}
function Get-KvSecret([string]$vault, [string]$name) {
    $v = & $az keyvault secret show --vault-name $vault --name $name --query value -o tsv 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return $v
}
function Set-KvSecret([string]$vault, [string]$name, [string]$value) {
    if ([string]::IsNullOrEmpty($value)) { throw "secret $name is empty (check backend/.env)" }
    $f = Join-Path $tmp "s.txt"
    [IO.File]::WriteAllText($f, $value)
    try {
        for ($i = 0; $i -lt 12; $i++) {  # a fresh RBAC role assignment needs a minute to apply
            & $az keyvault secret set --vault-name $vault --name $name --file $f --encoding utf-8 --output none 2>$null
            if ($LASTEXITCODE -eq 0) { return }
            Start-Sleep -Seconds 10
        }
        throw "could not write secret $name to $vault"
    } finally { Remove-Item $f -Force -ErrorAction SilentlyContinue }
}
function Deploy-Bicep([hashtable]$params) {
    $p = @{ '$schema' = "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#"; contentVersion = "1.0.0.0"; parameters = @{} }
    foreach ($k in $params.Keys) { $p.parameters[$k] = @{ value = $params[$k] } }
    $f = Join-Path $tmp "params.json"
    ($p | ConvertTo-Json -Depth 6) | Out-File -Encoding utf8 $f
    try {
        $out = Invoke-Az deployment group create -g $ResourceGroup -n "mintgate-$(Get-Date -Format yyyyMMddHHmmss)" `
            -f (Join-Path $PSScriptRoot "main.bicep") -p "@$f" --query properties.outputs -o json
        return ($out | Out-String | ConvertFrom-Json)
    } finally { Remove-Item $f -Force -ErrorAction SilentlyContinue }
}

try {
    # ---- 0. subscription check -----------------------------------------------------------------
    $acct = Invoke-Az account show -o json | Out-String | ConvertFrom-Json
    Write-Host "subscription: $($acct.name)" -ForegroundColor Cyan
    if ($acct.name -notmatch "Student" -and -not $Force) {
        throw "this is not an Azure for Students subscription: refusing (hosting must cost `$0). Use -Force to override."
    }
    if (-not $BudgetEmail) { $BudgetEmail = $acct.user.name }
    $deployer = (Invoke-Az ad signed-in-user show --query id -o tsv | Out-String).Trim()
    $dotenv = Read-DotEnv (Join-Path $root "backend\.env")
    Invoke-Az group create -n $ResourceGroup -l $Location --output none

    # ---- 1. core -------------------------------------------------------------------------------
    $kvName = (& $az keyvault list -g $ResourceGroup --query "[0].name" -o tsv 2>$null | Out-String).Trim()
    $pgPass = $null
    if ($kvName) { $pgPass = Get-KvSecret $kvName "pg-admin-password" }
    if (-not $pgPass) { $pgPass = New-Secret 32 }
    $base = @{
        location = $Location; prefix = $Prefix; apiImage = $ApiImage; workerImage = $WorkerImage
        postgresAdminPassword = $pgPass; deployerObjectId = $deployer; budgetEmails = @($BudgetEmail)
        budgetStartDate = (Get-Date -Day 1).ToString("yyyy-MM-01"); chainNetworks = $ChainNetworks
    }
    if (-not $DataOnly) {
        Write-Host "[1/5] core resources (Bicep pass 1: ~10 min the first time, Postgres is the slow part)" -ForegroundColor Cyan
        $out = Deploy-Bicep ($base + @{ deployApps = $false })
        $kvName = $out.keyVaultName.value

        # ---- 2. secrets ----------------------------------------------------------------------------
        Write-Host "[2/5] Key Vault secrets ($kvName)" -ForegroundColor Cyan
        $pgHost = $out.postgresHost.value
        $redisPass = Get-KvSecret $kvName "redis-password"
        if (-not $redisPass) { $redisPass = New-Secret 32 }
        Set-KvSecret $kvName "pg-admin-password" $pgPass
        Set-KvSecret $kvName "database-url" "postgresql+psycopg://mintgate:$pgPass@${pgHost}:5432/mintgate?sslmode=require"
        Set-KvSecret $kvName "redis-password" $redisPass
        Set-KvSecret $kvName "redis-url" "redis://:$redisPass@$Prefix-redis:6379/0"
        Set-KvSecret $kvName "verifier-private-key" $dotenv["VERIFIER_PRIVATE_KEY"]
        Set-KvSecret $kvName "reviewer-key" $dotenv["REVIEWER_KEY"]
        Set-KvSecret $kvName "pinata-jwt" $dotenv["PINATA_JWT"]
        Set-KvSecret $kvName "discord-webhook-url" $dotenv["DISCORD_WEBHOOK_URL"]
        if ($AlchemyRpc) {
            Set-KvSecret $kvName "rpc-url-sepolia" ("https://eth-sepolia.g.alchemy.com/v2/" + $dotenv["ALCHEMY_API_KEY"])
            Set-KvSecret $kvName "rpc-url-basesepolia" ("https://base-sepolia.g.alchemy.com/v2/" + $dotenv["ALCHEMY_API_KEY"])
        } else {
            Set-KvSecret $kvName "rpc-url-sepolia" "https://sepolia.gateway.tenderly.co"  # publicnode prunes old logs
            Set-KvSecret $kvName "rpc-url-basesepolia" "https://base-sepolia.gateway.tenderly.co"  # sepolia.base.org: <= 500 blocks per eth_getLogs
        }

        # ---- 3. apps -------------------------------------------------------------------------------
        Write-Host "[3/5] container apps (Bicep pass 2)" -ForegroundColor Cyan
        $out = Deploy-Bicep ($base + @{ deployApps = $true })
    } else {
        $out = Deploy-Bicep ($base + @{ deployApps = $true })
    }
    $url = $out.publicUrl.value

    # ---- 4. data -------------------------------------------------------------------------------
    if (-not $SkipData) {
        Write-Host "[4/5] data: database dump -> Azure Postgres, files -> Azure Files" -ForegroundColor Cyan
        $pgServer = $out.postgresServer.value; $pgHost = $out.postgresHost.value
        $myIp = (Invoke-RestMethod -Uri "https://api.ipify.org" -TimeoutSec 20).Trim()
        Invoke-Az postgres flexible-server firewall-rule create -g $ResourceGroup -n $pgServer -r deploy-client --start-ip-address $myIp --end-ip-address $myIp --output none
        try {
            $dump = Join-Path $tmp "mintgate.dump"
            docker exec mintgate-postgres-1 pg_dump -U mintgate -d mintgate -Fc -Z 6 -f /tmp/mintgate.dump
            if ($LASTEXITCODE -ne 0) { throw "pg_dump failed (is the local compose stack running?)" }
            docker cp mintgate-postgres-1:/tmp/mintgate.dump $dump
            docker exec mintgate-postgres-1 rm -f /tmp/mintgate.dump
            $envFile = Join-Path $tmp "pg.env"
            [IO.File]::WriteAllText($envFile, "PGPASSWORD=$pgPass`nPGSSLMODE=require`n")
            try {
                docker run --rm --env-file $envFile -v "${tmp}:/d" postgres:16 `
                    pg_restore -h $pgHost -U mintgate -d mintgate --no-owner --no-privileges --clean --if-exists -j 2 /d/mintgate.dump
                if ($LASTEXITCODE -gt 1) { throw "pg_restore failed" }  # 1 = warnings (e.g. extension comments)
            } finally { Remove-Item $envFile -Force -ErrorAction SilentlyContinue }
            Remove-Item $dump -Force
        } finally {
            Invoke-Az postgres flexible-server firewall-rule delete -g $ResourceGroup -n $pgServer -r deploy-client --yes --output none
        }
        $st = $out.storageAccount.value
        $key = (Invoke-Az storage account keys list -g $ResourceGroup -n $st --query "[0].value" -o tsv | Out-String).Trim()
        $env:AZURE_STORAGE_KEY = $key  # read by az storage; never printed
        try {
            foreach ($pair in @(
                    @("storage", "backend\storage\nft", "nft"),
                    @("storage", "backend\storage\uploads", "uploads"),
                    @("storage", "backend\storage\evidence", "evidence"),
                    @("storage", "backend\storage\metadata", "metadata"),
                    @("storage", "backend\storage\disputes", "disputes"),
                    @("reference", "backend\data\merged\originals_cleaned", "seed"),
                    @("reference", "backend\data\realworld\images", "art"))) {
                $src = Join-Path $root $pair[1]
                if (-not (Test-Path $src)) { Write-Host "  skip $($pair[1]) (missing)"; continue }
                Write-Host "  upload $($pair[1]) -> $($pair[0])/$($pair[2])"
                & $az storage directory create --account-name $st --share-name $pair[0] --name $pair[2] --output none
                Invoke-Az storage file upload-batch --account-name $st --destination $pair[0] --destination-path $pair[2] `
                    --source $src --max-connections 8 --no-progress --output none
            }
        } finally { Remove-Item Env:AZURE_STORAGE_KEY -ErrorAction SilentlyContinue }
    }

    # ---- 5. migrations + smoke test ----------------------------------------------------------------
    Write-Host "[5/5] migrations + smoke test" -ForegroundColor Cyan
    Invoke-Az containerapp job start -g $ResourceGroup -n "$Prefix-migrate" --output none
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 10
        $s = (& $az containerapp job execution list -g $ResourceGroup -n "$Prefix-migrate" --query "[0].properties.status" -o tsv | Out-String).Trim()
        if ($s -in @("Succeeded", "Failed")) { break }
    }
    Write-Host "  migration job: $s"
    $ready = $null
    for ($i = 0; $i -lt 20; $i++) {
        try { $ready = Invoke-RestMethod -Uri "$url/readyz" -TimeoutSec 30; break } catch { Start-Sleep -Seconds 10 }
    }
    Write-Host "  /readyz: $($ready | ConvertTo-Json -Compress)"
    Write-Host "Mint-Gate is live at $url" -ForegroundColor Green
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}

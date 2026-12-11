param(
    [ValidateSet("best", "baseline-b", "baseline-a", "oracle", "smoke", "routed", "baselines", "export", "report", "check-keys")]
    [string]$Phase = "oracle",

    [ValidateSet("heuristic-v1", "llm-advisor-v1")]
    [string]$RouterEngine = "heuristic-v1",

    [string]$EnvType = "docker",

    [double]$BuildTimeoutMultiplier = 2.0,

    [double]$AgentSetupTimeoutMultiplier = 3.0,

    [int]$Concurrency = 1,

    [bool]$SkipCompleted = $true,

    [switch]$SkipKeyCheck,

    [string[]]$Tasks = @(
        "swe-rebench/copier-org__copier-2646",
        "swe-rebench/nesquena__hermes-webui-330_interface",
        "swe-rebench/pyinfra-dev__pyinfra-1679_interface",
        "swe-rebench/olofk__fusesoc-776_interface",
        "swe-rebench/sigma67__ytmusicapi-909_interface"
    )
)

$ErrorActionPreference = "Stop"

# Ensure harbor_adapter.routed_pi:RoutedPiAgent resolves from repo root
$env:PYTHONPATH = "."

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$HarborExe = Join-Path $RepoRoot ".venv\Scripts\harbor.exe"

if (-not (Test-Path $PythonExe)) {
    throw "Python venv executable not found at $PythonExe"
}
if (-not (Test-Path $HarborExe)) {
    throw "Harbor CLI not found at $HarborExe"
}

# Auto-configure TLS CA bundle via certifi so api.harborframework.com works cleanly on Windows
$CertFile = (& $PythonExe -c "import certifi; print(certifi.where())" | Out-String).Trim()
if ($CertFile -and (Test-Path $CertFile)) {
    $env:SSL_CERT_FILE = $CertFile
    $env:REQUESTS_CA_BUNDLE = $CertFile
}

function Get-CachedTaskDir {
    param([string]$TaskRef)

    $taskSlug = ($TaskRef -split "/")[-1]
    $pkgRoot = Join-Path $env:USERPROFILE ".cache\harbor\tasks\packages\swe-rebench\$taskSlug"
    if (Test-Path $pkgRoot) {
        return Get-ChildItem -Path $pkgRoot -Directory -ErrorAction SilentlyContinue |
            Where-Object { Test-Path (Join-Path $_.FullName "task.toml") } |
            Sort-Object LastWriteTime -Descending |
            Select-Object -First 1
    }
    return $null
}

function Resolve-TaskTargetArgs {
    param([string]$TaskRef)

    $cachedDir = Get-CachedTaskDir -TaskRef $TaskRef
    if ($cachedDir) {
        return @("-p", $cachedDir.FullName)
    }
    return @("-t", $TaskRef)
}

function Invoke-HarborChecked {
    param([string[]]$Arguments)

    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $HarborExe @Arguments | Out-Host
    $exitCode = [int]$LASTEXITCODE
    $ErrorActionPreference = $prevPref
    return $exitCode
}

function Invoke-PrePullBaseImage {
    param([string]$TaskRef)

    $cachedDir = Get-CachedTaskDir -TaskRef $TaskRef
    if (-not $cachedDir) {
        Write-Host "[pre-pull] Fetching task metadata for $TaskRef via harbor --dry-run..."
        # Download/resolve task package metadata first if not yet cached
        $null = Invoke-HarborChecked -Arguments @("run", "-t", $TaskRef, "-a", "oracle", "--dry-run", "-y")
        $cachedDir = Get-CachedTaskDir -TaskRef $TaskRef
    }
    if (-not $cachedDir) {
        Write-Host "[pre-pull] No cached Dockerfile yet for $TaskRef; Harbor will fetch & build directly."
        return
    }

    $dfPath = Join-Path $cachedDir.FullName "environment\Dockerfile"
    if (-not (Test-Path $dfPath)) { return }

    $fromLine = Get-Content $dfPath | Where-Object { $_ -match "^\s*FROM\s+" } | Select-Object -First 1
    if (-not $fromLine) { return }
    $baseImage = ($fromLine -replace "^\s*FROM\s+", "").Trim().Split(" ")[0]

    $existingId = (& docker images -q $baseImage 2>$null | Out-String).Trim()
    if ($existingId) {
        Write-Host "[pre-pull] Cached locally: $baseImage ($existingId)"
        return
    }

    Write-Host "[pre-pull] Pulling base image for $TaskRef -> $baseImage ..."
    $pulled = $false
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        & docker pull $baseImage | Out-Host
        if ($LASTEXITCODE -eq 0) {
            $pulled = $true
            break
        }
        Write-Warning "[pre-pull] Attempt $attempt/3 failed for $baseImage; retrying in 5s..."
        Start-Sleep -Seconds 5
    }
    if (-not $pulled) {
        throw "Failed to pull base image $baseImage after 3 attempts."
    }
}

function Test-TaskAlreadyPassed {
    param(
        [string]$BatchName,
        [string]$TaskRef
    )

    $taskSlug = ($TaskRef -split "/")[-1]
    $roots = @(Join-Path $RepoRoot "jobs\$BatchName")
    if ($BatchName -eq "week1-final-best" -or $BatchName -eq "week1-final-routed") {
        $roots += (Join-Path $RepoRoot "jobs\week1-final-best")
        $roots += (Join-Path $RepoRoot "jobs\week1-final-routed")
        $roots += (Join-Path $RepoRoot "runs\best\$taskSlug")
    } elseif ($BatchName -eq "week1-final-baseline-a") {
        $roots += (Join-Path $RepoRoot "runs\baseline-a\$taskSlug")
    } elseif ($BatchName -eq "week1-final-baseline-b") {
        $roots += (Join-Path $RepoRoot "runs\baseline-b\$taskSlug")
    } elseif ($BatchName -eq "week1-final-oracle") {
        $oracleDirs = Get-ChildItem -Path (Join-Path $RepoRoot "jobs") -Directory -Filter "oracle*" -ErrorAction SilentlyContinue
        foreach ($d in $oracleDirs) {
            $roots += $d.FullName
        }
        $roots += (Join-Path $RepoRoot "runs\oracle\$taskSlug")
    }

    $candidates = @()
    foreach ($root in $roots) {
        if (-not (Test-Path $root)) { continue }
        $resultFiles = Get-ChildItem -Path $root -Recurse -Filter "result.json" -ErrorAction SilentlyContinue
        foreach ($rf in $resultFiles) {
            try {
                $data = Get-Content $rf.FullName -Raw | ConvertFrom-Json
                if (-not $data.PSObject.Properties["trial_name"]) { continue }
                $haystack = "$($data.task_name) $($data.trial_name) $($data.task_id.path) $($data.config.task.path)"
                if ($haystack -notmatch [regex]::Escape($taskSlug)) { continue }
                $hasJobParent = Test-Path (Join-Path $rf.Directory.Parent.FullName "result.json")
                $candidates += [PSCustomObject]@{
                    StartedAt    = [string]$data.started_at
                    HasJobParent = if ($hasJobParent) { 1 } else { 0 }
                    LastWriteUtc = $rf.LastWriteTimeUtc
                    File         = $rf
                    Data         = $data
                }
            } catch {
                continue
            }
        }
    }

    if ($candidates.Count -eq 0) { return $null }
    $latest = $candidates | Sort-Object StartedAt, HasJobParent, LastWriteUtc -Descending | Select-Object -First 1
    $data = $latest.Data
    if ($null -ne $data.exception_info) { return $null }
    if ($null -eq $data.verifier_result -or $null -eq $data.verifier_result.rewards -or $null -eq $data.verifier_result.rewards.reward) { return $null }
    $parentJobResult = Join-Path $latest.File.Directory.Parent.FullName "result.json"
    if (Test-Path $parentJobResult) {
        try {
            $jobData = Get-Content $parentJobResult -Raw | ConvertFrom-Json
            if ($null -ne $jobData.stats -and [int]$jobData.stats.n_errored_trials -ne 0) {
                return $null
            }
        } catch {
            return $null
        }
    }
    return $latest.File.FullName
}

function Invoke-ExportRunsAndTraces {
    $exportScript = Join-Path $PSScriptRoot "export_runs_and_traces.py"
    if (Test-Path $exportScript) {
        & $PythonExe $exportScript | Out-Host
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "export_runs_and_traces.py exited with code $LASTEXITCODE"
        }
    }
}

function Invoke-HarborBatch {
    param(
        [string]$BatchName,
        [string]$AgentSpec,
        [string[]]$TargetTasks,
        [string]$ModelName = "",
        [string]$RouterEngine = "",
        [string]$RouterDisabled = "",
        [string[]]$ExtraArgs = @()
    )

    if ($RouterEngine) { $env:PI_ROUTER_ENGINE = $RouterEngine } else { Remove-Item Env:PI_ROUTER_ENGINE -ErrorAction SilentlyContinue }
    if ($RouterDisabled) { $env:PI_ROUTER_DISABLED = $RouterDisabled } else { Remove-Item Env:PI_ROUTER_DISABLED -ErrorAction SilentlyContinue }

    foreach ($taskRef in $TargetTasks) {
        if ($SkipCompleted) {
            $passedPath = Test-TaskAlreadyPassed -BatchName $BatchName -TaskRef $taskRef
            if ($passedPath) {
                Write-Host "[skip] $taskRef already passed (reward=1.0) in $passedPath"
                continue
            }
        }
        if ($EnvType -eq "docker") {
            Invoke-PrePullBaseImage -TaskRef $taskRef
        }
        $targetArgs = Resolve-TaskTargetArgs -TaskRef $taskRef
        $argsList = @("run") + $targetArgs + @(
            "-a", $AgentSpec,
            "-e", $EnvType,
            "-n", "$Concurrency",
            "--no-force-build",
            "--environment-build-timeout-multiplier", "$BuildTimeoutMultiplier",
            "--agent-setup-timeout-multiplier", "$AgentSetupTimeoutMultiplier",
            "-o", "jobs/$BatchName",
            "-y"
        )
        if ($ModelName) {
            $argsList += @("-m", $ModelName)
        }
        if ($ExtraArgs.Count -gt 0) {
            $argsList += $ExtraArgs
        }

        Write-Host "`n=== Running [$BatchName] on $taskRef (env=$EnvType, target=$($targetArgs -join ' ')) ==="
        $exitCode = Invoke-HarborChecked -Arguments $argsList
        Invoke-ExportRunsAndTraces
        if ($exitCode -ne 0) {
            throw "Harbor run failed for [$BatchName] on $taskRef (exit code $exitCode)."
        }
    }
}

function Initialize-PrimarySingleKeys {
    if (-not $env:KILO_API_KEY -and $env:KILO_API_KEYS) {
        $first = ($env:KILO_API_KEYS -split "," | ForEach-Object { $_.Trim().Trim('"').Trim("'") } | Where-Object { $_ -and $_.ToLower() -ne "public" } | Select-Object -First 1)
        if ($first) { $env:KILO_API_KEY = ($first -replace "^(?i)bearer\s+", "") }
    }
    if (-not $env:KILO_API_KEY) {
        $env:KILO_API_KEY = "public"
    }
    if (-not $env:GEMINI_API_KEY -and $env:GEMINI_API_KEYS) {
        $first = ($env:GEMINI_API_KEYS -split "," | ForEach-Object { $_.Trim().Trim('"').Trim("'") } | Where-Object { $_ } | Select-Object -First 1)
        if ($first) { $env:GEMINI_API_KEY = ($first -replace "^(?i)bearer\s+", "") }
    }
}

function Assert-ProviderKeys {
    param([bool]$RequireGemini = $true)
    Initialize-PrimarySingleKeys
    if ($RequireGemini) {
        $hasGem = [bool]($env:GEMINI_API_KEY -or $env:GEMINI_API_KEYS)
        if (-not $hasGem) { throw "Missing GEMINI_API_KEY or GEMINI_API_KEYS in environment." }
    }
}

function Get-UniqueKeyPool {
    param(
        [string]$Prefix,
        [string]$PoolEnv,
        [string]$SingleEnv,
        [bool]$IgnorePublic = $false
    )

    $seen = @{}
    $pool = @()
    $rawItems = @()
    if ($PoolEnv) { $rawItems += ($PoolEnv -split ",") }
    if ($SingleEnv) { $rawItems += $SingleEnv }

    foreach ($item in $rawItems) {
        $cleaned = ($item -as [string]).Trim().Trim('"').Trim("'")
        $cleaned = $cleaned -replace "^(?i)bearer\s+", ""
        $cleaned = $cleaned.Trim()
        if (-not $cleaned) { continue }
        if ($IgnorePublic -and $cleaned.ToLower() -eq "public") { continue }
        if ($seen.ContainsKey($cleaned)) { continue }
        $seen[$cleaned] = $true
        $pool += @{
            label = "${Prefix}_key_$($pool.Count + 1)"
            key = $cleaned
        }
    }
    return ,$pool
}

function Test-ProviderKeys {
    param(
        [bool]$ProbeGenerate = $false,
        [bool]$CheckKilo = $true,
        [bool]$CheckGemini = $true
    )
    Assert-ProviderKeys -RequireGemini $CheckGemini

    $kiloModel = "nvidia/nemotron-3.5-lightning:free"
    $geminiModel = "gemini-3.8-flash"
    $failed = $false

    if ($CheckKilo) {
        $kiloPool = Get-UniqueKeyPool -Prefix "kilo" -PoolEnv $env:KILO_API_KEYS -SingleEnv $env:KILO_API_KEY -IgnorePublic $true
        if ($kiloPool.Count -eq 0) {
            $kiloTargets = @(@{ label = "kilo_public_free"; key = $null })
        } else {
            $kiloTargets = $kiloPool
        }

        foreach ($entry in $kiloTargets) {
            $headers = @{}
            if ($entry.key) {
                $headers["Authorization"] = "Bearer $($entry.key)"
            }
            $payload = @{
                model = $kiloModel
                messages = @(@{ role = "user"; content = "Reply with OK" })
                max_tokens = 16
            } | ConvertTo-Json -Depth 4
            try {
                $resp = Invoke-WebRequest -Uri "https://api.kilo.ai/api/gateway/chat/completions" -Method Post -Headers $headers -ContentType "application/json" -Body $payload -TimeoutSec 45 -UseBasicParsing
                $status = [int]$resp.StatusCode
                if ($status -eq 200) {
                    Write-Host "PASS [kilo] $($entry.label): HTTP $status (model=$kiloModel, public_unauth=$($null -eq $entry.key))"
                } else {
                    Write-Host "FAIL [kilo] $($entry.label): HTTP $status"
                    $failed = $true
                }
            } catch {
                $status = 0
                if ($_.Exception.Response) {
                    $status = [int]$_.Exception.Response.StatusCode
                }
                Write-Host "FAIL [kilo] $($entry.label): HTTP $status ($($_.Exception.Message))"
                $failed = $true
            }
        }
    }

    if ($CheckGemini) {
        $gemPool = Get-UniqueKeyPool -Prefix "gemini" -PoolEnv $env:GEMINI_API_KEYS -SingleEnv $env:GEMINI_API_KEY
        $gemSuccess = 0
        $firstHealthyGemKey = $null
        foreach ($entry in $gemPool) {
            $payload = @{
                contents = @(@{ parts = @(@{ text = "ok" }) })
                generationConfig = @{ maxOutputTokens = 1 }
            } | ConvertTo-Json -Depth 5
            try {
                # Never log the URL containing ?key=...
                $resp = Invoke-WebRequest -Uri "https://generativelanguage.googleapis.com/v1beta/models/${geminiModel}:generateContent?key=$($entry.key)" -Method Post -ContentType "application/json" -Body $payload -TimeoutSec 45 -UseBasicParsing
                $status = [int]$resp.StatusCode
                if ($status -eq 200) {
                    $gemSuccess += 1
                    if (-not $firstHealthyGemKey) { $firstHealthyGemKey = $entry.key }
                    Write-Host "PASS [gemini] $($entry.label): HTTP $status (model=$geminiModel, generate_probe=True)"
                } else {
                    Write-Host "WARN [gemini] $($entry.label): HTTP $status (will pass if another key succeeds)"
                }
            } catch {
                $status = 0
                if ($_.Exception.Response) {
                    $status = [int]$_.Exception.Response.StatusCode
                }
                Write-Host "WARN [gemini] $($entry.label): HTTP $status ($($_.Exception.Message))"
            }
        }
        if ($gemSuccess -lt 1) {
            Write-Host "FAIL [gemini] 0/$($gemPool.Count) Gemini keys returned HTTP 200."
            $failed = $true
        } else {
            $env:GEMINI_API_KEY = $firstHealthyGemKey
            if ($gemSuccess -lt $gemPool.Count) {
                Write-Host "PASS [gemini] $gemSuccess/$($gemPool.Count) key(s) healthy; continuing with healthy key(s)."
            }
        }
    }

    if ($failed) {
        throw "Provider key preflight failed. Fix connectivity or exported keys before launching Harbor (or pass -SkipKeyCheck)."
    }
}

function Invoke-PreflightIfEnabled {
    param(
        [bool]$CheckKilo = $true,
        [bool]$CheckGemini = $true
    )
    Initialize-PrimarySingleKeys
    if ($SkipKeyCheck) {
        Write-Host "[preflight] -SkipKeyCheck set; skipping remote provider checks (CheckKilo=$CheckKilo, CheckGemini=$CheckGemini)."
        return
    }
    Test-ProviderKeys -CheckKilo $CheckKilo -CheckGemini $CheckGemini
}

$KiloAuthArgs = @("--api-key-name", "KILO_API_KEY")
$GeminiBaselineArgs = @("--api-key-name", "GEMINI_API_KEY")

switch ($Phase) {
    "check-keys" {
        Test-ProviderKeys -ProbeGenerate $true
    }
    "oracle" {
        Invoke-HarborBatch -BatchName "week1-final-oracle" -AgentSpec "oracle" -TargetTasks $Tasks
    }
    "smoke" {
        Invoke-PreflightIfEnabled -CheckKilo $true -CheckGemini $true
        Invoke-HarborBatch `
            -BatchName "week1-final-smoke" `
            -AgentSpec "harbor_adapter.routed_pi:RoutedPiAgent" `
            -TargetTasks @($Tasks[0]) `
            -ModelName "kilo/nvidia/nemotron-3.5-lightning:free" `
            -RouterEngine $RouterEngine `
            -ExtraArgs $KiloAuthArgs
    }
    { $_ -in @("best", "routed") } {
        Invoke-PreflightIfEnabled -CheckKilo $true -CheckGemini $true
        Invoke-HarborBatch `
            -BatchName "week1-final-best" `
            -AgentSpec "harbor_adapter.routed_pi:RoutedPiAgent" `
            -TargetTasks $Tasks `
            -ModelName "kilo/nvidia/nemotron-3.5-lightning:free" `
            -RouterEngine $RouterEngine `
            -ExtraArgs $KiloAuthArgs
    }
    "baseline-b" {
        Invoke-PreflightIfEnabled -CheckKilo $true -CheckGemini $false
        Invoke-HarborBatch `
            -BatchName "week1-final-baseline-b" `
            -AgentSpec "harbor_adapter.routed_pi:BaselineBPiAgent" `
            -TargetTasks $Tasks `
            -ModelName "kilo/nvidia/nemotron-3.5-lightning:free" `
            -ExtraArgs $KiloAuthArgs
    }
    "baseline-a" {
        Invoke-PreflightIfEnabled -CheckKilo $false -CheckGemini $true
        Invoke-HarborBatch `
            -BatchName "week1-final-baseline-a" `
            -AgentSpec "harbor_adapter.routed_pi:BaselineAPiAgent" `
            -TargetTasks $Tasks `
            -ModelName "google/gemini-3.8-flash" `
            -ExtraArgs $GeminiBaselineArgs
    }
    "baselines" {
        Invoke-PreflightIfEnabled -CheckKilo $true -CheckGemini $true
        Invoke-HarborBatch `
            -BatchName "week1-final-baseline-b" `
            -AgentSpec "harbor_adapter.routed_pi:BaselineBPiAgent" `
            -TargetTasks $Tasks `
            -ModelName "kilo/nvidia/nemotron-3.5-lightning:free" `
            -ExtraArgs $KiloAuthArgs
        Invoke-HarborBatch `
            -BatchName "week1-final-baseline-a" `
            -AgentSpec "harbor_adapter.routed_pi:BaselineAPiAgent" `
            -TargetTasks $Tasks `
            -ModelName "google/gemini-3.8-flash" `
            -ExtraArgs $GeminiBaselineArgs
    }
    "export" {
        Invoke-ExportRunsAndTraces
    }
    "report" {
        Invoke-ExportRunsAndTraces
        $summaryScript = Join-Path $PSScriptRoot "summarize_harbor_runs.py"
        & $PythonExe $summaryScript
        if ($LASTEXITCODE -ne 0) {
            throw "summarize_harbor_runs.py failed with exit code $LASTEXITCODE"
        }
    }
}

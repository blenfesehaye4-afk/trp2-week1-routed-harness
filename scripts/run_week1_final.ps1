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

    foreach ($root in $roots) {
        if (-not (Test-Path $root)) { continue }
        $resultFiles = Get-ChildItem -Path $root -Recurse -Filter "result.json" -ErrorAction SilentlyContinue
        foreach ($rf in $resultFiles) {
            try {
                $data = Get-Content $rf.FullName -Raw | ConvertFrom-Json
                if (-not $data.PSObject.Properties["trial_name"]) { continue }
                $haystack = "$($data.task_name) $($data.trial_name) $($data.task_id.path) $($data.config.task.path)"
                if ($haystack -notmatch [regex]::Escape($taskSlug)) { continue }
                $reward = [double]($data.verifier_result.rewards.reward)
                if ($reward -ge 1.0 -and $null -eq $data.exception_info) {
                    return $rf.FullName
                }
            } catch {
                continue
            }
        }
    }
    return $null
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
    if (-not $env:REQUESTY_API_KEY -and $env:REQUESTY_API_KEYS) {
        $first = ($env:REQUESTY_API_KEYS -split "," | ForEach-Object { $_.Trim().Trim('"').Trim("'") } | Where-Object { $_ } | Select-Object -First 1)
        if ($first) { $env:REQUESTY_API_KEY = ($first -replace "^(?i)bearer\s+", "") }
    }
    if (-not $env:GEMINI_API_KEY -and $env:GEMINI_API_KEYS) {
        $first = ($env:GEMINI_API_KEYS -split "," | ForEach-Object { $_.Trim().Trim('"').Trim("'") } | Where-Object { $_ } | Select-Object -First 1)
        if ($first) { $env:GEMINI_API_KEY = ($first -replace "^(?i)bearer\s+", "") }
    }
}

function Assert-ProviderKeys {
    Initialize-PrimarySingleKeys
    $hasRq = [bool]($env:REQUESTY_API_KEY -or $env:REQUESTY_API_KEYS)
    $hasGem = [bool]($env:GEMINI_API_KEY -or $env:GEMINI_API_KEYS)
    if (-not $hasRq) { throw "Missing REQUESTY_API_KEY or REQUESTY_API_KEYS in environment." }
    if (-not $hasGem) { throw "Missing GEMINI_API_KEY or GEMINI_API_KEYS in environment." }
}

function Test-ProviderKeys {
    param([bool]$ProbeGenerate = $false)
    Assert-ProviderKeys

    $env:COPPERLINE_PROBE_GENERATE = if ($ProbeGenerate) { "1" } else { "0" }

    $checkScript = @'
import json, os, ssl, sys, urllib.error, urllib.request

def build_pool(prefix, pool_env, single_env):
    seen = set()
    pool = []
    raw_items = (os.environ.get(pool_env, "")).split(",") + [os.environ.get(single_env, "")]
    for item in raw_items:
        cleaned = item.strip().strip('"').strip("'")
        if cleaned.lower().startswith("bearer "):
            cleaned = cleaned[7:].strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        pool.append((f"{prefix}_key_{len(pool) + 1}", cleaned))
    return pool

ca_file = os.environ.get("SSL_CERT_FILE") or None
ctx = ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()
probe_gen = os.environ.get("COPPERLINE_PROBE_GENERATE") == "1"

def http_json(url, method="GET", headers=None, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"raw": body[:200]}
        return exc.code, parsed
    except Exception as exc:
        return 0, {"error": type(exc).__name__}

rq_pool = build_pool("requesty", "REQUESTY_API_KEYS", "REQUESTY_API_KEY")
gem_pool = build_pool("gemini", "GEMINI_API_KEYS", "GEMINI_API_KEY")
or_pool = build_pool("openrouter", "OPENROUTER_API_KEYS", "OPENROUTER_API_KEY")
requesty_model_id = "nvidia/nemotron-3.5-lightning-30b-a3b"
gemini_model_id = "gemini-3.8-flash"

failed = False

for label, key in rq_pool:
    headers = {"Authorization": f"Bearer {key}"}
    status, data = http_json("https://router.requesty.ai/v1/models", headers=headers)
    if status == 200 and probe_gen:
        status, data = http_json(
            "https://router.requesty.ai/v1/chat/completions",
            method="POST",
            headers=headers,
            payload={
                "model": requesty_model_id,
                "messages": [{"role": "user", "content": "ok"}],
                "max_tokens": 1,
            },
        )
    if status == 200:
        print(f"PASS [requesty] {label}: HTTP {status} (model={requesty_model_id}, generate_probe={probe_gen})")
    else:
        err = data.get("error", data) if isinstance(data, dict) else data
        print(f"FAIL [requesty] {label}: HTTP {status} ({err})")
        failed = True

for label, key in gem_pool:
    # Never print the URL containing ?key=...
    status, data = http_json(
        f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model_id}?key={key}"
    )
    if status == 200 and probe_gen:
        status, data = http_json(
            f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model_id}:generateContent?key={key}",
            method="POST",
            payload={
                "contents": [{"parts": [{"text": "ok"}]}],
                "generationConfig": {"maxOutputTokens": 1},
            },
        )
    if status == 200:
        print(f"PASS [gemini] {label}: HTTP {status} (model={gemini_model_id}, generate_probe={probe_gen})")
    else:
        err = data.get("error", {}) if isinstance(data, dict) else {}
        err_detail = err.get("message", err.get("status", "request_failed")) if isinstance(err, dict) else str(data)
        print(f"FAIL [gemini] {label}: HTTP {status} ({err_detail})")
        failed = True

if not or_pool:
    print("INFO [openrouter] Optional backup unset; primary runs use Requesty + Google AI Studio.")
else:
    for label, key in or_pool:
        status, data = http_json(
            "https://openrouter.ai/api/v1/key",
            headers={"Authorization": f"Bearer {key}"},
        )
        if status == 200:
            d = data.get("data", {}) if isinstance(data, dict) else {}
            print(f"INFO [openrouter] {label}: HTTP {status} (limit_remaining={d.get('limit_remaining')})")
        else:
            print(f"WARN [openrouter] {label}: HTTP {status} (optional backup unavailable; non-fatal)")

sys.exit(1 if failed else 0)
'@

    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $checkScript | & $PythonExe - | Out-Host
    $exitCode = [int]$LASTEXITCODE
    $ErrorActionPreference = $prevPref
    Remove-Item Env:COPPERLINE_PROBE_GENERATE -ErrorAction SilentlyContinue
    if ($exitCode -ne 0) {
        throw "Provider key preflight failed for Requesty or Gemini. Fix your exported keys before launching Harbor."
    }
}

$RequestyRoutedArgs = @("--api-key-name", "REQUESTY_API_KEY")
$RequestyBaselineArgs = @(
    "--base-url", "https://router.requesty.ai/v1",
    "--api-key-name", "REQUESTY_API_KEY",
    "--ak", "model_api=openai-completions",
    "--ak", "context_window=1048576",
    "--ak", "max_output_tokens=65536",
    "--ak", "reasoning_effort=low"
)

switch ($Phase) {
    "check-keys" {
        Test-ProviderKeys -ProbeGenerate $true
    }
    "oracle" {
        Invoke-HarborBatch -BatchName "week1-final-oracle" -AgentSpec "oracle" -TargetTasks $Tasks
    }
    "smoke" {
        Test-ProviderKeys
        Invoke-HarborBatch `
            -BatchName "week1-final-smoke" `
            -AgentSpec "harbor_adapter.routed_pi:RoutedPiAgent" `
            -TargetTasks @($Tasks[0]) `
            -ModelName "requesty/nvidia/nemotron-3.5-lightning-30b-a3b" `
            -RouterEngine $RouterEngine `
            -ExtraArgs $RequestyRoutedArgs
    }
    { $_ -in @("best", "routed") } {
        Test-ProviderKeys
        Invoke-HarborBatch `
            -BatchName "week1-final-best" `
            -AgentSpec "harbor_adapter.routed_pi:RoutedPiAgent" `
            -TargetTasks $Tasks `
            -ModelName "requesty/nvidia/nemotron-3.5-lightning-30b-a3b" `
            -RouterEngine $RouterEngine `
            -ExtraArgs $RequestyRoutedArgs
    }
    "baseline-b" {
        Test-ProviderKeys
        Invoke-HarborBatch `
            -BatchName "week1-final-baseline-b" `
            -AgentSpec "pi" `
            -TargetTasks $Tasks `
            -ModelName "openai/nvidia/nemotron-3.5-lightning-30b-a3b" `
            -ExtraArgs $RequestyBaselineArgs
    }
    "baseline-a" {
        Test-ProviderKeys
        Invoke-HarborBatch `
            -BatchName "week1-final-baseline-a" `
            -AgentSpec "pi" `
            -TargetTasks $Tasks `
            -ModelName "gemini/gemini-3.8-flash"
    }
    "baselines" {
        Test-ProviderKeys
        Invoke-HarborBatch `
            -BatchName "week1-final-baseline-b" `
            -AgentSpec "pi" `
            -TargetTasks $Tasks `
            -ModelName "openai/nvidia/nemotron-3.5-lightning-30b-a3b" `
            -ExtraArgs $RequestyBaselineArgs
        Invoke-HarborBatch `
            -BatchName "week1-final-baseline-a" `
            -AgentSpec "pi" `
            -TargetTasks $Tasks `
            -ModelName "gemini/gemini-3.8-flash"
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

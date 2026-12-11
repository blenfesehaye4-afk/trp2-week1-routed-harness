param(
    [ValidateSet("oracle", "baseline-b", "best", "baseline-a", "report")]
    [string]$StartPhase = "oracle",

    [ValidateSet("heuristic-v1", "llm-advisor-v1")]
    [string]$RouterEngine = "heuristic-v1",

    [string]$EnvType = "docker",

    [int]$Concurrency = 1
)

$ErrorActionPreference = "Stop"

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$RunnerScript = Join-Path $PSScriptRoot "run_week1_final.ps1"
$ShellExe = (Get-Process -Id $PID).Path
if (-not $ShellExe) { $ShellExe = "powershell.exe" }
$JobsDir = Join-Path $RepoRoot "jobs"
if (-not (Test-Path $JobsDir)) {
    New-Item -ItemType Directory -Path $JobsDir -Force | Out-Null
}
$LogPath = Join-Path $JobsDir "week1_supervisor.log"

$HeldOutTasks = @(
    "swe-rebench/copier-org__copier-2646",
    "swe-rebench/nesquena__hermes-webui-330_interface",
    "swe-rebench/pyinfra-dev__pyinfra-1679_interface",
    "swe-rebench/olofk__fusesoc-776_interface",
    "swe-rebench/sigma67__ytmusicapi-909_interface"
)

function Write-SupervisorLog {
    param([string]$Message)

    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$ts] $Message"
    Write-Host $line
    Add-Content -Path $LogPath -Value $line -Encoding UTF8
}

function Invoke-LoggedRunner {
    param([string[]]$RunnerArgs)

    Write-SupervisorLog ("CMD: scripts\run_week1_final.ps1 " + ($RunnerArgs -join " "))
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $ShellExe -NoProfile -ExecutionPolicy Bypass -File $RunnerScript @RunnerArgs 2>&1 | ForEach-Object {
        $text = [string]$_
        $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
        Write-Host $text
        Add-Content -Path $LogPath -Value "[$ts] $text" -Encoding UTF8
    }
    $exitCode = [int]$LASTEXITCODE
    $ErrorActionPreference = $prevPref
    return $exitCode
}

function Get-PhaseRoots {
    param(
        [string]$PhaseName,
        [string]$TaskSlug
    )

    $roots = @()
    switch ($PhaseName) {
        "oracle" {
            $roots += (Join-Path $RepoRoot "jobs\week1-final-oracle")
            $oracleDirs = Get-ChildItem -Path $JobsDir -Directory -Filter "oracle*" -ErrorAction SilentlyContinue
            foreach ($d in $oracleDirs) { $roots += $d.FullName }
            $roots += (Join-Path $RepoRoot "runs\oracle\$TaskSlug")
        }
        "baseline-b" {
            $roots += (Join-Path $RepoRoot "jobs\week1-final-baseline-b")
            $roots += (Join-Path $RepoRoot "runs\baseline-b\$TaskSlug")
        }
        "best" {
            $roots += (Join-Path $RepoRoot "jobs\week1-final-best")
            $roots += (Join-Path $RepoRoot "jobs\week1-final-routed")
            $roots += (Join-Path $RepoRoot "runs\best\$TaskSlug")
        }
        "baseline-a" {
            $roots += (Join-Path $RepoRoot "jobs\week1-final-baseline-a")
            $roots += (Join-Path $RepoRoot "runs\baseline-a\$TaskSlug")
        }
    }
    return $roots
}

function Get-TaskLatestStatus {
    param(
        [string]$PhaseName,
        [string]$TaskRef
    )

    $taskSlug = ($TaskRef -split "/")[-1]
    $candidates = @()
    foreach ($root in (Get-PhaseRoots -PhaseName $PhaseName -TaskSlug $taskSlug)) {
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

    if ($candidates.Count -eq 0) {
        return "ERROR"
    }

    $latest = $candidates | Sort-Object StartedAt, HasJobParent, LastWriteUtc -Descending | Select-Object -First 1
    $data = $latest.Data
    if ($null -ne $data.exception_info) {
        return "ERROR"
    }
    if ($null -eq $data.verifier_result -or $null -eq $data.verifier_result.rewards -or $null -eq $data.verifier_result.rewards.reward) {
        return "ERROR"
    }

    $parentJobResult = Join-Path $latest.File.Directory.Parent.FullName "result.json"
    if (Test-Path $parentJobResult) {
        try {
            $jobData = Get-Content $parentJobResult -Raw | ConvertFrom-Json
            if ($null -ne $jobData.stats -and [int]$jobData.stats.n_errored_trials -ne 0) {
                return "ERROR"
            }
        } catch {
            return "ERROR"
        }
    }

    $reward = [double]($data.verifier_result.rewards.reward)
    if ($reward -ge 1.0) {
        return "PASS"
    }
    return "FAIL_CLEAN"
}

function Get-PhaseErrorTasks {
    param([string]$PhaseName)

    $remaining = @()
    foreach ($taskRef in $HeldOutTasks) {
        $status = Get-TaskLatestStatus -PhaseName $PhaseName -TaskRef $taskRef
        if ($status -eq "ERROR") {
            $remaining += $taskRef
        }
    }
    return $remaining
}

function Invoke-SupervisedPhase {
    param(
        [string]$PhaseName,
        [int]$MaxAttempts,
        [int]$BackoffSeconds,
        [string[]]$ExtraRunnerArgs = @()
    )

    Write-SupervisorLog "================ PHASE: $PhaseName (max_attempts=$MaxAttempts, backoff=${BackoffSeconds}s) ================"
    for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
        $pending = Get-PhaseErrorTasks -PhaseName $PhaseName
        if ($pending.Count -eq 0) {
            Write-SupervisorLog "[$PhaseName] All 5 tasks finished cleanly (0 ERROR trials remaining)."
            return
        }

        Write-SupervisorLog "[$PhaseName] Attempt $attempt/$MaxAttempts - pending/errored tasks ($($pending.Count)): $($pending -join ', ')"
        # SkipCompleted defaults to $true in run_week1_final.ps1 (omit in -File mode to avoid PS bool string parse)
        $runnerArgs = @(
            "-Phase", $PhaseName,
            "-RouterEngine", $RouterEngine,
            "-EnvType", $EnvType,
            "-Concurrency", "$Concurrency"
        ) + $ExtraRunnerArgs

        $exitCode = Invoke-LoggedRunner -RunnerArgs $runnerArgs
        $after = Get-PhaseErrorTasks -PhaseName $PhaseName
        if ($after.Count -eq 0 -and $exitCode -eq 0) {
            Write-SupervisorLog "[$PhaseName] Completed cleanly on attempt $attempt/$MaxAttempts."
            return
        }

        Write-SupervisorLog "[$PhaseName] Attempt $attempt/$MaxAttempts ended (exitCode=$exitCode, remainingErrorTasks=$($after.Count))."
        if ($attempt -lt $MaxAttempts -and $after.Count -gt 0) {
            Write-SupervisorLog "[$PhaseName] Sleeping ${BackoffSeconds}s before retry..."
            Start-Sleep -Seconds $BackoffSeconds
        }
    }

    $finalErrs = Get-PhaseErrorTasks -PhaseName $PhaseName
    if ($finalErrs.Count -gt 0) {
        Write-SupervisorLog "WARN [$PhaseName] Exhausted $MaxAttempts attempts with stubborn ERROR tasks: $($finalErrs -join ', ')"
    }
}

function Wait-GeminiReadiness {
    param(
        [int]$MaxAttempts = 60,
        [int]$PollSeconds = 120
    )

    Write-SupervisorLog "================ GEMINI READINESS GATE (check-keys: up to $MaxAttempts attempts every ${PollSeconds}s) ================"
    for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
        $exitCode = Invoke-LoggedRunner -RunnerArgs @("-Phase", "check-keys")
        if ($exitCode -eq 0) {
            Write-SupervisorLog "[check-keys] PASS on attempt $attempt/$MaxAttempts. Proceeding."
            return $true
        }
        Write-SupervisorLog "[check-keys] Attempt $attempt/$MaxAttempts failed (exitCode=$exitCode)."
        if ($attempt -lt $MaxAttempts) {
            Write-SupervisorLog "[check-keys] Waiting ${PollSeconds}s before next readiness poll..."
            Start-Sleep -Seconds $PollSeconds
        }
    }
    Write-SupervisorLog "WARN [check-keys] Still failing after $MaxAttempts attempts; continuing into supervised runs anyway."
    return $false
}

function Write-FinalStatusMatrix {
    $phases = @("oracle", "baseline-b", "best", "baseline-a")
    Write-SupervisorLog "================ FINAL STATUS MATRIX (4 PHASES x 5 TASKS) ================"
    Write-SupervisorLog ("{0,-38} | {1,-10} | {2,-10} | {3,-10} | {4,-10}" -f "Task", "oracle", "baseline-b", "best", "baseline-a")
    Write-SupervisorLog ("-" * 88)
    foreach ($taskRef in $HeldOutTasks) {
        $slug = ($taskRef -split "/")[-1]
        $vals = @()
        foreach ($p in $phases) {
            $vals += (Get-TaskLatestStatus -PhaseName $p -TaskRef $taskRef)
        }
        Write-SupervisorLog ("{0,-38} | {1,-10} | {2,-10} | {3,-10} | {4,-10}" -f $slug, $vals[0], $vals[1], $vals[2], $vals[3])
    }
}

Write-SupervisorLog "Supervisor started (StartPhase=$StartPhase, RouterEngine=$RouterEngine, EnvType=$EnvType, Concurrency=$Concurrency)"

$PhaseOrder = @("oracle", "baseline-b", "best", "baseline-a", "report")
$StartIndex = [Array]::IndexOf($PhaseOrder, $StartPhase)
$GeminiChecked = $false

try {
    if ($StartIndex -le 0) {
        Invoke-SupervisedPhase -PhaseName "oracle" -MaxAttempts 3 -BackoffSeconds 20
    }
    if ($StartIndex -le 1) {
        Invoke-SupervisedPhase -PhaseName "baseline-b" -MaxAttempts 4 -BackoffSeconds 30 -ExtraRunnerArgs @("-SkipKeyCheck")
    }
    if ($StartIndex -le 2) {
        $null = Wait-GeminiReadiness -MaxAttempts 60 -PollSeconds 120
        $GeminiChecked = $true
        Invoke-SupervisedPhase -PhaseName "best" -MaxAttempts 4 -BackoffSeconds 60
    }
    if ($StartIndex -le 3) {
        if (-not $GeminiChecked) {
            $null = Wait-GeminiReadiness -MaxAttempts 60 -PollSeconds 120
        }
        Invoke-SupervisedPhase -PhaseName "baseline-a" -MaxAttempts 4 -BackoffSeconds 60
    }
} finally {
    Write-SupervisorLog "================ PHASE: report ================"
    $reportExit = Invoke-LoggedRunner -RunnerArgs @("-Phase", "report")
    Write-SupervisorLog "[report] Exited with code $reportExit"
    Write-FinalStatusMatrix
    Write-SupervisorLog "Supervisor finished. Full log saved to jobs\week1_supervisor.log"
}

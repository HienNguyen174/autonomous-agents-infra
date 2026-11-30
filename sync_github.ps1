$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$logFile = Join-Path $root "github_sync.log"
$lockPath = Join-Path $root ".github_sync.lock"

function Write-SyncLog([string]$message) {
    $line = "[{0}] {1}" -f (Get-Date).ToString("yyyy-MM-dd HH:mm:ss"), $message
    Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
}

try {
    $lock = [IO.File]::Open(
        $lockPath,
        [IO.FileMode]::OpenOrCreate,
        [IO.FileAccess]::ReadWrite,
        [IO.FileShare]::None
    )
}
catch {
    exit 0
}

try {
    $allowed = @(
        ".gitignore",
        "README.md",
        "SWARM.md",
        "Dockerfile",
        "arena.Dockerfile",
        "docker-compose.yml",
        "entrypoint.sh",
        "arena.py",
        "egress_proxy.py",
        "setup_egress_proxy.sh",
        "start_agents_network.ps1",
        "sanitize_vault.py",
        "sync_github.ps1"
    )
    $existing = @(
        $allowed |
            ForEach-Object { Join-Path $root $_ } |
            Where-Object { Test-Path -LiteralPath $_ -PathType Leaf }
    )

    if (Test-Path -LiteralPath (Join-Path $root ".git") -PathType Container) {
        if ($existing.Count -gt 0) {
            git -C $root add -- $existing 2>&1 | ForEach-Object { Write-SyncLog $_ }
        }
        git -C $root diff --cached --quiet
        if ($LASTEXITCODE -ne 0) {
            $staged = @(git -C $root diff --cached --name-only)
            $blocked = @(
                $staged | Where-Object {
                    $_ -match '(^|/)(security|vault|arena-data|deepseek|gemini)(/|$)' -or
                    $_ -match '(^|/)\.env(\.|$)' -or
                    $_ -match '\.(key|token|pem)$'
                }
            )
            if ($blocked.Count -gt 0) {
                git -C $root reset 2>&1 | ForEach-Object { Write-SyncLog $_ }
                Write-SyncLog "Infrastructure commit blocked by a protected path."
            }
            else {
                git -C $root commit -m ("chore: sync infrastructure {0}" -f (Get-Date).ToString("yyyy-MM-dd HH:mm"))
                if ($LASTEXITCODE -eq 0) {
                    Write-SyncLog "Committed infrastructure changes."
                }
            }
        }

        $ahead = [int](git -C $root rev-list --count origin/main..HEAD 2>$null)
        if ($ahead -gt 0) {
            git -C $root push origin HEAD:main 2>&1 | ForEach-Object { Write-SyncLog $_ }
            if ($LASTEXITCODE -eq 0) {
                Write-SyncLog "Pushed infrastructure repository."
            }
            else {
                Write-SyncLog "Infrastructure push failed."
            }
        }
    }

    foreach ($repo in @("deepseek/workspace", "gemini/workspace")) {
        $path = Join-Path $root $repo
        if (-not (Test-Path -LiteralPath (Join-Path $path ".git"))) {
            continue
        }
        git -C $path add -A 2>&1 | ForEach-Object { Write-SyncLog "$repo $_" }
        $staged = @(git -C $path diff --cached --name-only)
        $blocked = @(
            $staged | Where-Object {
                $_ -match '(^|/)(\.env(\.|$)|\.git-credentials|\.netrc|secrets|wallets)(/|$)' -or
                $_ -match '(^|/)(id|keypair[^/]*)\.json$' -or
                $_ -match '\.(key|pem)$'
            }
        )
        if ($blocked.Count -gt 0) {
            git -C $path reset 2>&1 | ForEach-Object { Write-SyncLog "$repo $_" }
            Write-SyncLog "Commit blocked for $repo by a protected path."
        }
        elseif ($staged.Count -gt 0) {
            git -C $path commit -m ("chore: sync agent workspace {0}" -f (Get-Date).ToString("yyyy-MM-dd HH:mm"))
            if ($LASTEXITCODE -eq 0) {
                Write-SyncLog "Committed changes for $repo."
            }
        }
        $ahead = [int](git -C $path rev-list --count origin/master..HEAD 2>$null)
        if ($ahead -gt 0) {
            git -C $path push origin HEAD:master 2>&1 | ForEach-Object { Write-SyncLog "$repo $_" }
            if ($LASTEXITCODE -eq 0) {
                Write-SyncLog "Pushed $repo."
            }
            else {
                Write-SyncLog "Push failed for $repo."
            }
        }
    }
}
finally {
    $lock.Dispose()
}

$ErrorActionPreference = "Stop"
$workspace = Split-Path -Parent $MyInvocation.MyCommand.Path

for ($attempt = 0; $attempt -lt 60; $attempt++) {
    try {
        $proxyBytes = [Convert]::ToBase64String(
            [IO.File]::ReadAllBytes((Join-Path $workspace "egress_proxy.py"))
        )
        $setupBytes = [Convert]::ToBase64String(
            [IO.File]::ReadAllBytes((Join-Path $workspace "setup_egress_proxy.sh"))
        )
        $proxyBytes | wsl.exe -d docker-desktop -e sh -lc "base64 -d > /tmp/egress_proxy.py"
        if ($LASTEXITCODE -ne 0) { throw "Could not copy proxy source." }
        $setupBytes | wsl.exe -d docker-desktop -e sh -lc "base64 -d > /tmp/setup_egress_proxy.sh"
        if ($LASTEXITCODE -ne 0) { throw "Could not copy setup script." }
        wsl.exe -d docker-desktop -e sh /tmp/setup_egress_proxy.sh
        if ($LASTEXITCODE -eq 0) { exit 0 }
    }
    catch {
        Start-Sleep -Seconds 5
    }
}

exit 1

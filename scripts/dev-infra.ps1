param(
    [Parameter(Position = 0)]
    [ValidateSet('start', 'stop', 'restart', 'status', 'logs')]
    [string]$Action = 'status'
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot

function Assert-DockerReady {
    $dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $dockerCmd) {
        Write-Host '[ERROR] docker command not found in PATH. Install or start Docker Desktop first.'
        exit 1
    }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & docker info *> $null
        $infoCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    if ($infoCode -ne 0) {
        Write-Host '[ERROR] Docker daemon is not running or unreachable. Start Docker Desktop, wait until it shows Running, then retry.'
        exit 1
    }
}

Push-Location $RepoRoot
try {
    Assert-DockerReady
    switch ($Action) {
        'start' {
            docker compose up -d --wait mysql
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
        'stop' {
            docker compose stop mysql
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
        'restart' {
            docker compose restart mysql
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
        'status' {
            docker compose ps
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
        'logs' {
            docker compose logs --tail 80 mysql
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
    }
}
finally {
    Pop-Location
}

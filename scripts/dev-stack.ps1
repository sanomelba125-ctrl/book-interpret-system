param(
    [Parameter(Position = 0)]
    [ValidateSet('start', 'stop', 'status', 'adb-reverse')]
    [string]$Action = 'status',
    [switch]$BindLan,
    [switch]$SkipFrontend
)

$ErrorActionPreference = 'Stop'

$RepoRoot = Split-Path -Parent $PSScriptRoot
$LocalConfig = Join-Path $PSScriptRoot 'dev.local.ps1'
if (Test-Path $LocalConfig) {
    . $LocalConfig
}

$RunDir = Join-Path $RepoRoot 'storage\run'
$PidFile = Join-Path $RunDir 'dev-stack.pids.json'

$PythonExe = if (-not [string]::IsNullOrWhiteSpace($env:BISHE_PYTHON_EXE)) { $env:BISHE_PYTHON_EXE } else { 'python' }
$JavaExe = if (-not [string]::IsNullOrWhiteSpace($env:BISHE_JAVA_EXE)) { $env:BISHE_JAVA_EXE } else { 'java' }

$ProbeDir = Join-Path $RepoRoot 'probe_engine'
$BackendDir = Join-Path $RepoRoot 'backend'
$AdminWebDir = Join-Path $RepoRoot 'admin-web'
$CompanionAppDir = Join-Path $RepoRoot 'companion-app'

$AppPorts = @(8080, 8000, 5173, 5174)
$AllPorts = @(3306, 8080, 8000, 5173, 5174)

function Resolve-BackendJar {
    $targetDir = Join-Path $BackendDir 'target'
    if (-not (Test-Path $targetDir)) {
        return $null
    }
    $jar = Get-ChildItem -Path $targetDir -Filter 'book-interpret-backend-*.jar' -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Extension -eq '.jar' -and $_.Name -notlike '*.original' } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if ($jar) {
        return $jar.FullName
    }
    return $null
}

function Test-PortListening {
    param([int]$Port)
    $conns = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
    if ($conns) {
        return $true
    }
    return $false
}

function Get-PortListenerPids {
    param([int]$Port)
    $conns = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
    if (-not $conns) {
        return @()
    }
    $ids = $conns | Select-Object -ExpandProperty OwningProcess -Unique
    return @($ids)
}

function Get-ProcessIdentity {
    param([int]$ProcessId)
    if ($ProcessId -le 0) {
        return $null
    }
    $proc = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $proc) {
        return $null
    }
    $startUtc = $null
    try {
        $startUtc = $proc.StartTime.ToUniversalTime().ToString('o')
    }
    catch {
        $startUtc = $null
    }
    return [ordered]@{
        pid          = [int]$proc.Id
        processName  = [string]$proc.ProcessName
        startTimeUtc = $startUtc
    }
}

function Test-ProcessMatchesIdentity {
    param(
        [int]$ProcessId,
        [string]$ExpectedProcessName,
        [string]$ExpectedStartTimeUtc
    )
    if ($ProcessId -le 0) {
        return $false
    }
    $proc = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $proc) {
        return $false
    }
    if (-not [string]::IsNullOrWhiteSpace($ExpectedProcessName)) {
        if (-not [string]::Equals([string]$proc.ProcessName, $ExpectedProcessName, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $false
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($ExpectedStartTimeUtc)) {
        try {
            $actualStart = $proc.StartTime.ToUniversalTime()
            $expectedStart = [DateTime]::Parse($ExpectedStartTimeUtc, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind).ToUniversalTime()
            $diffSec = [Math]::Abs(($actualStart - $expectedStart).TotalSeconds)
            if ($diffSec -gt 2.0) {
                return $false
            }
        }
        catch {
            return $false
        }
    }
    return $true
}

function Resolve-ExecutablePath {
    param([string]$Candidate)
    if ([string]::IsNullOrWhiteSpace($Candidate)) {
        return $null
    }
    if (Test-Path -LiteralPath $Candidate -PathType Leaf) {
        return (Resolve-Path -LiteralPath $Candidate).Path
    }
    $cmd = Get-Command $Candidate -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) {
        return $cmd.Source
    }
    return $null
}

function Resolve-AdbPath {
    if (-not [string]::IsNullOrWhiteSpace($env:BISHE_ADB_EXE)) {
        return Resolve-ExecutablePath -Candidate $env:BISHE_ADB_EXE
    }
    return Resolve-ExecutablePath -Candidate 'adb'
}

function Read-PidRecords {
    if (-not (Test-Path $PidFile)) {
        return @()
    }
    try {
        $raw = [System.IO.File]::ReadAllText($PidFile, [System.Text.UTF8Encoding]::new($false))
        if ([string]::IsNullOrWhiteSpace($raw)) {
            return @()
        }
        $parsed = $raw | ConvertFrom-Json
        if ($parsed -is [System.Array]) {
            return @($parsed)
        }
        if ($null -ne $parsed -and $null -ne $parsed.services) {
            return @($parsed.services)
        }
        return @($parsed)
    }
    catch {
        Write-Warning "Failed to parse PID file ($PidFile): $($_.Exception.Message)"
        return @()
    }
}

function Save-PidRecords {
    param(
        [string]$BindHost,
        [array]$Records
    )
    if (-not (Test-Path $RunDir)) {
        New-Item -ItemType Directory -Path $RunDir -Force | Out-Null
    }
    $payload = [ordered]@{
        updatedAt = (Get-Date).ToUniversalTime().ToString('o')
        bindHost  = $BindHost
        services  = @($Records)
    }
    $json = $payload | ConvertTo-Json -Depth 5
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($PidFile, $json, $utf8NoBom)
}

function Show-LogTail {
    param(
        [string]$ServiceName,
        [string]$ErrLog,
        [string]$OutLog,
        [int]$Lines = 30
    )
    if ($ErrLog -and (Test-Path $ErrLog)) {
        $errLines = Get-Content -Path $ErrLog -Tail $Lines -ErrorAction SilentlyContinue
        if ($errLines) {
            Write-Host "--- Last $Lines lines of $ErrLog ($ServiceName stderr) ---"
            $errLines | ForEach-Object { Write-Host $_ }
        }
    }
    if ($OutLog -and (Test-Path $OutLog)) {
        $outLines = Get-Content -Path $OutLog -Tail $Lines -ErrorAction SilentlyContinue
        if ($outLines) {
            Write-Host "--- Last $Lines lines of $OutLog ($ServiceName stdout) ---"
            $outLines | ForEach-Object { Write-Host $_ }
        }
    }
}

function Wait-HttpOk {
    param(
        [string]$Url,
        [int]$TimeoutSeconds,
        [System.Diagnostics.Process]$WrapperProc = $null
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if ($null -ne $WrapperProc -and $WrapperProc.HasExited) {
            return $false
        }
        try {
            $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
            if ([int]$resp.StatusCode -eq 200) {
                return $true
            }
        }
        catch {
            Start-Sleep -Milliseconds 500
            continue
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Wait-PortReady {
    param(
        [int]$Port,
        [int]$TimeoutSeconds,
        [System.Diagnostics.Process]$WrapperProc = $null
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if ($null -ne $WrapperProc -and $WrapperProc.HasExited) {
            return $false
        }
        if (Test-PortListening -Port $Port) {
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Build-ListenerRecord {
    param(
        [string]$Name,
        [int]$Port,
        [string]$BindHost,
        [int]$WrapperPid,
        [string]$WrapperProcessName,
        [string]$WrapperStartTimeUtc,
        [bool]$Managed,
        [string]$OutLog,
        [string]$ErrLog
    )
    $listenerPids = Get-PortListenerPids -Port $Port
    $listenPid = if ($listenerPids.Count -gt 0) { [int]$listenerPids[0] } else { [int]$WrapperPid }
    $ident = Get-ProcessIdentity -ProcessId $listenPid
    $procName = if ($ident) { [string]$ident.processName } else { '' }
    $startTimeUtc = if ($ident) { $ident.startTimeUtc } else { $null }
    return [ordered]@{
        name                = $Name
        port                = $Port
        pid                 = $listenPid
        wrapperPid          = if ($WrapperPid -gt 0) { [int]$WrapperPid } else { $null }
        processName         = $procName
        startTimeUtc        = $startTimeUtc
        wrapperProcessName  = if ($WrapperProcessName) { $WrapperProcessName } else { $null }
        wrapperStartTimeUtc = if ($WrapperStartTimeUtc) { $WrapperStartTimeUtc } else { $null }
        managed             = $Managed
        host                = $BindHost
        outLog              = $OutLog
        errLog              = $ErrLog
    }
}

function Start-ManagedServiceAndWait {
    param(
        [string]$Name,
        [int]$Port,
        [string]$BindHost,
        [string]$FilePath,
        [string[]]$ArgumentList,
        [string]$WorkingDirectory,
        [hashtable]$TempEnv,
        [string]$HealthUrl,
        [int]$TimeoutSeconds,
        [hashtable]$ExistingByName
    )

    if (Test-PortListening -Port $Port) {
        $existingPids = Get-PortListenerPids -Port $Port
        $listenPid = [int]$existingPids[0]
        Write-Host "[SKIP] $Name port $Port is already listening (PID: $($existingPids -join ','))"

        if ($ExistingByName.ContainsKey($Name)) {
            $prev = $ExistingByName[$Name]
            $prevManaged = ($null -ne $prev.managed -and [bool]$prev.managed)
            if ($prevManaged -and ([int]$prev.pid -eq $listenPid) -and (Test-ProcessMatchesIdentity -ProcessId $listenPid -ExpectedProcessName ([string]$prev.processName) -ExpectedStartTimeUtc ([string]$prev.startTimeUtc))) {
                if ($HealthUrl) {
                    $healthy = Wait-HttpOk -Url $HealthUrl -TimeoutSeconds $TimeoutSeconds
                    if (-not $healthy) {
                        Write-Host "[ERROR] Existing $Name on port $Port did not return HTTP 200 from $HealthUrl within ${TimeoutSeconds}s."
                        Show-LogTail -ServiceName $Name -ErrLog ([string]$prev.errLog) -OutLog ([string]$prev.outLog) -Lines 30
                        return @{ ok = $false; record = $null }
                    }
                }
                return @{ ok = $true; record = $prev }
            }
        }

        if ($HealthUrl) {
            $healthy = Wait-HttpOk -Url $HealthUrl -TimeoutSeconds $TimeoutSeconds
            if (-not $healthy) {
                Write-Host "[ERROR] Existing listener for $Name on port $Port did not return HTTP 200 from $HealthUrl within ${TimeoutSeconds}s."
                return @{ ok = $false; record = $null }
            }
        }

        $unmanagedRec = Build-ListenerRecord `
            -Name $Name `
            -Port $Port `
            -BindHost $BindHost `
            -WrapperPid 0 `
            -WrapperProcessName '' `
            -WrapperStartTimeUtc '' `
            -Managed $false `
            -OutLog '' `
            -ErrLog ''
        return @{ ok = $true; record = $unmanagedRec }
    }

    $outLog = Join-Path $RunDir "$Name.out.log"
    $errLog = Join-Path $RunDir "$Name.err.log"

    $savedEnv = @{}
    if ($TempEnv) {
        foreach ($key in $TempEnv.Keys) {
            $savedEnv[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
            [Environment]::SetEnvironmentVariable($key, [string]$TempEnv[$key], 'Process')
        }
    }

    try {
        $proc = Start-Process `
            -FilePath $FilePath `
            -ArgumentList $ArgumentList `
            -WorkingDirectory $WorkingDirectory `
            -RedirectStandardOutput $outLog `
            -RedirectStandardError $errLog `
            -WindowStyle Hidden `
            -PassThru
    }
    finally {
        if ($TempEnv) {
            foreach ($key in $savedEnv.Keys) {
                [Environment]::SetEnvironmentVariable($key, $savedEnv[$key], 'Process')
            }
        }
    }

    $wrapIdent = Get-ProcessIdentity -ProcessId ([int]$proc.Id)
    $wrapProcName = if ($wrapIdent) { [string]$wrapIdent.processName } else { '' }
    $wrapStartUtc = if ($wrapIdent) { [string]$wrapIdent.startTimeUtc } else { '' }

    Write-Host "[START] $Name wrapperPID=$($proc.Id) host=$BindHost port=$Port logs=$outLog"

    $ready = $false
    if ($HealthUrl) {
        Write-Host "[WAIT]  $Name waiting up to ${TimeoutSeconds}s for HTTP 200 at $HealthUrl ..."
        $ready = Wait-HttpOk -Url $HealthUrl -TimeoutSeconds $TimeoutSeconds -WrapperProc $proc
    }
    else {
        Write-Host "[WAIT]  $Name waiting up to ${TimeoutSeconds}s for port $Port ..."
        $ready = Wait-PortReady -Port $Port -TimeoutSeconds $TimeoutSeconds -WrapperProc $proc
    }

    if (-not $ready) {
        Write-Host "[ERROR] $Name failed to become ready within ${TimeoutSeconds}s."
        Show-LogTail -ServiceName $Name -ErrLog $errLog -OutLog $outLog -Lines 30
        if (-not $proc.HasExited) {
            & taskkill.exe /PID $proc.Id /T /F 2>&1 | Out-Null
        }
        return @{ ok = $false; record = $null }
    }

    $rec = Build-ListenerRecord `
        -Name $Name `
        -Port $Port `
        -BindHost $BindHost `
        -WrapperPid ([int]$proc.Id) `
        -WrapperProcessName $wrapProcName `
        -WrapperStartTimeUtc $wrapStartUtc `
        -Managed $true `
        -OutLog $outLog `
        -ErrLog $errLog
    Write-Host "[READY] $Name listeningPID=$($rec.pid) port=$Port process=$($rec.processName)"
    return @{ ok = $true; record = $rec }
}

function Invoke-Start {
    if (-not (Test-Path $RunDir)) {
        New-Item -ItemType Directory -Path $RunDir -Force | Out-Null
    }

    Write-Host '[1/5] Ensuring Docker MySQL (bishe-mysql) is healthy...'
    & "$PSScriptRoot\dev-infra.ps1" start
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] dev-infra.ps1 start failed with exit code $LASTEXITCODE."
        exit $LASTEXITCODE
    }

    $backendJar = Resolve-BackendJar
    if (-not $backendJar) {
        Write-Host "[ERROR] Backend JAR not found in $BackendDir\target\book-interpret-backend-*.jar"
        Write-Host 'Build it first in PowerShell 5.1:'
        Write-Host "  `$env:JAVA_HOME='<YOUR_JDK17_HOME>'; Set-Location backend; .\mvnw.cmd -B -ntp package -DskipTests"
        exit 1
    }

    $resolvedPython = Resolve-ExecutablePath -Candidate $PythonExe
    if (-not $resolvedPython) {
        Write-Host "[ERROR] Python executable not found: $PythonExe (override with BISHE_PYTHON_EXE or scripts\dev.local.ps1)"
        exit 1
    }

    $resolvedJava = Resolve-ExecutablePath -Candidate $JavaExe
    if (-not $resolvedJava) {
        Write-Host "[ERROR] JDK 17 java executable not found: $JavaExe (override with BISHE_JAVA_EXE or scripts\dev.local.ps1)"
        exit 1
    }
    $PythonExe = $resolvedPython
    $JavaExe = $resolvedJava

    $bindHost = if ($BindLan) { '0.0.0.0' } else { '127.0.0.1' }
    Write-Host "[INFO] Using backend JAR: $backendJar"
    Write-Host "[INFO] App bind host: $bindHost (FastAPI always bound to 127.0.0.1)"

    $records = @()
    $existingByName = @{}
    foreach ($item in (Read-PidRecords)) {
        if ($item -and $item.name) {
            $existingByName[[string]$item.name] = $item
        }
    }

    # Step 2: Start Spring Boot FIRST so Flyway migrations finish before FastAPI starts
    Write-Host '[2/5] Starting Spring Boot backend (:8080, Flyway runs first)...'
    $backendRes = Start-ManagedServiceAndWait `
        -Name 'backend' `
        -Port 8080 `
        -BindHost $bindHost `
        -FilePath $JavaExe `
        -ArgumentList @('-jar', "`"$backendJar`"") `
        -WorkingDirectory $BackendDir `
        -TempEnv @{ SERVER_ADDRESS = $bindHost } `
        -HealthUrl 'http://127.0.0.1:8080/actuator/health' `
        -TimeoutSeconds 45 `
        -ExistingByName $existingByName
    if (-not $backendRes.ok) {
        Save-PidRecords -BindHost $bindHost -Records $records
        exit 1
    }
    $records += $backendRes.record
    Save-PidRecords -BindHost $bindHost -Records $records

    # Step 3: Start FastAPI AI Engine (always loopback 127.0.0.1:8000)
    Write-Host '[3/5] Starting FastAPI AI engine (127.0.0.1:8000)...'
    $fastapiRes = Start-ManagedServiceAndWait `
        -Name 'fastapi' `
        -Port 8000 `
        -BindHost '127.0.0.1' `
        -FilePath $PythonExe `
        -ArgumentList @('-m', 'uvicorn', 'api.app:app', '--app-dir', "`"$ProbeDir`"", '--host', '127.0.0.1', '--port', '8000') `
        -WorkingDirectory $ProbeDir `
        -TempEnv $null `
        -HealthUrl 'http://127.0.0.1:8000/internal/v1/health' `
        -TimeoutSeconds 30 `
        -ExistingByName $existingByName
    if (-not $fastapiRes.ok) {
        Save-PidRecords -BindHost $bindHost -Records $records
        exit 1
    }
    $records += $fastapiRes.record
    Save-PidRecords -BindHost $bindHost -Records $records

    # Step 4: Frontends (unless -SkipFrontend)
    if (-not $SkipFrontend) {
        Write-Host '[4/5] Starting frontends (admin-web :5173, companion-app :5174)...'
        $adminRes = Start-ManagedServiceAndWait `
            -Name 'admin-web' `
            -Port 5173 `
            -BindHost $bindHost `
            -FilePath 'cmd.exe' `
            -ArgumentList @('/c', 'npm', 'run', 'dev', '--', '--host', $bindHost, '--port', '5173') `
            -WorkingDirectory $AdminWebDir `
            -TempEnv $null `
            -HealthUrl '' `
            -TimeoutSeconds 30 `
            -ExistingByName $existingByName
        if (-not $adminRes.ok) {
            Save-PidRecords -BindHost $bindHost -Records $records
            exit 1
        }
        $records += $adminRes.record
        Save-PidRecords -BindHost $bindHost -Records $records

        $companionRes = Start-ManagedServiceAndWait `
            -Name 'companion-app' `
            -Port 5174 `
            -BindHost $bindHost `
            -FilePath 'cmd.exe' `
            -ArgumentList @('/c', 'npm', 'run', 'dev:h5', '--', '--host', $bindHost, '--port', '5174') `
            -WorkingDirectory $CompanionAppDir `
            -TempEnv $null `
            -HealthUrl '' `
            -TimeoutSeconds 30 `
            -ExistingByName $existingByName
        if (-not $companionRes.ok) {
            Save-PidRecords -BindHost $bindHost -Records $records
            exit 1
        }
        $records += $companionRes.record
        Save-PidRecords -BindHost $bindHost -Records $records
    }
    else {
        Write-Host '[4/5] Frontend services skipped (-SkipFrontend).'
    }

    Write-Host '[5/5] Dev stack is ready.'
    Write-Host ''
    Write-Host 'Access URLs:'
    Write-Host '  MySQL 8.0      : 127.0.0.1:3306 (Docker bishe-mysql)'
    Write-Host '  Spring Boot    : http://127.0.0.1:8080/actuator/health'
    Write-Host '  FastAPI AI     : http://127.0.0.1:8000/internal/v1/health'
    if (-not $SkipFrontend) {
        Write-Host '  Admin Web      : http://127.0.0.1:5173'
        Write-Host '  Companion H5   : http://127.0.0.1:5174'
    }
    if ($BindLan) {
        Write-Host ''
        Write-Host 'LAN mode enabled (-BindLan): backend/frontends bound to 0.0.0.0.'
        Write-Host 'Use http://<PC-LAN-IP>:8080 in Companion App Settings (FastAPI stays 127.0.0.1).'
    }
    Write-Host ''
    Write-Host "PID file : $PidFile"
    Write-Host "Logs dir : $RunDir"
}

function Invoke-Stop {
    $records = Read-PidRecords
    if ($records.Count -eq 0) {
        Write-Host "[INFO] No PID records found at $PidFile."
    }
    else {
        foreach ($rec in $records) {
            if (-not $rec) {
                continue
            }
            $svcName = if ($rec.name) { [string]$rec.name } else { "port-$($rec.port)" }
            $isManaged = $false
            if ($null -ne $rec.managed) {
                $isManaged = [bool]$rec.managed
            }
            if (-not $isManaged) {
                Write-Host "[SKIP] $svcName (port=$($rec.port), PID=$($rec.pid)) is unmanaged; not stopping."
                continue
            }

            $stoppedAny = $false
            if ($rec.pid) {
                $targetPid = [int]$rec.pid
                $expectedName = [string]$rec.processName
                $expectedStart = [string]$rec.startTimeUtc
                $proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
                if ($proc) {
                    if (Test-ProcessMatchesIdentity -ProcessId $targetPid -ExpectedProcessName $expectedName -ExpectedStartTimeUtc $expectedStart) {
                        Write-Host "[STOP] $svcName listener PID=$targetPid ($expectedName)..."
                        & taskkill.exe /PID $targetPid /T /F 2>&1 | Out-Null
                        $stoppedAny = $true
                    }
                    else {
                        Write-Warning "[SKIP] $svcName PID=$targetPid identity mismatch (current=$($proc.ProcessName), expected=$expectedName); refusing to kill."
                    }
                }
            }

            if ($rec.wrapperPid -and ([int]$rec.wrapperPid -ne [int]$rec.pid)) {
                $wrapPid = [int]$rec.wrapperPid
                $wrapProc = Get-Process -Id $wrapPid -ErrorAction SilentlyContinue
                if ($wrapProc) {
                    $wrapName = [string]$rec.wrapperProcessName
                    $wrapStart = [string]$rec.wrapperStartTimeUtc
                    if (Test-ProcessMatchesIdentity -ProcessId $wrapPid -ExpectedProcessName $wrapName -ExpectedStartTimeUtc $wrapStart) {
                        Write-Host "[STOP] $svcName wrapper PID=$wrapPid ($wrapName)..."
                        & taskkill.exe /PID $wrapPid /T /F 2>&1 | Out-Null
                        $stoppedAny = $true
                    }
                    else {
                        Write-Warning "[SKIP] $svcName wrapper PID=$wrapPid identity mismatch (current=$($wrapProc.ProcessName), expected=$wrapName); refusing to kill."
                    }
                }
            }

            if (-not $stoppedAny) {
                Write-Host "[INFO] $svcName (PID=$($rec.pid)) is already stopped."
            }
        }
    }

    if (Test-Path $PidFile) {
        Remove-Item -Path $PidFile -Force -ErrorAction SilentlyContinue
        Write-Host "[INFO] Removed PID file: $PidFile"
    }

    Start-Sleep -Milliseconds 300

    Write-Host ''
    Write-Host 'Remaining listeners on app ports (8080, 8000, 5173, 5174):'
    $anyRemaining = $false
    foreach ($port in $AppPorts) {
        $pids = Get-PortListenerPids -Port $port
        if ($pids.Count -gt 0) {
            $anyRemaining = $true
            Write-Host "  Port $port : STILL LISTENING (PID: $($pids -join ', '))"
        }
    }
    if (-not $anyRemaining) {
        Write-Host '  None.'
    }

    Write-Host ''
    Write-Host 'Note: Docker MySQL (bishe-mysql) stays running. Stop it with: .\scripts\dev-infra.ps1 stop'

    if ($anyRemaining) {
        Write-Warning 'One or more app ports remain bound after stop.'
        exit 1
    }
}

function Invoke-Status {
    Write-Host '=== Docker MySQL (bishe-mysql) ==='
    $dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($dockerCmd) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & docker ps --filter "name=^/bishe-mysql$" --format "table {{.Names}}`t{{.Status}}"
            $dockerCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $prevEap
        }
        if ($dockerCode -ne 0) {
            Write-Warning "docker ps returned exit code $dockerCode (is Docker Desktop running?)."
        }
    }
    else {
        Write-Host 'docker command not found in PATH.'
    }

    Write-Host ''
    Write-Host '=== Port Listeners ==='
    $portLabels = @{
        3306 = 'MySQL 8.0'
        8080 = 'Spring Boot'
        8000 = 'FastAPI AI'
        5173 = 'Admin Web'
        5174 = 'Companion H5'
    }
    foreach ($port in $AllPorts) {
        $pids = Get-PortListenerPids -Port $port
        $label = $portLabels[$port]
        if ($pids.Count -gt 0) {
            Write-Host ("  {0,-5} ({1,-12}) : LISTENING (PID: {2})" -f $port, $label, ($pids -join ', '))
        }
        else {
            Write-Host ("  {0,-5} ({1,-12}) : FREE" -f $port, $label)
        }
    }

    Write-Host ''
    Write-Host '=== PID File Health ==='
    if (-not (Test-Path $PidFile)) {
        Write-Host "  Not present ($PidFile)."
    }
    else {
        $records = Read-PidRecords
        if ($records.Count -eq 0) {
            Write-Host "  Present but empty ($PidFile)."
        }
        else {
            foreach ($rec in $records) {
                if (-not $rec) {
                    continue
                }
                $procId = if ($rec.pid) { [int]$rec.pid } else { 0 }
                $svcName = if ($rec.name) { [string]$rec.name } else { "pid-$procId" }
                $ownerTag = if ($null -ne $rec.managed -and [bool]$rec.managed) { 'managed' } else { 'unmanaged' }
                $proc = if ($procId -gt 0) { Get-Process -Id $procId -ErrorAction SilentlyContinue } else { $null }
                if (-not $proc) {
                    $state = 'DEAD'
                }
                elseif (Test-ProcessMatchesIdentity -ProcessId $procId -ExpectedProcessName ([string]$rec.processName) -ExpectedStartTimeUtc ([string]$rec.startTimeUtc)) {
                    $state = 'ALIVE'
                }
                else {
                    $state = 'PID_REUSED'
                }
                Write-Host ("  {0,-14} PID={1,-7} port={2,-5} [{3}] ({4})" -f $svcName, $procId, $rec.port, $state, $ownerTag)
            }
        }
    }
}

function Invoke-AdbReverse {
    $adbExe = Resolve-AdbPath
    if (-not $adbExe) {
        Write-Host '[ERROR] adb.exe not found in BISHE_ADB_EXE (or scripts\dev.local.ps1) or PATH.'
        exit 1
    }

    Write-Host "Using ADB: $adbExe"
    $devicesOut = & $adbExe devices 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[ERROR] adb devices failed:'
        $devicesOut | ForEach-Object { Write-Host "  $_" }
        exit $LASTEXITCODE
    }

    $connected = @()
    $unauthorized = @()
    $offline = @()
    foreach ($line in $devicesOut) {
        $text = [string]$line
        if ($text -match "`tdevice$") {
            $connected += $text
        }
        elseif ($text -match "`tunauthorized$") {
            $unauthorized += $text
        }
        elseif ($text -match "`toffline$") {
            $offline += $text
        }
    }

    if ($connected.Count -eq 0) {
        Write-Host '[ERROR] No authorized Android device detected.'
        if ($unauthorized.Count -gt 0) {
            Write-Host '  Device is unauthorized: unlock the phone and accept the USB debugging prompt.'
        }
        elseif ($offline.Count -gt 0) {
            Write-Host '  Device is offline: replug USB cable or run adb reconnect.'
        }
        else {
            Write-Host '  Connect a device via USB with Developer Options -> USB debugging enabled.'
        }
        exit 1
    }

    Write-Host "Connected device(s): $($connected.Count)"
    & $adbExe reverse tcp:8080 tcp:8080
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] adb reverse failed with exit code $LASTEXITCODE."
        exit $LASTEXITCODE
    }

    Write-Host 'Active reverse mappings:'
    & $adbExe reverse --list
    Write-Host ''
    Write-Host 'Set Companion App backend URL to: http://127.0.0.1:8080'
}

switch ($Action) {
    'start' { Invoke-Start }
    'stop' { Invoke-Stop }
    'status' { Invoke-Status }
    'adb-reverse' { Invoke-AdbReverse }
}

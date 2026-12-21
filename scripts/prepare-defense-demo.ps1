# Read-only defense demo readiness pre-flight check (Windows PowerShell 5.1, pure ASCII).
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\prepare-defense-demo.ps1

$ErrorActionPreference = 'Stop'

$RepoRoot = Split-Path -Parent $PSScriptRoot
$LocalConfig = Join-Path $PSScriptRoot 'dev.local.ps1'
if (Test-Path $LocalConfig) {
    . $LocalConfig
}

$ProbeDir = Join-Path $RepoRoot 'probe_engine'
$PythonExe = if (-not [string]::IsNullOrWhiteSpace($env:BISHE_PYTHON_EXE)) { $env:BISHE_PYTHON_EXE } else { 'python' }

$Results = New-Object System.Collections.Generic.List[object]
$FailCount = 0
$WarnCount = 0
$PassCount = 0

function Add-CheckResult {
    param(
        [string]$Status,
        [string]$Category,
        [string]$Name,
        [string]$Detail
    )
    $script:Results.Add([PSCustomObject]@{
        Status   = $Status
        Category = $Category
        Name     = $Name
        Detail   = $Detail
    })
    if ($Status -eq 'PASS') {
        $script:PassCount++
    }
    elseif ($Status -eq 'WARN') {
        $script:WarnCount++
    }
    elseif ($Status -eq 'FAIL') {
        $script:FailCount++
    }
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

function Resolve-BackendJar {
    $targetDir = Join-Path $RepoRoot 'backend\target'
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

function Format-SanitizedStderr {
    param([string]$Text)
    if ([string]::IsNullOrWhiteSpace($Text)) {
        return ''
    }
    $lines = $Text -split "`r?`n" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
    if (-not $lines) {
        return ''
    }
    $pick = [string]$lines[0]
    foreach ($ln in $lines) {
        if ([string]$ln -match '^[A-Za-z_][A-Za-z0-9_.]*(Error|Exception):') {
            $pick = [string]$ln
            break
        }
    }
    $pick = $pick -replace '\S+://\S+', '[REDACTED_URL]'
    $pick = $pick -replace 'sk-[A-Za-z0-9_-]+', '[REDACTED_KEY]'
    $pick = $pick -replace '(?i)(password|passwd|token|secret|api_key)\s*[=:]\s*\S+', '$1=[REDACTED]'
    $pick = $pick.Trim()
    if ($pick.Length -gt 140) {
        $pick = $pick.Substring(0, 140) + '...'
    }
    return $pick
}

Write-Host '=== Defense Demo Readiness Pre-Flight (Read-Only) ==='
Write-Host ''

# 1. Docker MySQL (bishe-mysql)
$mysqlHealthy = $false
$dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
if (-not $dockerCmd) {
    Add-CheckResult -Status 'FAIL' -Category 'Infra' -Name 'Docker MySQL (bishe-mysql)' -Detail 'docker command not found in PATH'
}
else {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $dockerErrFile = [System.IO.Path]::GetTempFileName()
    try {
        $inspectOut = & docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' bishe-mysql 2> $dockerErrFile
        $inspectCode = $LASTEXITCODE
        $dockerErrText = ''
        if (Test-Path $dockerErrFile) {
            $dockerErrText = [System.IO.File]::ReadAllText($dockerErrFile, [System.Text.UTF8Encoding]::new($false))
        }
    }
    finally {
        $ErrorActionPreference = $prevEap
        if (Test-Path $dockerErrFile) {
            Remove-Item -Path $dockerErrFile -Force -ErrorAction SilentlyContinue
        }
    }
    $healthText = ''
    if ($inspectOut) {
        $healthText = ([string]$inspectOut).Trim()
    }
    if ($inspectCode -eq 0 -and $healthText -eq 'healthy') {
        $mysqlHealthy = $true
        Add-CheckResult -Status 'PASS' -Category 'Infra' -Name 'Docker MySQL (bishe-mysql)' -Detail 'container status: healthy'
    }
    elseif ($inspectCode -ne 0) {
        $errHint = Format-SanitizedStderr -Text $dockerErrText
        $detail = if ($errHint) { 'unavailable: ' + $errHint } else { 'container not found (run scripts\dev-infra.ps1 start)' }
        Add-CheckResult -Status 'FAIL' -Category 'Infra' -Name 'Docker MySQL (bishe-mysql)' -Detail $detail
    }
    else {
        Add-CheckResult -Status 'FAIL' -Category 'Infra' -Name 'Docker MySQL (bishe-mysql)' -Detail ('container status: ' + $healthText)
    }
}

# 2. MySQL Data, Invariants & Security Readiness (no credentials or URLs printed)
$ResolvedPythonExe = Resolve-ExecutablePath -Candidate $PythonExe
if (-not $mysqlHealthy) {
    Add-CheckResult -Status 'FAIL' -Category 'Data' -Name 'MySQL data & invariants' -Detail 'skipped because bishe-mysql is not healthy'
}
elseif (-not $ResolvedPythonExe) {
    Add-CheckResult -Status 'FAIL' -Category 'Data' -Name 'MySQL data & invariants' -Detail ('python executable not found: ' + $PythonExe + ' (override with BISHE_PYTHON_EXE or scripts\dev.local.ps1)')
}
else {
    $PythonExe = $ResolvedPythonExe
    $pyScript = @'
import json
import sys

probe_dir = sys.argv[1]
sys.path.insert(0, probe_dir)

REAL_TABLES = (
    'books',
    'book_chapters',
    'book_paragraphs',
    'compile_jobs',
    'chapter_compile_tasks',
    'interpretation_blocks',
    'critique_cards',
    'block_rewrite_diffs',
    'book_concepts',
)

NATURAL_UNIQUE_KEYS = {
    'books': ('book_id',),
    'book_chapters': ('book_id', 'chapter_no'),
    'book_paragraphs': ('book_id', 'para_id'),
    'compile_jobs': ('task_id',),
    'chapter_compile_tasks': ('task_id', 'chapter_no'),
    'interpretation_blocks': ('task_id', 'block_id'),
    'critique_cards': ('task_id', 'card_id'),
    'block_rewrite_diffs': ('task_id', 'round_no', 'block_id'),
    'book_concepts': ('task_id', 'concept'),
}

def _parse_json_list(val):
    if val is None:
        return []
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        raw = val.strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []

def main():
    eng = None
    try:
        from sqlalchemy import inspect, text
        from core.config import get_service_settings
        from core.db import build_engine

        cfg = get_service_settings()
        internal_token_configured = bool((cfg.internal_api_token or '').strip())
        allow_insecure_no_token = bool(cfg.allow_insecure_no_token)
        llm_api_key_set = bool((cfg.llm_api_key or '').strip())
        embedding_api_key_set = bool((cfg.embedding_api_key or '').strip())

        eng = build_engine(cfg.database_url)
        with eng.connect() as conn:
            existing = set(inspect(conn).get_table_names())
            counts = {}
            missing_tables = []
            duplicates_by_table = {}
            duplicate_natural_keys = 0

            for tbl in REAL_TABLES:
                if tbl in existing:
                    val = conn.execute(text('SELECT COUNT(*) FROM `' + tbl + '`')).scalar_one()
                    counts[tbl] = int(val)
                    key_cols = ', '.join('`' + c + '`' for c in NATURAL_UNIQUE_KEYS[tbl])
                    dup_sql = (
                        'SELECT COALESCE(SUM(cnt - 1), 0) FROM ('
                        'SELECT COUNT(*) AS cnt FROM `' + tbl + '` GROUP BY ' + key_cols + ' HAVING COUNT(*) > 1'
                        ') AS dup_sub'
                    )
                    dup_cnt = int(conn.execute(text(dup_sql)).scalar_one() or 0)
                    if dup_cnt > 0:
                        duplicates_by_table[tbl] = dup_cnt
                        duplicate_natural_keys += dup_cnt
                else:
                    missing_tables.append(tbl)

            per_book = []
            if 'books' in existing:
                has_tasks = 'chapter_compile_tasks' in existing
                has_concepts = 'book_concepts' in existing
                task_expr = "(SELECT COUNT(*) FROM chapter_compile_tasks t WHERE t.book_id = b.book_id AND (t.status LIKE 'COMPLETED%' OR t.status LIKE 'EVALUATED%'))" if has_tasks else '0'
                concept_expr = "(SELECT COUNT(*) FROM book_concepts bc WHERE bc.book_id = b.book_id)" if has_concepts else '0'
                rows = conn.execute(text(
                    'SELECT b.book_id, ' + task_expr + ' AS compiled_cnt, ' + concept_expr + ' AS concept_cnt FROM books b ORDER BY b.book_id'
                )).fetchall()
                for r in rows:
                    per_book.append({
                        'book_id': str(r[0]),
                        'compiled_chapters': int(r[1]),
                        'concepts': int(r[2]),
                    })

            para_set = set()
            if 'book_paragraphs' in existing:
                for pr in conn.execute(text('SELECT book_id, para_id FROM book_paragraphs')).fetchall():
                    para_set.add((str(pr[0]), str(pr[1])))

            ext_leaks = 0
            ext_total = 0
            quotes_over_100 = 0
            dangling_cited_para_ids = 0
            dangling_recall_target_para_ids = 0
            blocks_checked = 0
            if 'interpretation_blocks' in existing:
                block_rows = conn.execute(text(
                    'SELECT book_id, block_type, cited_para_ids_json, short_quotes_json, recall_links_json FROM interpretation_blocks'
                )).fetchall()
                blocks_checked = len(block_rows)
                for r in block_rows:
                    book_id = str(r[0])
                    block_type = str(r[1] or '')
                    cited = _parse_json_list(r[2])
                    quotes = _parse_json_list(r[3])
                    recalls = _parse_json_list(r[4])

                    if block_type == 'EXTERNAL_EXTENSION':
                        ext_total += 1
                        if cited or quotes:
                            ext_leaks += 1

                    for q in quotes:
                        if isinstance(q, str) and len(q) > 100:
                            quotes_over_100 += 1

                    for pid in cited:
                        if isinstance(pid, str) and (book_id, pid) not in para_set:
                            dangling_cited_para_ids += 1

                    for rl in recalls:
                        if not isinstance(rl, dict):
                            continue
                        target_pid = rl.get('target_para_id') or rl.get('targetParaId')
                        if isinstance(target_pid, str) and target_pid.strip():
                            if (book_id, target_pid) not in para_set:
                                dangling_recall_target_para_ids += 1

            non_https_urls = 0
            total_evidences = 0
            if 'critique_cards' in existing:
                card_rows = conn.execute(text('SELECT evidences_json FROM critique_cards')).fetchall()
                for r in card_rows:
                    evs = _parse_json_list(r[0])
                    for ev in evs:
                        if not isinstance(ev, dict):
                            continue
                        total_evidences += 1
                        url = str(ev.get('url') or '').strip()
                        if not url.lower().startswith('https://'):
                            non_https_urls += 1

            stale_active_jobs = 0
            if 'compile_jobs' in existing:
                stale_active_jobs = int(conn.execute(text(
                    "SELECT COUNT(*) FROM compile_jobs WHERE status IN ('QUEUED', 'RUNNING')"
                )).scalar_one() or 0)

            payload = {
                'ok': True,
                'counts': counts,
                'missing_tables': missing_tables,
                'per_book': per_book,
                'blocks_checked': blocks_checked,
                'ext_blocks_checked': ext_total,
                'ext_citation_leaks': ext_leaks,
                'quotes_over_100': quotes_over_100,
                'dangling_cited_para_ids': dangling_cited_para_ids,
                'dangling_recall_target_para_ids': dangling_recall_target_para_ids,
                'duplicate_natural_keys': duplicate_natural_keys,
                'duplicates_by_table': duplicates_by_table,
                'stale_active_jobs': stale_active_jobs,
                'evidences_checked': total_evidences,
                'non_https_urls': non_https_urls,
                'internal_token_configured': internal_token_configured,
                'allow_insecure_no_token': allow_insecure_no_token,
                'llm_api_key_set': llm_api_key_set,
                'embedding_api_key_set': embedding_api_key_set,
            }
            print(json.dumps(payload, ensure_ascii=True))
    except Exception as exc:
        print(json.dumps({'ok': False, 'error_type': type(exc).__name__}, ensure_ascii=True))
        sys.exit(2)
    finally:
        if eng is not None:
            eng.dispose()

if __name__ == '__main__':
    main()
'@

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $pyErrFile = [System.IO.Path]::GetTempFileName()
    try {
        $rawJson = $pyScript | & $PythonExe - $ProbeDir 2> $pyErrFile
        $pyExit = $LASTEXITCODE
        $pyErrText = ''
        if (Test-Path $pyErrFile) {
            $pyErrText = [System.IO.File]::ReadAllText($pyErrFile, [System.Text.UTF8Encoding]::new($false))
        }
    }
    finally {
        $ErrorActionPreference = $prevEap
        if (Test-Path $pyErrFile) {
            Remove-Item -Path $pyErrFile -Force -ErrorAction SilentlyContinue
        }
    }

    $dbReport = $null
    if ($rawJson) {
        try {
            $dbReport = ($rawJson | Out-String) | ConvertFrom-Json
        }
        catch {
            $dbReport = $null
        }
    }

    if ($pyExit -ne 0 -or $null -eq $dbReport -or -not $dbReport.ok) {
        $errKind = 'UnknownError'
        if ($dbReport -and $dbReport.error_type) {
            $errKind = [string]$dbReport.error_type
        }
        $sanitizedErr = Format-SanitizedStderr -Text $pyErrText
        $detail = 'probe failed (' + $errKind + ')'
        if ($sanitizedErr) {
            $detail = $detail + ': ' + $sanitizedErr
        }
        Add-CheckResult -Status 'FAIL' -Category 'Data' -Name 'MySQL data & invariants' -Detail $detail
    }
    else {
        $realTables = @('books', 'book_chapters', 'book_paragraphs', 'compile_jobs', 'chapter_compile_tasks', 'interpretation_blocks', 'critique_cards', 'block_rewrite_diffs', 'book_concepts')
        $countParts = @()
        $countsObj = $dbReport.counts
        foreach ($tblName in $realTables) {
            $prop = $countsObj.PSObject.Properties[$tblName]
            if ($null -ne $prop) {
                $countParts += ($tblName + '=' + [string]$prop.Value)
            }
        }
        $missingTables = @($dbReport.missing_tables)
        if ($missingTables.Count -gt 0) {
            Add-CheckResult -Status 'FAIL' -Category 'Data' -Name 'MySQL table counts' -Detail ('missing: ' + ($missingTables -join ', ') + '; ' + ($countParts -join ', '))
        }
        else {
            Add-CheckResult -Status 'PASS' -Category 'Data' -Name 'MySQL table counts' -Detail ($countParts -join ', ')
        }

        $bookItems = @($dbReport.per_book)
        if ($bookItems.Count -eq 0) {
            Add-CheckResult -Status 'WARN' -Category 'Data' -Name 'Per-book concepts' -Detail 'no books found in database'
        }
        else {
            $zeroConceptCompiled = @()
            $bookSummaryParts = @()
            foreach ($b in $bookItems) {
                $bid = [string]$b.book_id
                $compCnt = [int]$b.compiled_chapters
                $conCnt = [int]$b.concepts
                $bookSummaryParts += ($bid + ':' + $conCnt + ' (ch=' + $compCnt + ')')
                if ($compCnt -gt 0 -and $conCnt -eq 0) {
                    $zeroConceptCompiled += $bid
                }
            }
            if ($zeroConceptCompiled.Count -gt 0) {
                Add-CheckResult -Status 'WARN' -Category 'Data' -Name 'Per-book concepts' -Detail (($bookSummaryParts -join ', ') + '; 0-concept compiled: ' + ($zeroConceptCompiled -join ', '))
            }
            else {
                Add-CheckResult -Status 'PASS' -Category 'Data' -Name 'Per-book concepts' -Detail ($bookSummaryParts -join ', ')
            }
        }

        $extLeaks = [int]$dbReport.ext_citation_leaks
        $extChecked = [int]$dbReport.ext_blocks_checked
        if ($extLeaks -eq 0) {
            Add-CheckResult -Status 'PASS' -Category 'Security' -Name 'ext_citation_leaks' -Detail ('0 leaks across ' + $extChecked + ' EXTERNAL_EXTENSION block(s)')
        }
        else {
            Add-CheckResult -Status 'FAIL' -Category 'Security' -Name 'ext_citation_leaks' -Detail ([string]$extLeaks + ' leak(s) across ' + $extChecked + ' EXTERNAL_EXTENSION block(s)')
        }

        $quotesOver100 = [int]$dbReport.quotes_over_100
        $blocksChecked = [int]$dbReport.blocks_checked
        if ($quotesOver100 -eq 0) {
            Add-CheckResult -Status 'PASS' -Category 'Copyright' -Name 'quotes_over_100' -Detail ('0 quotes >100 chars across ' + $blocksChecked + ' block(s)')
        }
        else {
            Add-CheckResult -Status 'FAIL' -Category 'Copyright' -Name 'quotes_over_100' -Detail ([string]$quotesOver100 + ' quote(s) exceed 100 chars')
        }

        $danglingCited = [int]$dbReport.dangling_cited_para_ids
        $danglingRecall = [int]$dbReport.dangling_recall_target_para_ids
        if ($danglingCited -eq 0 -and $danglingRecall -eq 0) {
            Add-CheckResult -Status 'PASS' -Category 'Integrity' -Name 'dangling_para_ids' -Detail 'cited=0, recall_target=0'
        }
        else {
            Add-CheckResult -Status 'FAIL' -Category 'Integrity' -Name 'dangling_para_ids' -Detail ('cited=' + $danglingCited + ', recall_target=' + $danglingRecall)
        }

        $dupKeys = [int]$dbReport.duplicate_natural_keys
        if ($dupKeys -eq 0) {
            Add-CheckResult -Status 'PASS' -Category 'Integrity' -Name 'duplicate_natural_keys' -Detail '0 duplicates across 9 tables'
        }
        else {
            $dupParts = @()
            foreach ($prop in $dbReport.duplicates_by_table.PSObject.Properties) {
                $dupParts += ($prop.Name + '=' + [string]$prop.Value)
            }
            Add-CheckResult -Status 'FAIL' -Category 'Integrity' -Name 'duplicate_natural_keys' -Detail ([string]$dupKeys + ' dup(s): ' + ($dupParts -join ', '))
        }

        $nonHttps = [int]$dbReport.non_https_urls
        $evChecked = [int]$dbReport.evidences_checked
        if ($nonHttps -eq 0) {
            Add-CheckResult -Status 'PASS' -Category 'Security' -Name 'non_https_urls' -Detail ('0 non-HTTPS URLs across ' + $evChecked + ' evidence item(s)')
        }
        else {
            Add-CheckResult -Status 'FAIL' -Category 'Security' -Name 'non_https_urls' -Detail ([string]$nonHttps + ' non-HTTPS URL(s) across ' + $evChecked + ' evidence item(s)')
        }

        $staleJobs = [int]$dbReport.stale_active_jobs
        if ($staleJobs -eq 0) {
            Add-CheckResult -Status 'PASS' -Category 'Jobs' -Name 'stale_active_jobs' -Detail '0 jobs in QUEUED/RUNNING'
        }
        else {
            Add-CheckResult -Status 'WARN' -Category 'Jobs' -Name 'stale_active_jobs' -Detail ([string]$staleJobs + ' job(s) currently in QUEUED/RUNNING')
        }

        $tokenOk = [bool]$dbReport.internal_token_configured
        if ($tokenOk) {
            Add-CheckResult -Status 'PASS' -Category 'Security' -Name 'internal_token_configured' -Detail 'configured=True (value redacted)'
        }
        else {
            Add-CheckResult -Status 'FAIL' -Category 'Security' -Name 'internal_token_configured' -Detail 'configured=False (INTERNAL_API_TOKEN missing)'
        }

        $allowInsecure = [bool]$dbReport.allow_insecure_no_token
        if (-not $allowInsecure) {
            Add-CheckResult -Status 'PASS' -Category 'Security' -Name 'allow_insecure_no_token' -Detail 'False (auth guard enforced)'
        }
        else {
            Add-CheckResult -Status 'FAIL' -Category 'Security' -Name 'allow_insecure_no_token' -Detail 'True (auth guard disabled!)'
        }

        $llmSet = [bool]$dbReport.llm_api_key_set
        $embSet = [bool]$dbReport.embedding_api_key_set
        Add-CheckResult -Status 'INFO' -Category 'Config' -Name 'API keys (boolean only)' -Detail ('llm_api_key_set=' + $llmSet + ', embedding_api_key_set=' + $embSet)
    }
}

# 3. Built Artifacts (REQUIRED)
$backendJarPath = Resolve-BackendJar
if ($backendJarPath) {
    $item = Get-Item $backendJarPath
    $kb = [math]::Round($item.Length / 1024.0, 1)
    Add-CheckResult -Status 'PASS' -Category 'Artifact' -Name 'Backend JAR' -Detail ('backend\target\' + $item.Name + ' (' + $kb + ' KB)')
}
else {
    Add-CheckResult -Status 'FAIL' -Category 'Artifact' -Name 'Backend JAR' -Detail 'MISSING: backend\target\book-interpret-backend-*.jar'
}

$artifacts = @(
    @{ Name = 'Admin Web dist'; RelPath = 'admin-web\dist\index.html' },
    @{ Name = 'Companion H5 dist'; RelPath = 'companion-app\dist\build\h5\index.html' },
    @{ Name = 'Companion App dist'; RelPath = 'companion-app\dist\build\app\manifest.json' }
)
foreach ($art in $artifacts) {
    $fullPath = Join-Path $RepoRoot $art.RelPath
    if (Test-Path $fullPath) {
        $item = Get-Item $fullPath
        $kb = [math]::Round($item.Length / 1024.0, 1)
        Add-CheckResult -Status 'PASS' -Category 'Artifact' -Name $art.Name -Detail ($art.RelPath + ' (' + $kb + ' KB)')
    }
    else {
        Add-CheckResult -Status 'FAIL' -Category 'Artifact' -Name $art.Name -Detail ('MISSING: ' + $art.RelPath)
    }
}

# 4. Phase 4 Evaluation Report (OPTIONAL)
$evalReportRel = 'probe_engine\data\PHASE4_MASTER_EVAL_REPORT.md'
$evalReportPath = Join-Path $RepoRoot $evalReportRel
if (Test-Path $evalReportPath) {
    $item = Get-Item $evalReportPath
    $kb = [math]::Round($item.Length / 1024.0, 1)
    Add-CheckResult -Status 'PASS' -Category 'Eval' -Name 'Phase 4 master report' -Detail ($evalReportRel + ' (' + $kb + ' KB)')
}
else {
    Add-CheckResult -Status 'WARN' -Category 'Eval' -Name 'Phase 4 master report' -Detail ('not generated yet: ' + $evalReportRel)
}

# 5. Android USB Device (OPTIONAL - never fails desktop-only demo)
$adbExe = Resolve-AdbPath
if (-not $adbExe) {
    Add-CheckResult -Status 'INFO' -Category 'Device' -Name 'Android USB (adb)' -Detail 'adb.exe not found (desktop-only demo unaffected)'
}
else {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $adbOut = & $adbExe devices 2>$null
        $adbExit = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    if ($adbExit -ne 0) {
        Add-CheckResult -Status 'WARN' -Category 'Device' -Name 'Android USB (adb)' -Detail 'adb devices returned non-zero (desktop-only demo unaffected)'
    }
    else {
        $deviceIds = @()
        $unauthCount = 0
        $offlineCount = 0
        foreach ($line in $adbOut) {
            $text = [string]$line
            if ($text -match "^([^\s]+)\tdevice$") {
                $deviceIds += $Matches[1]
            }
            elseif ($text -match "\tunauthorized$") {
                $unauthCount++
            }
            elseif ($text -match "\toffline$") {
                $offlineCount++
            }
        }
        if ($deviceIds.Count -gt 0) {
            Add-CheckResult -Status 'PASS' -Category 'Device' -Name 'Android USB (adb)' -Detail ('attached: ' + ($deviceIds -join ', '))
        }
        elseif ($unauthCount -gt 0) {
            Add-CheckResult -Status 'WARN' -Category 'Device' -Name 'Android USB (adb)' -Detail 'device unauthorized (accept USB debugging prompt on phone)'
        }
        elseif ($offlineCount -gt 0) {
            Add-CheckResult -Status 'WARN' -Category 'Device' -Name 'Android USB (adb)' -Detail 'device offline (replug USB cable or run adb reconnect)'
        }
        else {
            Add-CheckResult -Status 'INFO' -Category 'Device' -Name 'Android USB (adb)' -Detail 'no USB device attached (desktop-only demo unaffected)'
        }
    }
}

# Summary Table
Write-Host ("{0,-8} {1,-10} {2,-28} {3}" -f 'STATUS', 'CATEGORY', 'CHECK', 'DETAIL')
Write-Host ("{0,-8} {1,-10} {2,-28} {3}" -f '------', '--------', '-----', '------')
foreach ($r in $Results) {
    $tag = '[' + $r.Status + ']'
    Write-Host ("{0,-8} {1,-10} {2,-28} {3}" -f $tag, $r.Category, $r.Name, $r.Detail)
}

Write-Host ''
Write-Host ("Summary: PASS={0}, WARN={1}, FAIL={2}" -f $PassCount, $WarnCount, $FailCount)

Write-Host ''
Write-Host '=== Launch Commands (Windows PowerShell 5.1) ==='
Write-Host '  Desktop (loopback 127.0.0.1):'
Write-Host '    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-stack.ps1 start'
Write-Host '  LAN phone / tablet mode (backend/frontends bind 0.0.0.0, FastAPI stays 127.0.0.1):'
Write-Host '    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-stack.ps1 start -BindLan'
Write-Host '  USB Android reverse tunnel (8080 -> PC 8080):'
Write-Host '    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-stack.ps1 adb-reverse'
Write-Host '  Check status / stop app processes:'
Write-Host '    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-stack.ps1 status'
Write-Host '    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-stack.ps1 stop'

if ($FailCount -gt 0) {
    Write-Host ''
    Write-Host 'Result: NOT READY (resolve [FAIL] items above before defense demo).'
    exit 1
}

Write-Host ''
Write-Host 'Result: READY for defense demo.'
exit 0

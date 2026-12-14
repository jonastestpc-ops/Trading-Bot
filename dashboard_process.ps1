param([ValidateSet('start', 'stop')][string]$Action)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $ProjectRoot '.streamlit\dashboard.pid'
$VenvPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$PythonCommand = Get-Command python -ErrorAction SilentlyContinue
$PythonPath = if (Test-Path -LiteralPath $VenvPython) { $VenvPython } elseif ($PythonCommand) { $PythonCommand.Source } else { $null }

function Get-ProjectServerProcess {
    if (-not (Test-Path -LiteralPath $PidFile)) { return $null }
    $StoredId = 0
    if (-not [int]::TryParse((Get-Content -LiteralPath $PidFile -Raw).Trim(), [ref]$StoredId)) { return $null }
    $Process = Get-CimInstance Win32_Process -Filter "ProcessId=$StoredId" -ErrorAction SilentlyContinue
    if (-not $Process) { return $null }
    $Command = [string]$Process.CommandLine
    $Normalized = $Command.Replace('/', '\').ToLowerInvariant()
    if ($Normalized.Contains('streamlit') -and $Normalized.Contains('src\app.py') -and $Normalized.Contains('--server.port=8501')) {
        return $Process
    }
    return $null
}

if ($Action -eq 'start') {
    if (-not $PythonPath) { throw 'Python wurde nicht gefunden. Bitte Python installieren oder das Projekt-venv wiederherstellen.' }
    if (Get-ProjectServerProcess) {
        Write-Output 'Das Dashboard läuft bereits. Öffne http://127.0.0.1:8501.'
        Start-Process 'http://127.0.0.1:8501'
        exit 0
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue

    $Listener = Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($Listener) {
        throw "Port 8501 wird bereits von Prozess $($Listener.OwningProcess) verwendet. Aus Sicherheitsgründen wurde kein Prozess beendet."
    }

    $Server = Start-Process -FilePath $PythonPath -ArgumentList @(
        '-m', 'streamlit', 'run', 'src\app.py',
        '--server.headless=true', '--server.address=127.0.0.1', '--server.port=8501'
    ) -WorkingDirectory $ProjectRoot -WindowStyle Hidden -PassThru
    Set-Content -LiteralPath $PidFile -Value $Server.Id -Encoding ascii
    Start-Sleep -Seconds 3
    $Server.Refresh()
    if ($Server.HasExited) {
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        throw 'Das Dashboard konnte nicht starten. Bitte prüfe die Python-Installation und Abhängigkeiten.'
    }
    Start-Process 'http://127.0.0.1:8501'
    Write-Output 'Dashboard gestartet: http://127.0.0.1:8501'
    exit 0
}

$Process = Get-ProjectServerProcess
if (-not $Process) {
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    Write-Output 'Kein zu diesem Projekt gehörender Dashboard-Prozess gefunden. Es wurde nichts beendet.'
    exit 0
}

Stop-Process -Id $Process.ProcessId -Force
Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
Write-Output 'Das Dashboard wurde beendet.'

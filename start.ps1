# 启动 RTDB SQLite Web 管理服务（默认后台脱离终端运行，传 -Foreground 或 --foreground 时留前台）
param(
    [switch]$Foreground,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ExtraArgs
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path $PSScriptRoot).Path
Set-Location $RepoRoot

$PythonExe = $env:SCADA_PYTHON
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    $VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (Test-Path $VenvPy) {
        $PythonExe = $VenvPy
    } else {
        $PythonExe = "python"
    }
}

$HasFg = $Foreground.IsPresent
if (-not $HasFg -and $ExtraArgs) {
    foreach ($arg in $ExtraArgs) {
        if ($arg -ieq "--foreground") {
            $HasFg = $true
            break
        }
    }
}

$CmdArgs = @("-B", "-m", "web.sqlite_server")
if ($HasFg) {
    $CmdArgs += "--foreground"
} else {
    $CmdArgs += "--daemon"
}
if ($ExtraArgs) {
    foreach ($arg in $ExtraArgs) {
        if ($arg -ine "--foreground") {
            $CmdArgs += $arg
        }
    }
}

& $PythonExe @CmdArgs
exit $LASTEXITCODE

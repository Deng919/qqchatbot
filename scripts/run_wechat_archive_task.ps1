param(
    [Parameter(Mandatory = $true)][string]$InstallDir,
    [Parameter(Mandatory = $true)][string]$Config,
    [Parameter(Mandatory = $true)][string]$Python
)

$ErrorActionPreference = 'Stop'

try {
    $installPath = (Resolve-Path -LiteralPath $InstallDir).Path
    $configPath = (Resolve-Path -LiteralPath $Config).Path
    $pythonPath = (Resolve-Path -LiteralPath $Python).Path
    $sourcePath = Join-Path $installPath 'src'
    $dependencyPath = Join-Path $installPath 'deps'
    $archiveModule = Join-Path $sourcePath 'qq_relay/wechat_native/archive.py'
    if (-not (Test-Path -LiteralPath $archiveModule -PathType Leaf)) {
        throw 'WeChat archive module is missing'
    }

    $env:PYTHONPATH = $sourcePath + [IO.Path]::PathSeparator + $dependencyPath
    $env:PYTHONUTF8 = '1'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    Set-Location -LiteralPath $installPath
    # Keep the task open so Windows receives the collector's actual exit code.
    & $pythonPath -m qq_relay.wechat_native.archive --config $configPath run
    exit $LASTEXITCODE
} catch {
    [Console]::Error.WriteLine('WeChat archive task failed to launch ({0}).', $_.Exception.GetType().Name)
    exit 1
}

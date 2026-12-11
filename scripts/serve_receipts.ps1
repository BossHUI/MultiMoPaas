param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8000,

    [string]$Prefix
)

$ErrorActionPreference = 'Stop'
$ocrProject = Split-Path -Parent $PSScriptRoot
$ocrPrefix = if ($Prefix) {
    $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Prefix)
} else {
    Join-Path $ocrProject '.conda-ocr'
}
$ocrCache = Join-Path $ocrProject '.ocr-runtime'
$ocrOriginalProfile = $env:USERPROFILE
$ocrOriginalPaddleXCache = $env:PADDLE_PDX_CACHE_HOME

New-Item -ItemType Directory -Force $ocrCache | Out-Null
Push-Location $ocrProject
try {
    $env:USERPROFILE = $ocrCache
    $env:PADDLE_PDX_CACHE_HOME = Join-Path $ocrCache 'paddlex'
    conda run -p $ocrPrefix --no-capture-output python -m uvicorn scripts.demo_app:app --host 127.0.0.1 --port $Port
    $ocrExitCode = $LASTEXITCODE
} finally {
    $env:USERPROFILE = $ocrOriginalProfile
    $env:PADDLE_PDX_CACHE_HOME = $ocrOriginalPaddleXCache
    Pop-Location
}
exit $ocrExitCode

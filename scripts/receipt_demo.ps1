param(
    [Parameter(Mandatory = $true)]
    [string]$Image,

    [Parameter(Mandatory = $true)]
    [string]$Question
)

$ErrorActionPreference = 'Stop'
$ocrProject = Split-Path -Parent $PSScriptRoot
$ocrImage = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Image)
$ocrCache = Join-Path $ocrProject '.ocr-runtime'
$ocrOriginalProfile = $env:USERPROFILE
$ocrOriginalPaddleXCache = $env:PADDLE_PDX_CACHE_HOME

New-Item -ItemType Directory -Force $ocrCache | Out-Null
Push-Location $ocrProject
try {
    $env:USERPROFILE = $ocrCache
    $env:PADDLE_PDX_CACHE_HOME = Join-Path $ocrCache 'paddlex'
    conda run -p .\.conda-ocr --no-capture-output python -m multimopaas.receipt_demo $ocrImage --question $Question
    $ocrExitCode = $LASTEXITCODE
} finally {
    $env:USERPROFILE = $ocrOriginalProfile
    $env:PADDLE_PDX_CACHE_HOME = $ocrOriginalPaddleXCache
    Pop-Location
}
exit $ocrExitCode

# StackChan-OS 统一自测入口（PowerShell 7+）
# 跑：固件 build + pytest + run_p0 --ws + smoke_start，全绿 exit 0，任一红 exit 非 0。
#
# 用法：pwsh ./test.ps1 [-SkipFirmware]
[CmdletBinding()]
param([switch]$SkipFirmware)

$ErrorActionPreference = 'Continue'
Set-Location $PSScriptRoot
$fail = 0

function Step($name, [scriptblock]$block) {
    Write-Host "`n=== $name ===" -ForegroundColor Cyan
    & $block
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[FAIL] $name (code=$LASTEXITCODE)" -ForegroundColor Red
        $script:fail = 1
    } else {
        Write-Host "[PASS] $name" -ForegroundColor Green
    }
}

$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

if (-not $SkipFirmware) {
    Step "firmware idf.py build (0 error)" {
        & (Join-Path $PSScriptRoot "flash.ps1") -BuildOnly
    }
}

Step "pytest" { & $py -m pytest -q }
Step "run_p0 --ws" { & $py tests\run_p0.py --ws }
Step "smoke_start" { & $py tests\smoke_start.py }

if ($fail -eq 0) { Write-Host "`n==> ALL GREEN" -ForegroundColor Green }
else { Write-Host "`n==> FAILED" -ForegroundColor Red }
exit $fail

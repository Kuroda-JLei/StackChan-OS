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

# 解释器选择顺序：STACKCHAN_PY > 仓库 .venv > py 启动器锁 3.12 > PATH python。
# PATH 上的 python 可能是 ESP-IDF 工具链自带的解释器（没装本项目依赖），直接用它会让
# 整条门禁因「缺 websockets」全红——那是假失败，不是代码红（2026-12-07 实测）。
$py = $env:STACKCHAN_PY
if (-not $py) {
    $venv = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
    if (Test-Path $venv) { $py = $venv }
}
if (-not $py -and (Get-Command py -ErrorAction SilentlyContinue)) {
    $probe = & py -3.12 -c "import sys;print(sys.executable)" 2>$null
    if ($LASTEXITCODE -eq 0 -and $probe) { $py = "$probe".Trim() }
}
if (-not $py) { $py = "python" }
Write-Host "解释器：$py" -ForegroundColor DarkGray

if (-not $SkipFirmware) {
    Step "firmware idf.py build (0 error)" {
        & (Join-Path $PSScriptRoot "flash.ps1") -BuildOnly
    }
}

Step "pytest" { & $py -m pytest -q }
# run_p0 的 --ws 需要一个 ws URI 作值；不传即自行拉起模拟服务（原写法传裸 --ws 会被 argparse 拒收）。
Step "run_p0 --ws" { & $py tests\run_p0.py }
Step "smoke_start" { & $py tests\smoke_start.py }

if ($fail -eq 0) {
    try {
        $tmpDir = Join-Path $PSScriptRoot ".tmp"
        if (-not (Test-Path $tmpDir)) { New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null }
        $st = (git -C $PSScriptRoot status --short | Out-String).Trim()
        $df = (git -C $PSScriptRoot diff HEAD | Out-String)
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($st + "`n" + $df)
        $sha = [System.Security.Cryptography.SHA256]::Create()
        $hash = ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '').ToLower().Substring(0, 16)
        @{
            at = (Get-Date).ToString('o')
            diffHash = $hash
            skipFirmware = [bool]$SkipFirmware
        } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $tmpDir "last_verify_pass.json") -Encoding UTF8
    } catch {}
    Write-Host "`n==> ALL GREEN" -ForegroundColor Green
}
else { Write-Host "`n==> FAILED" -ForegroundColor Red }
exit $fail

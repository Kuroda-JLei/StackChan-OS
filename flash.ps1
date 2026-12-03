# StackChan-OS 固件一键构建 + 烧录（ESP-IDF v5.5.4）
#
# 用法：
#   pwsh ./flash.ps1                # build + flash（自动探测串口）
#   pwsh ./flash.ps1 -Port COM5     # 指定串口
#   pwsh ./flash.ps1 -BuildOnly     # 只构建不烧录（验证 0 error）
#   pwsh ./flash.ps1 -Monitor       # 烧录完直接打开串口监视
[CmdletBinding()]
param(
    [string]$Port = "",
    [switch]$BuildOnly,
    [switch]$Monitor
)

$ErrorActionPreference = 'Stop'
$IdfPath = "D:\jss18\AI\StackChan\.esp\esp-idf-v5.5.4"
if (-not (Test-Path (Join-Path $IdfPath "export.ps1"))) {
    Write-Host "[flash] 找不到 ESP-IDF：$IdfPath" -ForegroundColor Red
    exit 1
}

Set-Location (Join-Path $PSScriptRoot "firmware")

# 激活 IDF 环境（export.ps1 会把 idf.py/python/cmake/ninja 全放进 PATH）
& (Join-Path $IdfPath "export.ps1")
if (-not (Get-Command idf.py -ErrorAction SilentlyContinue)) {
    Write-Host "[flash] IDF 环境激活失败" -ForegroundColor Red
    exit 1
}

Write-Host "[flash] idf.py build"
idf.py build
if ($LASTEXITCODE -ne 0) { Write-Host "[flash] build 失败 code=$LASTEXITCODE" -ForegroundColor Red; exit $LASTEXITCODE }
Write-Host "[flash] build OK" -ForegroundColor Green

if ($BuildOnly) { exit 0 }

if (-not $Port) {
    $coms = [System.IO.Ports.SerialPort]::GetPortNames() | Sort-Object
    if (-not $coms -or $coms.Count -eq 0) {
        Write-Host "[flash] 未检测到串口，插上 StackChan 再跑，或用 -Port COMx" -ForegroundColor Yellow
        exit 2
    }
    $Port = $coms[0]
}
Write-Host "[flash] 烧录到 $Port ..."
idf.py -p $Port flash
if ($LASTEXITCODE -ne 0) { Write-Host "[flash] flash 失败 code=$LASTEXITCODE" -ForegroundColor Red; exit $LASTEXITCODE }
Write-Host "[flash] 烧录完成，设备已重启" -ForegroundColor Green

if ($Monitor) {
    Write-Host "[flash] 打开监视器（Ctrl-] 退出）"
    idf.py -p $Port monitor
}

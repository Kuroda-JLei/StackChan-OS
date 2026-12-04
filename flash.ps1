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
# export.ps1 拒绝在 MSys/Mingw 变量下运行（从 Git Bash 拉起脚本时会被污染），先清掉
Remove-Item Env:MSYSTEM, Env:MSYSCON, Env:MINGW_PREFIX -ErrorAction SilentlyContinue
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
    # 自动探测：只认 ESP32-S3 USB 串口（VID_303A），或设备名含「USB 串行」；
    # 蓝牙标准串行（COM4/COM5 这类）必须过滤，否则选错口烧录必挂。
    $pnp = @(Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '\(COM[0-9]+\)' })
    $hit = $pnp | Where-Object { $_.DeviceID -match 'VID_303A' } | Select-Object -First 1
    if (-not $hit) { $hit = $pnp | Where-Object { $_.Name -match 'USB' } |
                         Where-Object { $_.Name -notmatch '蓝牙|Bluetooth' } | Select-Object -First 1 }
    if ($hit) {
        $Port = [regex]::Match($hit.Name, '\(COM[0-9]+\)').Value.TrimStart('(').TrimEnd(')')
        Write-Host "[flash] 自动探测到设备串口 $Port（$($hit.Name)）"
    } else {
        $coms = [System.IO.Ports.SerialPort]::GetPortNames() | Sort-Object
        if (-not $coms -or $coms.Count -eq 0) {
            Write-Host "[flash] 未检测到串口，插上 StackChan 再跑，或用 -Port COMx" -ForegroundColor Yellow
            exit 2
        }
        Write-Host "[flash] 未识别到 VID_303A USB 串口，候选口：$($coms -join ', ')（蓝牙口不可烧录）" -ForegroundColor Yellow
        exit 2
    }
}
Write-Host "[flash] 烧录到 $Port ..."
idf.py -p $Port flash
if ($LASTEXITCODE -ne 0) { Write-Host "[flash] flash 失败 code=$LASTEXITCODE" -ForegroundColor Red; exit $LASTEXITCODE }
Write-Host "[flash] 烧录完成，设备已重启" -ForegroundColor Green

if ($Monitor) {
    Write-Host "[flash] 打开监视器（Ctrl-] 退出）"
    idf.py -p $Port monitor
}

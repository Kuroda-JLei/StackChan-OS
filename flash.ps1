# StackChan-OS 固件一键构建 + 烧录（ESP-IDF）
#
# 用法：
#   pwsh ./flash.ps1                # build + flash（自动探测串口）
#   pwsh ./flash.ps1 -Port COM5     # 指定串口
#   pwsh ./flash.ps1 -BuildOnly     # 只构建不烧录（验证 0 error）
#   pwsh ./flash.ps1 -Monitor       # 烧录完直接打开串口监视
#   pwsh ./flash.ps1 -IdfPath C:\esp-idf -IdfToolsPath C:\Espressif
#                                                  # 指定 IDF 根目录与工具路径
#                                                  # 不传 -IdfToolsPath 时自动探测 C:\Espressif / D:\Espressif
#   pwsh ./flash.ps1 -BuildOnly -BuildDir D:\repo\.tmp\fw-build-v54 -Sdkconfig D:\repo\.tmp\sdkconfig.v54
#                                                  # 独立构建目录，不碰 firmware/build/
#                                                  # 必须绝对路径：脚本先 Set-Location firmware，
#                                                  # 相对路径会落到未被 gitignore 的 firmware/.tmp
[CmdletBinding()]
param(
    [string]$Port = "",
    [switch]$BuildOnly,
    [switch]$Monitor,
    [string]$IdfPath = "",
    [string]$IdfToolsPath = "",
    [string]$BuildDir = "",
    [string]$Sdkconfig = "",
    [switch]$DryRun,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
# export.ps1 拒绝在 MSys/Mingw 变量下运行（从 Git Bash 拉起脚本时会被污染），先清掉
Remove-Item Env:MSYSTEM, Env:MSYSCON, Env:MINGW_PREFIX -ErrorAction SilentlyContinue
# IDF 工具路径（决定 python venv 位置）：显式指定优先，否则探测本机常见安装位置。
# 不探测的话 export.ps1 会用默认的 ~/.espressif，找不到工具链整条构建就失败。
if ($IdfToolsPath) {
    $env:IDF_TOOLS_PATH = $IdfToolsPath
} elseif (-not $env:IDF_TOOLS_PATH) {
    foreach ($toolsDir in @("C:\Espressif", "D:\Espressif")) {
        if (Test-Path $toolsDir) { $env:IDF_TOOLS_PATH = $toolsDir; break }
    }
}

if (-not $IdfPath) {
    # 候选顺序：环境变量 > 历史默认路径 > 本机常见安装位置
    $candidates = @()
    if ($env:STACKCHAN_IDF_PATH) { $candidates += $env:STACKCHAN_IDF_PATH }
    $candidates += @(
        "D:\jss18\AI\StackChan\.esp\esp-idf-v5.5.4",
        "C:\esp-idf",
        "D:\esp-idf\v5.4.1"
    )
    foreach ($cand in $candidates) {
        if (Test-Path (Join-Path $cand "export.ps1")) { $IdfPath = $cand; break }
    }
    if (-not $IdfPath) {
        Write-Host "[flash] 找不到 ESP-IDF（已尝试：$($candidates -join ', ')）" -ForegroundColor Red
        exit 1
    }
}
if (-not (Test-Path (Join-Path $IdfPath "export.ps1"))) {
    Write-Host "[flash] 找不到 ESP-IDF：$IdfPath" -ForegroundColor Red
    exit 1
}
Write-Host "[flash] 使用 ESP-IDF：$IdfPath"

Set-Location (Join-Path $PSScriptRoot "firmware")

# 激活 IDF 环境（export.ps1 会把 idf.py/python/cmake/ninja 全放进 PATH）
& (Join-Path $IdfPath "export.ps1")
if (-not (Get-Command idf.py -ErrorAction SilentlyContinue)) {
    Write-Host "[flash] IDF 环境激活失败" -ForegroundColor Red
    exit 1
}

Write-Host "[flash] idf.py build"
$idfArgs = @()
if ($BuildDir) { $idfArgs += @("-B", $BuildDir) }
if ($Sdkconfig) { $idfArgs += @("-D", "SDKCONFIG=$Sdkconfig") }
$idfArgs += "build"
idf.py @idfArgs
if ($LASTEXITCODE -ne 0) { Write-Host "[flash] build 失败 code=$LASTEXITCODE" -ForegroundColor Red; exit $LASTEXITCODE }
Write-Host "[flash] build OK" -ForegroundColor Green

# 独立构建目录会把 firmware/dependencies.lock 里的 idf 版本号改掉，构建后还原
if ($BuildDir) {
    $lockRel = "firmware/dependencies.lock"
    if (Test-Path (Join-Path $PSScriptRoot $lockRel)) {
        git -C $PSScriptRoot restore -- $lockRel
        if ($LASTEXITCODE -eq 0) { Write-Host "[flash] 已还原 $lockRel" }
    }
}

if ($BuildOnly) { exit 0 }

# --- 烧录前产物新鲜度闸门 -------------------------------------------------
# 2026-12-07 真机事故预防：不带 -BuildDir 时 idf.py flash 读 firmware/build/，
# 那里的 stackchan-os.bin 可能比源码旧十几个小时；烧进去会静默回退当天所有修复。
$binDir = if ($BuildDir) { $BuildDir } else { Join-Path $PSScriptRoot "firmware\build" }
$binPath = Join-Path $binDir "stackchan-os.bin"
if (-not (Test-Path $binPath)) {
    Write-Host "[flash] 找不到固件产物：$binPath" -ForegroundColor Red
    exit 3
}
$newestSrc = $null
foreach ($rel in @("firmware\main", "firmware\components", "firmware\CMakeLists.txt", "firmware\partitions.csv")) {
    $p = Join-Path $PSScriptRoot $rel
    if (-not (Test-Path $p)) { continue }
    $items = if ((Get-Item $p).PSIsContainer) {
        Get-ChildItem $p -Recurse -File -Include *.c, *.cpp, *.h, *.hpp, *.txt, *.csv
    } else { Get-Item $p }
    foreach ($it in $items) {
        if (-not $newestSrc -or $it.LastWriteTime -gt $newestSrc) { $newestSrc = $it.LastWriteTime }
    }
}
$binTime = (Get-Item $binPath).LastWriteTime
if ($newestSrc -and $binTime -lt $newestSrc -and -not $Force) {
    Write-Host "[flash] 拒绝烧录：固件产物比源码旧" -ForegroundColor Red
    Write-Host "        产物  $binPath  ($binTime)"
    Write-Host "        源码  最新改动 $newestSrc"
    Write-Host "        重新构建后再烧；确实要烧旧产物就加 -Force"
    exit 3
}
Write-Host "[flash] 产物新鲜度 OK（产物 $binTime >= 源码 $newestSrc）" -ForegroundColor Green
if ($DryRun) { Write-Host "[flash] -DryRun：闸门通过，未烧录"; exit 0 }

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
# 独立构建目录必须同时作用于烧录：idf.py flash 默认读 firmware/build/，只给 build 传 -B
# 会把旧构建目录里的二进制烧进设备（2026-12-07 真机烧录前发现并修正）。
$flashArgs = @()
if ($BuildDir) { $flashArgs += @("-B", $BuildDir) }
idf.py -p $Port @flashArgs flash
if ($LASTEXITCODE -ne 0) { Write-Host "[flash] flash 失败 code=$LASTEXITCODE" -ForegroundColor Red; exit $LASTEXITCODE }
Write-Host "[flash] 烧录完成，设备已重启" -ForegroundColor Green

if ($Monitor) {
    Write-Host "[flash] 打开监视器（Ctrl-] 退出）"
    idf.py -p $Port monitor
}

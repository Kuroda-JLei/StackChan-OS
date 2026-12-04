# StackChan-OS 本地开发/体验一键启动（PowerShell 7+）
#
# 用法：
#   pwsh ./start.ps1                  # 真机模式：串口 COM 自动探测或传参指定
#   pwsh ./start.ps1 -Port COM5       # 真机模式，显式串口
#   pwsh ./start.ps1 -Sim             # 模拟器模式：无真机也能跑通全流程（演示/回归）
#
# 真机流程：起后台（连串口）→ 起 Web 静态服务 → 打开浏览器 http://127.0.0.1:8080
# 模拟器流程：tests/dev_up.py 一条拉起 模拟器+后台+网页，端口 8799/8766/8765/8080
#
# Ctrl-C 或关窗即收尾，不留僵尸进程。
[CmdletBinding()]
param(
    [switch]$Sim,
    [string]$Port = ""
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

# 选一个装了依赖的解释器；没有就在本地建 .venv 并装齐（第一次跑慢一点，之后秒起）。
function Resolve-Python {
    $venv = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
    if (Test-Path $venv) { return $venv }
    foreach ($c in @("py", "python")) {
        try {
            $exe = (Get-Command $c -ErrorAction Stop).Source
            & $c -c "import fastapi, uvicorn, websockets, serial" 2>$null
            if ($LASTEXITCODE -eq 0) { return $exe }
        } catch {}
    }
    Write-Host "[start] 未找到带 fastapi/uvicorn/websockets/pyserial 的 Python，正在创建 .venv ..."
    $base = (Get-Command "py" -ErrorAction SilentlyContinue)?.Source ?? (Get-Command "python" -ErrorAction Stop).Source
    & $base -m venv .venv
    & $venv -m pip install --upgrade pip | Out-Null
    & $venv -m pip install -r backend\requirements.txt
    return $venv
}

$python = Resolve-Python
Write-Host "[start] python = $python"

if ($Sim) {
    Write-Host "[start] 模拟器模式：一键拉起 模拟器 + 后台 + 网页"
    Write-Host "[start] 浏览器访问  http://127.0.0.1:8080  （后台 ws://127.0.0.1:8765/ws）"
    & $python tests\dev_up.py --python $python
    exit $LASTEXITCODE
}

# ---- 真机模式 ----
$link = $env:STACKCHAN_LINK
if (-not $link) {
    if ($Port) { $link = "serial:$Port" }
    else {
        $pnp = @(Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '\(COM[0-9]+\)' })
        $hit = $pnp | Where-Object { $_.DeviceID -match 'VID_303A' } | Select-Object -First 1
        if (-not $hit) {
            $hit = $pnp | Where-Object { $_.Name -match 'USB' } |
                       Where-Object { $_.Name -notmatch '蓝牙|Bluetooth' } | Select-Object -First 1
        }
        if ($hit) {
            $com = [regex]::Match($hit.Name, '\(COM[0-9]+\)').Value.TrimStart('(').TrimEnd(')')
            $link = "serial:$com"
            Write-Host "[start] 设备串口 $com（$($hit.Name)）"
        } else {
            Write-Host "[start] 未检测到 VID_303A USB 串口，也没有 -Sim；插上 StackChan 或改用 -Sim" -ForegroundColor Yellow
            exit 2
        }
    }
}
Write-Host "[start] 设备链路 $link   （改串口: `$env:STACKCHAN_LINK 或 -Port COMx）"

$env:STACKCHAN_LINK = $link
# 0.0.0.0：局域网设备（iPhone 连本机热点 G16PRO-WIN）也能访问后台与网页
$env:STACKCHAN_HOST = "0.0.0.0"
$env:STACKCHAN_PORT = "8765"

$lanIP = ""
try {
    $lanIP = (Get-NetIPAddress -AddressFamily IPv4 |
        Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
        Sort-Object -Property InterfaceMetric | Select-Object -First 1).IPAddress
} catch {}
$shown = if ($lanIP) { $lanIP } else { "127.0.0.1" }

$backend = Start-Process -NoNewWindow -PassThru -FilePath $python `
    -ArgumentList "-m","uvicorn","app:app","--host","0.0.0.0","--port","8765" `
    -WorkingDirectory (Join-Path $PSScriptRoot "backend")

$web = Start-Process -NoNewWindow -PassThru -FilePath $python `
    -ArgumentList "-m","http.server","8080","--bind","0.0.0.0" `
    -WorkingDirectory (Join-Path $PSScriptRoot "web")

Write-Host "[start] 后台 pid=$($backend.Id)  ws://${shown}:8765/ws"
Write-Host "[start] 网页 pid=$($web.Id)     http://${shown}:8080"
if ($lanIP) { Write-Host "[start] 手机访问  http://${shown}:8080  （同一热点/Wi-Fi 网段）" -ForegroundColor Cyan }
Start-Sleep -Seconds 2
try { Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:8765/healthz" -TimeoutSec 3 | Out-Null } catch {}
Start-Process "http://127.0.0.1:8080"

Write-Host "[start] 已打开浏览器；Ctrl-C 结束并收尾" -ForegroundColor Green
try {
    while ($true) {
        if ($backend.HasExited) { Write-Host "[start] 后台已退出 code=$($backend.ExitCode)"; break }
        if ($web.HasExited)     { Write-Host "[start] 网页已退出 code=$($web.ExitCode)";     break }
        Start-Sleep -Seconds 1
    }
} finally {
    foreach ($p in @($backend, $web)) { if ($p -and -not $p.HasExited) { $p.Kill() } }
}

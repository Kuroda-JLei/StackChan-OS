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
        $coms = [System.IO.Ports.SerialPort]::GetPortNames() | Sort-Object
        if (-not $coms -or $coms.Count -eq 0) {
            Write-Host "[start] 未检测到串口设备，也没有 -Sim；插上 StackChan 或改用 -Sim" -ForegroundColor Yellow
            exit 2
        }
        $link = "serial:$($coms[0])"
    }
}
Write-Host "[start] 设备链路 $link   （改串口: `$env:STACKCHAN_LINK 或 -Port COMx）"

$env:STACKCHAN_LINK = $link
$env:STACKCHAN_HOST = "127.0.0.1"
$env:STACKCHAN_PORT = "8765"

$backend = Start-Process -NoNewWindow -PassThru -FilePath $python `
    -ArgumentList "-m","uvicorn","app:app","--host","127.0.0.1","--port","8765" `
    -WorkingDirectory (Join-Path $PSScriptRoot "backend")

$web = Start-Process -NoNewWindow -PassThru -FilePath $python `
    -ArgumentList "-m","http.server","8080","--bind","127.0.0.1" `
    -WorkingDirectory (Join-Path $PSScriptRoot "web")

Write-Host "[start] 后台 pid=$($backend.Id)  ws://127.0.0.1:8765/ws"
Write-Host "[start] 网页 pid=$($web.Id)     http://127.0.0.1:8080"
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

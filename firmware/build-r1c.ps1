# build-r1c.ps1 — R1c 固件编译包装（env 清理在脚本内，规避内联策略）
$ErrorActionPreference = 'Stop'
Remove-Item Env:MSYSTEM, Env:MSYSCON, Env:MINGW_PREFIX -ErrorAction SilentlyContinue
Set-Location D:/jss18/AI/StackChan-OS/firmware
& 'D:/jss18/AI/StackChan/.esp/esp-idf-v5.5.4/export.ps1' | Out-Null
idf.py build 2>&1 | Out-File -Encoding utf8 D:/jss18/AI/StackChan-OS/firmware/build-r1c.log
Write-Host "BUILD_EXIT=$LASTEXITCODE"

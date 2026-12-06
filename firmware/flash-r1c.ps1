# flash-r1c.ps1 — R1c 烧录包装（COM3；env 清理在脚本内）
$ErrorActionPreference = 'Stop'
Remove-Item Env:MSYSTEM, Env:MSYSCON, Env:MINGW_PREFIX -ErrorAction SilentlyContinue
Set-Location D:/jss18/AI/StackChan-OS/firmware
& 'D:/jss18/AI/StackChan/.esp/esp-idf-v5.5.4/export.ps1' | Out-Null
idf.py -p COM3 flash 2>&1 | Out-File -Encoding utf8 D:/jss18/AI/StackChan-OS/firmware/flash-r1c.log
Write-Host "FLASH_EXIT=$LASTEXITCODE"

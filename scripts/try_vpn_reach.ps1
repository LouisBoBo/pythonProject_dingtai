# 验证能否到达鼎泰内网接口机（需先在「奇安信 SSLVPN / SecAccess」登录成功）
# 用法（项目根目录 PowerShell）：
#   .\scripts\try_vpn_reach.ps1
#   .\scripts\try_vpn_reach.ps1 -HostName 192.168.20.236
#   .\scripts\try_vpn_reach.ps1 -Push   # TCP 通后再试 MessagePush

param(
    [string]$HostName = "192.168.20.236",
    [int[]]$Ports = @(6685, 6680, 3389, 443, 80),
    [int]$TimeoutMs = 3000,
    [switch]$Push
)

$ErrorActionPreference = "Continue"
Write-Host "=== VPN / 内网可达性检测 ==="
Write-Host "目标主机: $HostName"
Write-Host "本机时间: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
Write-Host ""

Write-Host "-- 网卡（关注奇安信 TAP / SEC / WireGuard）--"
Get-NetAdapter | Where-Object { $_.Status -eq "Up" } | Select-Object Name, InterfaceDescription | Format-Table -AutoSize
Get-NetRoute -DestinationPrefix "$HostName/32" -ErrorAction SilentlyContinue |
    Select-Object DestinationPrefix, NextHop, InterfaceAlias | Format-Table -AutoSize

Write-Host "-- Ping（可能禁 ICMP，失败不代表 VPN 不通）--"
ping -n 2 -w 1500 $HostName

Write-Host ""
Write-Host "-- TCP 端口 --"
$anyOpen = $false
foreach ($port in $Ports) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect($HostName, $port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if ($ok -and $client.Connected) {
            Write-Host ("  {0,-5} OPEN" -f $port) -ForegroundColor Green
            $anyOpen = $true
        } else {
            Write-Host ("  {0,-5} FAIL/timeout" -f $port) -ForegroundColor Yellow
        }
    } catch {
        Write-Host ("  {0,-5} ERR {1}" -f $port, $_.Exception.Message) -ForegroundColor Red
    } finally {
        $client.Close()
    }
}

Write-Host ""
if (-not $anyOpen) {
    Write-Host "结论: 端口均不可达。" -ForegroundColor Red
    Write-Host "请先打开「奇安信网神 SSLVPN Client」(SecAccess)，用厂区账号登录，再重跑本脚本。"
    exit 1
}

Write-Host "结论: 至少有一个端口可达，VPN/内网路由基本正常。" -ForegroundColor Green

if ($Push) {
    Write-Host ""
    Write-Host "-- 调用 MessagePush 调试脚本 --"
    $py = Join-Path $PSScriptRoot "..\.dingtai_env\Scripts\python.exe"
    $script = Join-Path $PSScriptRoot "debug_msg_push.py"
    if (-not (Test-Path $py)) {
        Write-Host "找不到虚拟环境 python: $py" -ForegroundColor Red
        exit 2
    }
    & $py $script --title "钻孔报警" --content "VPN连通验证 $(Get-Date -Format 'HH:mm:ss')"
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "若要继续试推送，加 -Push："
Write-Host "  .\scripts\try_vpn_reach.ps1 -Push"

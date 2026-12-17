#Requires -Version 5.1
<#
    推送加固提交到 GitHub —— 带代理自动探测与重试
    用法：
        powershell -ExecutionPolicy Bypass -File .\push_fix.ps1
        powershell -ExecutionPolicy Bypass -File .\push_fix.ps1 -Proxy "http://127.0.0.1:7890"
        powershell -ExecutionPolicy Bypass -File .\push_fix.ps1 -Proxy ""     # 强制直连
#>
param(
    [string]$RepoPath = "$env:USERPROFILE\Desktop\lzvd",
    [string]$Proxy = "",
    [int]$Retries = 3
)

$ErrorActionPreference = 'Continue'

function Test-Port($h, $p, $ms = 2000) {
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $ok = $c.ConnectAsync($h, $p).Wait($ms)
        $c.Close()
        return $ok
    } catch { return $false }
}

Write-Host "=== 1. 探测可用代理 ===" -ForegroundColor Cyan
$candidates = @()
if ($Proxy -ne "") {
    $candidates += $Proxy
} else {
    foreach ($p in @(7890, 7897, 1080, 10809, 10808, 8889, 8080, 8118, 1087)) {
        if (Test-Port "127.0.0.1" $p) { $candidates += "http://127.0.0.1:$p" }
    }
    $candidates += ""   # 直连兜底
}

$usable = $null
foreach ($c in $candidates) {
    if ($c -eq "") {
        Write-Host "  测试直连 github.com:443 ..." -ForegroundColor Gray
        if (Test-Port "github.com" 443 5000) { $usable = ""; Write-Host "  [OK] 直连可用" -ForegroundColor Green; break }
        else { Write-Host "  [--] 直连不可用" -ForegroundColor DarkGray }
    } else {
        Write-Host "  测试代理 $c ..." -ForegroundColor Gray
        try {
            $r = Invoke-WebRequest -Uri "https://api.github.com" -Proxy $c -TimeoutSec 12 -UseBasicParsing -ErrorAction Stop
            if ($r.StatusCode -eq 200) { $usable = $c; Write-Host "  [OK] 代理可用: $c" -ForegroundColor Green; break }
        } catch { Write-Host "  [--] 不可用" -ForegroundColor DarkGray }
    }
}

if ($null -eq $usable) {
    Write-Host ""
    Write-Host "所有代理与直连均不可用，无法推送。" -ForegroundColor Red
    Write-Host "请先启动你的代理客户端（Clash / v2rayN 等），确认端口后重跑：" -ForegroundColor Yellow
    Write-Host "    powershell -ExecutionPolicy Bypass -File .\push_fix.ps1 -Proxy `"http://127.0.0.1:7890`"" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "本地改动已提交，随时可推。当前待推送提交：" -ForegroundColor Gray
    & git -C $RepoPath log --oneline origin/main..HEAD 2>$null
    exit 1
}

Write-Host ""
Write-Host "=== 2. 推送 ===" -ForegroundColor Cyan
$proxyArgs = if ($usable -eq "") { @("-c","http.proxy=","-c","https.proxy=") } else { @("-c","http.proxy=$usable","-c","https.proxy=$usable") }

for ($i = 1; $i -le $Retries; $i++) {
    Write-Host "  第 $i/$Retries 次尝试 ..." -ForegroundColor Gray
    $out = & git -C $RepoPath @proxyArgs push origin main 2>&1 | Out-String
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  [OK] 推送成功" -ForegroundColor Green
        Write-Host $out
        break
    }
    Write-Host "  失败: $($out.Trim())" -ForegroundColor Yellow
    if ($i -lt $Retries) { Start-Sleep -Seconds 3 }
}

Write-Host ""
Write-Host "=== 3. 验证远端 ===" -ForegroundColor Cyan
$fetch = & git -C $RepoPath @proxyArgs fetch origin 2>&1 | Out-String
$ahead = & git -C $RepoPath rev-list --count origin/main..HEAD 2>$null
Write-Host "  领先远端提交数: $ahead"
if ($ahead -eq "0") {
    Write-Host "  [OK] 远端已同步" -ForegroundColor Green
    & git -C $RepoPath log --oneline -3
} else {
    Write-Host "  [!!] 仍有 $ahead 个提交未推送" -ForegroundColor Red
}

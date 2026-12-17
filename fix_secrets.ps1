#Requires -Version 5.1
<#
    老张的视频下载器 —— GitHub Secret Scanning 告警处置脚本
    用法：
        powershell -ExecutionPolicy Bypass -File .\fix_secrets.ps1
        powershell -ExecutionPolicy Bypass -File .\fix_secrets.ps1 -RepoPath "D:\code\laozhang-video-downloader"
        powershell -ExecutionPolicy Bypass -File .\fix_secrets.ps1 -WhatIf   # 只检查不改动

    做的事：
      1. 定位并备份本地 MITM 根 CA（ca.key / ca.crt / leaf_*.key）
      2. 轮换：删除旧 CA，重新生成全新根 CA（旧私钥即刻作废）
      3. 从 Windows 用户根证书存储中卸载旧 CA（否则旧 CA 仍被信任）
      4. 扫描仓库全历史，确认/清除任何被跟踪的私钥文件
      5. 加固 .gitignore + 安装 pre-commit 钩子，防止再次误提交
      6. 输出需要你手动做的 GitHub 侧动作清单
#>

[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$RepoPath = "$env:USERPROFILE\Desktop\lzvd",
    [string]$CertDir  = (Join-Path $env:APPDATA "老张的视频下载器\certs"),
    [switch]$KeepOldCaBackup = $true
)

$ErrorActionPreference = 'Stop'
$script:Issues = New-Object System.Collections.Generic.List[string]
$script:Actions = New-Object System.Collections.Generic.List[string]

function Write-Step($n, $msg) {
    Write-Host ""
    Write-Host ("=" * 68) -ForegroundColor DarkGray
    Write-Host ("[{0}] {1}" -f $n, $msg) -ForegroundColor Cyan
    Write-Host ("=" * 68) -ForegroundColor DarkGray
}
function Write-Ok($m)   { Write-Host "  [OK]   $m" -ForegroundColor Green }
function Write-Warn2($m){ Write-Host "  [WARN] $m" -ForegroundColor Yellow }
function Write-Bad($m)  { Write-Host "  [!!]   $m" -ForegroundColor Red; $script:Issues.Add($m) }
function Write-Info($m) { Write-Host "  [..]   $m" -ForegroundColor Gray }

# ---------------------------------------------------------------- 0. 环境
Write-Step 0 "环境检查"

$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) { Write-Bad "未找到 git，请先安装 Git for Windows"; exit 1 }
Write-Ok ("git: " + (& git --version))

if (-not (Test-Path $RepoPath)) {
    Write-Bad "仓库路径不存在: $RepoPath"
    Write-Info "用 -RepoPath 指定你的本地仓库目录后重跑"
    exit 1
}
Write-Ok "仓库路径: $RepoPath"

if (-not (Test-Path (Join-Path $RepoPath ".git"))) {
    Write-Bad "$RepoPath 不是 git 仓库"
    exit 1
}
Write-Ok "确认是 git 仓库"

$py = Get-Command python -ErrorAction SilentlyContinue
if ($py) { Write-Ok ("python: " + (& python --version 2>&1)) }
else { Write-Warn2 "未找到 python，第 2 步将用 PowerShell 直接删除旧 CA（不影响轮换效果）" }

# ---------------------------------------------------------------- 1. 清点
Write-Step 1 "清点本地证书与密钥文件"

$found = @()
if (Test-Path $CertDir) {
    $found = Get-ChildItem $CertDir -File -Force -ErrorAction SilentlyContinue |
             Where-Object { $_.Extension -in '.key', '.crt', '.pem', '.p12', '.pfx' }
    if ($found.Count -eq 0) { Write-Info "证书目录存在但为空: $CertDir" }
    else {
        Write-Warn2 "发现 $($found.Count) 个证书/密钥文件："
        $found | ForEach-Object {
            Write-Host ("         {0,-28} {1,6} bytes  {2}" -f $_.Name, $_.Length, $_.LastWriteTime)
        }
    }
} else {
    Write-Info "证书目录不存在（尚未运行过嗅探模式）: $CertDir"
}

$caKey = Join-Path $CertDir "ca.key"
$caCrt = Join-Path $CertDir "ca.crt"
$hasCa  = (Test-Path $caKey) -and (Test-Path $caCrt)

if ($hasCa) {
    Write-Bad "存在 MITM 根 CA 私钥: $caKey"
    Write-Info "该私钥可用于签发任意域名的伪造证书 → 解密 HTTPS 流量"
    Write-Info "有效期 10 年（certs.py CA_DAYS=3650），泄露后果不可逆"
} else {
    Write-Ok "本地无根 CA 私钥，无需轮换"
}

# ---------------------------------------------------------------- 2. 轮换
Write-Step 2 "轮换根 CA（旧私钥作废）"

if (-not $hasCa) {
    Write-Ok "跳过：没有需要轮换的 CA"
} else {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $backupDir = Join-Path $CertDir ("_revoked_" + $stamp)

    if ($PSCmdlet.ShouldProcess($CertDir, "轮换根 CA")) {
        # 2a. 备份（仅供留档，备份目录本身也要保证不被提交）
        if ($KeepOldCaBackup) {
            New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
            Copy-Item (Join-Path $CertDir "*.key") $backupDir -Force -ErrorAction SilentlyContinue
            Copy-Item (Join-Path $CertDir "*.crt") $backupDir -Force -ErrorAction SilentlyContinue
            Write-Ok "旧证书已备份到: $backupDir"
            Write-Info "备份目录内含已作废私钥，确认无需要后请手动删除整个 _revoked_* 目录"
        }

        # 2b. 卸载旧 CA（必须做，否则旧 CA 仍在信任存储里）
        Write-Info "从 Windows 用户根证书存储卸载旧 CA ..."
        $thumb = $null
        try {
            $cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($caCrt)
            $thumb = $cert.Thumbprint
            Write-Info "旧 CA 指纹: $thumb"
            Write-Info ("旧 CA 主体: " + $cert.Subject)
        } catch {
            Write-Warn2 "读取旧 CA 证书失败: $($_.Exception.Message)"
        }
        if ($thumb) {
            $store = New-Object System.Security.Cryptography.X509Certificates.X509Store("Root", "CurrentUser")
            $store.Open("ReadWrite")
            $hit = $store.Certificates | Where-Object { $_.Thumbprint -eq $thumb }
            if ($hit) {
                $hit | ForEach-Object { $store.Remove($_) }
                Write-Ok "已从 CurrentUser\Root 卸载旧 CA"
            } else {
                Write-Info "旧 CA 不在 CurrentUser\Root 中（可能未安装或已卸载）"
            }
            $store.Close()
        }

        # 2c. 删除旧私钥与所有 leaf 证书（leaf 由旧 CA 签发，一并作废）
        Get-ChildItem $CertDir -File -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Extension -in '.key', '.crt' } |
            ForEach-Object {
                Remove-Item $_.FullName -Force
                Write-Ok "已删除: $($_.Name)"
            }

        # 2d. 重新生成全新根 CA
        Write-Info "生成全新根 CA ..."
        $regen = $false
        if ($py) {
            Push-Location $RepoPath
            try {
                $out = & python -c "from vgrab import certs; c,k = certs.ensure_ca(force=True); print(c); print(k)" 2>&1
                if ($LASTEXITCODE -eq 0) {
                    Write-Ok "新 CA 已生成"
                    $out | ForEach-Object { Write-Info ("  " + $_) }
                    $regen = $true
                } else {
                    Write-Warn2 "python 生成失败: $out"
                }
            } catch {
                Write-Warn2 "python 生成异常: $($_.Exception.Message)"
            } finally { Pop-Location }
        }
        if (-not $regen) {
            Write-Warn2 "改用 PowerShell 直接生成新 CA ..."
            try {
                $rsa = [System.Security.Cryptography.RSA]::Create(2048)
                $req = New-Object System.Security.Cryptography.X509Certificates.CertificateRequest(
                    "CN=老张的视频下载器 Root CA, O=老张的视频下载器, C=CN",
                    $rsa,
                    [System.Security.Cryptography.HashAlgorithmName]::SHA256,
                    [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
                $req.CertificateExtensions.Add(
                    (New-Object System.Security.Cryptography.X509Certificates.X509BasicConstraintsExtension($true, $true, 0, $true)))
                $req.CertificateExtensions.Add(
                    (New-Object System.Security.Cryptography.X509Certificates.X509KeyUsageExtension(
                        [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::KeyCertSign -bor
                        [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::CrlSign -bor
                        [System.Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature, $true)))
                $notBefore = (Get-Date).AddDays(-1)
                $notAfter  = (Get-Date).AddDays(3650)
                $newCert = $req.CreateSelfSigned($notBefore, $notAfter)

                $pemCert = "-----BEGIN CERTIFICATE-----`n" +
                    [Convert]::ToBase64String($newCert.RawData, 'InsertLineBreaks') +
                    "`n-----END CERTIFICATE-----`n"
                $pemKey = $rsa.ExportRSAPrivateKeyPem()

                [IO.File]::WriteAllText($caCrt, $pemCert, (New-Object System.Text.UTF8Encoding($false)))
                [IO.File]::WriteAllText($caKey, $pemKey,  (New-Object System.Text.UTF8Encoding($false)))
                Write-Ok "新 CA 已生成（PowerShell 路径）"
                Write-Info ("新 CA 指纹: " + $newCert.Thumbprint)
            } catch {
                Write-Bad "生成新 CA 失败: $($_.Exception.Message)"
                Write-Info "手动执行: cd $RepoPath; python -c `"from vgrab import certs; certs.ensure_ca(force=True)`""
            }
        }

        # 2e. 权限收紧
        foreach ($f in @($caKey, $caCrt)) {
            if (Test-Path $f) {
                try {
                    $acl = Get-Acl $f
                    $acl.SetAccessRuleProtection($true, $false)
                    $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
                        "$env:USERDOMAIN\$env:USERNAME", "FullControl", "Allow")
                    $acl.AddAccessRule($rule)
                    Set-Acl $f $acl
                    Write-Ok "已收紧权限: $(Split-Path $f -Leaf) （仅当前用户可读）"
                } catch { Write-Warn2 "设置权限失败 $f : $($_.Exception.Message)" }
            }
        }
    }
}

# ---------------------------------------------------------------- 3. 仓库扫描
Write-Step 3 "扫描仓库全历史中的密钥泄露"

Push-Location $RepoPath
try {
    $tracked = & git ls-files
    $badTracked = $tracked | Where-Object { $_ -match '\.(key|pem|crt|p12|pfx|cer|jks)$' -or $_ -match '(^|/)certs/' }
    if ($badTracked) {
        Write-Bad "以下密钥类文件正被 git 跟踪："
        $badTracked | ForEach-Object { Write-Host "         $_" -ForegroundColor Red }
        if ($PSCmdlet.ShouldProcess($RepoPath, "从索引移除密钥文件")) {
            $badTracked | ForEach-Object { & git rm --cached --ignore-unmatch $_ | Out-Null }
            Write-Ok "已从索引移除（工作区文件保留）"
            $script:Actions.Add("执行 git commit -m 'chore: remove tracked key files' 并 push")
        }
    } else {
        Write-Ok "当前无密钥类文件被跟踪"
    }

    # 全历史对象扫描
    Write-Info "扫描全部 git 对象中的 PRIVATE KEY 标记 ..."
    $objDump = & git cat-file --batch-all-objects --batch 2>$null
    $hit = $objDump | Select-String -Pattern 'BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY' -SimpleMatch:$false
    if ($hit) {
        Write-Bad "git 历史对象中发现私钥材料（$($hit.Count) 处）"
        Write-Info "需要重写历史，见下方『历史清理』说明"
        $script:Actions.Add("重写 git 历史清除私钥（git filter-repo 或 BFG），然后 force push")
    } else {
        Write-Ok "git 全历史对象中未发现 PRIVATE KEY"
    }

    # 常见凭据模式
    Write-Info "扫描常见凭据模式 ..."
    $patterns = @(
        'ghp_[A-Za-z0-9]{36}', 'gho_[A-Za-z0-9]{36}', 'github_pat_[A-Za-z0-9_]{22,}',
        'sk-[A-Za-z0-9]{20,}', 'AKIA[0-9A-Z]{16}', 'AIza[0-9A-Za-z_\-]{35}',
        'xox[baprs]-[A-Za-z0-9\-]{10,}', '-----BEGIN [A-Z ]*PRIVATE KEY-----'
    )
    $credHit = @()
    foreach ($p in $patterns) {
        $m = $objDump | Select-String -Pattern $p
        if ($m) { $credHit += $m }
    }
    if ($credHit) {
        Write-Bad "发现 $($credHit.Count) 处疑似凭据"
        $credHit | Select-Object -First 5 | ForEach-Object {
            Write-Host ("         " + $_.Line.Substring(0, [Math]::Min(100, $_.Line.Length))) -ForegroundColor Red
        }
        $script:Actions.Add("逐条确认上述凭据并到对应平台吊销")
    } else {
        Write-Ok "未发现硬编码凭据"
    }

    # 提交历史里出现过的所有路径
    Write-Info "检查历史中出现过的密钥类路径 ..."
    $histPaths = & git log --all --pretty=format: --name-only --diff-filter=A |
                 Where-Object { $_ -ne '' } | Sort-Object -Unique
    $histBad = $histPaths | Where-Object { $_ -match '\.(key|pem|crt|p12|pfx)$' -or $_ -match '(^|/)certs/' }
    if ($histBad) {
        Write-Bad "历史提交中出现过密钥类路径："
        $histBad | ForEach-Object { Write-Host "         $_" -ForegroundColor Red }
        $script:Actions.Add("用 git filter-repo 从历史中彻底删除上述路径")
    } else {
        Write-Ok "历史提交中未出现密钥类路径"
    }
} finally { Pop-Location }

# ---------------------------------------------------------------- 4. 加固
Write-Step 4 "加固 .gitignore 与 pre-commit 钩子"

$giPath = Join-Path $RepoPath ".gitignore"
$needRules = @(
    '# ---- 密钥与证书（强制忽略）----'
    '*.key', '*.pem', '*.crt', '*.cer', '*.p12', '*.pfx', '*.jks', '*.keystore'
    'certs/', '_revoked_*/'
    '.env', '.env.*', '*.env'
    'secrets/', 'secret.json', 'credentials.json'
    '*.token', 'token.txt'
    'id_rsa', 'id_rsa.*', 'id_ed25519', 'id_ed25519.*'
    '*.ppk', '*.ovpn'
)
if ($PSCmdlet.ShouldProcess($giPath, "追加密钥忽略规则")) {
    $cur = if (Test-Path $giPath) { Get-Content $giPath -Raw -Encoding UTF8 } else { "" }
    $missing = @()
    foreach ($r in $needRules) {
        if ($r.StartsWith('#')) { continue }
        $esc = [regex]::Escape($r)
        if ($cur -notmatch "(?m)^\s*$esc\s*$") { $missing += $r }
    }
    if ($missing.Count -gt 0) {
        $add = "`n# ---- 密钥与证书（强制忽略，追加于 $(Get-Date -Format 'yyyy-MM-dd')）----`n" +
               (($missing | ForEach-Object { $_ }) -join "`n") + "`n"
        Add-Content -Path $giPath -Value $add -Encoding UTF8
        Write-Ok "已追加 $($missing.Count) 条忽略规则: $($missing -join ', ')"
    } else {
        Write-Ok ".gitignore 规则已完整，无需追加"
    }
}

# pre-commit 钩子：拦截密钥文件与私钥内容
$hookDir = Join-Path $RepoPath ".git\hooks"
$hookPath = Join-Path $hookDir "pre-commit"
$hookBody = @'
#!/bin/sh
# 拦截密钥文件与私钥内容进入提交
STAGED=$(git diff --cached --name-only --diff-filter=ACM)
if [ -z "$STAGED" ]; then exit 0; fi

BLOCKED=""
for f in $STAGED; do
  case "$f" in
    *.key|*.pem|*.crt|*.cer|*.p12|*.pfx|*.jks|*.keystore|*.ppk|*.ovpn|*id_rsa*|*id_ed25519*|*.env|*.env.*|*certs/*|*secrets/*)
      BLOCKED="$BLOCKED $f" ;;
  esac
done

if [ -n "$BLOCKED" ]; then
  echo "=============================================================="
  echo "  [pre-commit] 拒绝提交：检测到密钥/证书类文件"
  echo "  $BLOCKED"
  echo "  如确需提交，请先确认已吊销该密钥，或用 git commit --no-verify 强制提交"
  echo "=============================================================="
  exit 1
fi

# 内容扫描：私钥标记
for f in $STAGED; do
  if [ -f "$f" ]; then
    if grep -qE -- "-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----" "$f" 2>/dev/null; then
      echo "=============================================================="
      echo "  [pre-commit] 拒绝提交：$f 内含私钥材料"
      echo "=============================================================="
      exit 1
    fi
  fi
done
exit 0
'@

if ($PSCmdlet.ShouldProcess($hookPath, "安装 pre-commit 钩子")) {
    if (-not (Test-Path $hookDir)) { New-Item -ItemType Directory -Path $hookDir -Force | Out-Null }
    [IO.File]::WriteAllText($hookPath, $hookBody, (New-Object System.Text.UTF8Encoding($false)))
    Write-Ok "pre-commit 钩子已安装: $hookPath"
    Write-Info "拦截：*.key/*.pem/*.crt/*.p12/*.pfx/.env/certs/ 以及文件内的 PRIVATE KEY 标记"
}

# ---------------------------------------------------------------- 5. 验证
Write-Step 5 "验证"

Push-Location $RepoPath
try {
    $verify = & git status --porcelain
    if ($verify) {
        Write-Info "工作区有未提交改动："
        $verify | ForEach-Object { Write-Host "         $_" }
    } else {
        Write-Ok "工作区干净"
    }

    $stillTracked = & git ls-files | Where-Object { $_ -match '\.(key|pem|crt|p12|pfx)$' }
    if ($stillTracked) { Write-Bad "仍有密钥文件被跟踪: $($stillTracked -join ', ')" }
    else { Write-Ok "确认：无密钥文件被跟踪" }

    $ign = & git check-ignore -v "ca.key" "certs/ca.key" ".env" 2>$null
    if ($ign) { Write-Ok "忽略规则生效"; $ign | ForEach-Object { Write-Info ("  " + $_) } }
    else { Write-Warn2 "忽略规则未命中（可能文件不存在，属正常）" }
} finally { Pop-Location }

# ---------------------------------------------------------------- 6. 清单
Write-Step 6 "需要你手动完成的 GitHub 侧动作"

$manual = @(
    "1. 打开 https://github.com/555ddd-pixel/laozhang-video-downloader/security/secret-scanning"
    "   确认告警类型（PEM private key / 其他）与命中文件、提交 SHA"
    ""
    "2. 若告警指向某个具体提交："
    "   - 该私钥已公开 → 视为已泄露，必须轮换（本脚本第 2 步已完成本地轮换）"
    "   - 若私钥是 CA：旧 CA 已作废，但任何拿到旧 ca.key 的人仍可用它签发被信任的证书"
    "     → 必须确保所有曾信任该 CA 的设备都已卸载旧 CA（本脚本已卸载本机）"
    ""
    "3. 若历史中确实存在私钥文件，重写历史："
    "   pip install git-filter-repo"
    "   git filter-repo --path-glob '*.key' --path-glob '*.pem' --path-glob 'certs/*' --invert-paths"
    "   git push --force --all"
    "   git push --force --tags"
    "   （重写后所有协作者需重新 clone）"
    ""
    "4. 在 GitHub 上关闭该告警："
    "   Security → Secret scanning → 对应告警 → 'Close as' → 'Revoked'（已轮换）"
    "   或 'False positive'（确认是误报，例如测试用固定密钥）"
    ""
    "5. 检查是否曾把 ca.key 贴到 issue / PR / README / 截图 / 聊天记录"
    "   若有，同样视为已泄露，需再次轮换"
    ""
    "6. 开启推送保护，防止再次误提交："
    "   Settings → Code security → Push protection → Enable"
    ""
    "7. 检查 GitHub 账号侧凭据："
    "   Settings → Developer settings → Personal access tokens → 吊销不再使用的 token"
    "   Settings → Sessions → 检查异常登录"
)

$manual | ForEach-Object { Write-Host $_ }

# ---------------------------------------------------------------- 汇总
Write-Host ""
Write-Host ("=" * 68) -ForegroundColor DarkGray
if ($script:Issues.Count -eq 0) {
    Write-Host "  处置完成：未发现残留问题" -ForegroundColor Green
} else {
    Write-Host ("  处置完成，仍有 {0} 项需处理：" -f $script:Issues.Count) -ForegroundColor Yellow
    $script:Issues | ForEach-Object { Write-Host ("    - " + $_) -ForegroundColor Yellow }
}
if ($script:Actions.Count -gt 0) {
    Write-Host ""
    Write-Host "  后续动作：" -ForegroundColor Cyan
    $script:Actions | ForEach-Object { Write-Host ("    * " + $_) }
}
Write-Host ("=" * 68) -ForegroundColor DarkGray
Write-Host ""
Write-Host "提示：本脚本可重复运行，幂等。" -ForegroundColor Gray

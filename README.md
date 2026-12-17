# 老张的视频下载器 — 网页 / 微信小程序视频一键转 MP4

给一个链接，自动找出页面里的视频源，下载并转成标准 MP4（H.264/AAC，faststart）。

## 快速开始

```powershell
# 图形界面
python vgrab.py

# 命令行
python vgrab.py "https://example.com/video-page"
python vgrab.py "https://example.com/a.m3u8" -o D:\out -n 我的视频
python vgrab.py "https://example.com/page" --probe        # 只探测不下载
python vgrab.py "https://example.com/page" --all          # 下载全部候选
python vgrab.py "https://mp.weixin.qq.com/s/xxxx" --ua wechat

# 自动嗅探：起本地代理，微信/浏览器走这个代理，视频自动抓取转码
python vgrab.py --sniff --port 8888
```

## 支持的输入

| 类型 | 说明 |
|---|---|
| 网页地址 | 自动解析 `<video>`、`<source>`、`og:video`、内嵌 JSON、CSS 背景、iframe |
| 直链 | `.mp4` / `.webm` / `.flv` / `.mov` 等，直接下载 |
| HLS | `.m3u8`，自动选最高码率变体，并发下载分片，支持 AES-128 解密 |
| 微信小程序 | 小程序页面 / 公众号文章，自动用微信 UA 并扫描 `videoUrl`、`playUrl` 等字段 |
| 本地文件 | 传本地路径也能转码（见下） |

## 微信小程序视频怎么抓

小程序视频有四种来源，本工具全部覆盖：

1. **自动嗅探（推荐，最省事）** —— 见下一节，开代理后在小程序里点播放即可。
2. **小程序页面链接**（`servicewechat.com` / `wxaurl.cn` / 公众号文章）
   —— 直接粘贴链接，工具会用微信内置浏览器 UA 抓取并提取视频地址。
3. **抓包得到的视频直链**（Charles / Fiddler / mitmproxy 抓到的 `mp4` 或 `m3u8` 地址）
   —— 直接粘贴直链即可，配合 `--cookie` 可带登录态。
4. **小程序本地缓存**（`%APPDATA%\Tencent\xwechat\...` 或手机 `/sdcard/Android/data/com.tencent.mm/...`）
   —— 找到缓存文件后直接拖进工具转码。

需要登录的页面，在「高级选项」里填 Cookie。

## 自动嗅探模式（代理抓包）

工具内置一个本地 HTTP/HTTPS 代理，能解开 HTTPS 流量、识别媒体请求、自动入队下载并转 MP4。
全程不用手动复制链接。

### 使用步骤

1. 启动嗅探：
   - GUI：点「▶ 启动嗅探代理」，端口默认 `8888`
   - CLI：`python vgrab.py --sniff --port 8888`
2. 根 CA 安装（**启动时自动完成**）：
   - 程序启动时会自动检测根 CA 是否已受信任，未安装则自动安装，无需手动操作
   - 已安装则直接跳过，不会重复安装
   - 也可手动点「安装根 CA」或执行 `certutil -addstore -user Root "%APPDATA%\老张的视频下载器\certs\ca.crt"`
   - 手机抓包时，把 `ca.crt` 传到手机并安装为受信任证书
3. 把微信 / 浏览器 / 手机 WiFi 的代理设为 `127.0.0.1:8888`（手机用电脑局域网 IP）
4. 在小程序里点播放视频 —— 工具自动嗅探、下载、转码，日志里会打印进度
5. 抓完点「■ 停止嗅探代理」，或 CLI 按 Ctrl+C

### 嗅探原理

- HTTP 请求直接转发并解析
- HTTPS 走 CONNECT 隧道，用动态签发的站点证书做中间人解密
- 按 `Content-Type`（`video/*`、`application/vnd.apple.mpegurl`）和 URL 后缀
  （`.mp4` `.m3u8` `.ts` `.flv` `.webm` `.mov`）识别媒体
- 识别到的 URL 自动入队、去重、下载、转 MP4，输出到「保存到」目录

### 证书位置

```
%APPDATA%\老张的视频下载器\certs\ca.crt     根 CA 证书（安装这个）
%APPDATA%\老张的视频下载器\certs\ca.key     根 CA 私钥（勿泄露）
```

### 注意

- 嗅探模式下下载会跳过 SSL 证书校验（`insecure`），以兼容自签/内网地址
- 只嗅探经过本代理的流量，不监听网卡，不需要管理员权限
- 部分 App 有证书固定（pinning），解不开 HTTPS，此时改用「抓包直链」方式

## 依赖

- Python 3.10+
- **ffmpeg**（必需，转码用）。已自动在 PATH、程序目录、常见安装路径查找。
  安装：`winget install Gyan.FFmpeg` 或从 https://ffmpeg.org 下载后把 `bin` 加入 PATH。
- `cryptography`（HLS AES-128 加密流 + 嗅探模式签发证书需要）：`pip install cryptography`

## 打包成 exe

```powershell
python build.py
# 产物: dist\老张的视频下载器.exe
```

## 自测

```powershell
python selftest.py     # 离线自测：解析 / m3u8 / 转码，22 项
python test_local.py   # 本地 HTTP 端到端：网页 / HLS / 直链，12 项
python sniff_test.py   # 嗅探端到端：CA / HTTPS 解密 / 自动下载，17 项
```

三个脚本都不依赖外网，用 ffmpeg 现场生成测试素材。

## 模块结构

```
vgrab/
  util.py        HTTP 会话、文件名净化、ffmpeg 定位、日志
  extract.py     HTML/JSON 视频源提取、m3u8 解析
  downloader.py  直链下载、HLS 分片并发下载合并、ffmpeg 转 MP4
  fetcher.py     抓取调度、微信小程序识别、一键入口
  certs.py       根 CA 生成、站点证书动态签发
  proxy.py       HTTP/HTTPS 中间人代理（CONNECT 隧道、请求转发、媒体识别）
  sniffer.py     嗅探会话：自动入队、去重、下载回调
  gui.py         tkinter 图形界面
  cli.py         命令行入口
vgrab.py         启动器（无参数 GUI，有参数 CLI）
build.py         PyInstaller 打包脚本
selftest.py      离线自测
test_local.py    本地端到端测试
sniff_test.py    嗅探端到端测试
```

## 常见问题

**找不到视频源** —— 页面视频可能是 JS 动态加载或加密的。用 `--probe` 看候选，
或先用浏览器 F12 → Network → Media 找到真实地址再粘直链。

**转码失败** —— 确认 `ffmpeg -version` 能跑。工具会先尝试流复制（快、无损），
失败自动回退到重编码。

**下载中断** —— 支持 Range 续传，重跑同一条命令会接着下。

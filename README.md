<p align="center">
  <img src="docs/assets/banner.png" width="100%" alt="FP Browser">
</p>

# FP Browser

> 本仓库是 [ashvvvvv/agent-fingerprint-browser](https://github.com/ashvvvvv/agent-fingerprint-browser) 的 fork，重点改进管理台和远程桌面的日常使用，并给 MCP 补上文件上传等发布内容要用的能力，浏览器内核跟随上游。差异见[与上游的区别](#与上游的区别)。

[![Chromium](https://img.shields.io/badge/Apostate%20Chromium-155.0.8059-2563eb?style=flat-square)](https://github.com/heretic-tech/apostate)
[![sing-box](https://img.shields.io/badge/sing--box-v1.14.4-7c3aed?style=flat-square)](https://github.com/SagerNet/sing-box)
[![MCP](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-10b981?style=flat-square)](#按需接入-ai-助手mcp)
[![License: MIT](https://img.shields.io/badge/License-MIT-f59e0b?style=flat-square)](LICENSE)

一个自托管在 Linux 服务器上的多环境指纹浏览器，主要用来长期维护各种需要环境隔离的账号。

每个工作区有独立的浏览器 Profile、Cookie、指纹参数和代理出口，平时直接通过网页（noVNC）或 RDP 远程桌面登录操作；同时附带一套受控的 CDP 网关和 MCP 工具，方便日常维护账号时让 AI 助手（Hermes、Claude Code、Codex、Cursor 等）帮忙打下手。

---

## 与上游的区别

| 改动 | 说明 |
| :--- | :--- |
| **远程桌面一键打开** | “远程桌面”直接唤起本机的 Windows App（`rdp://`）并复制密码，也可以下载 `.rdp` 文件；noVNC 独立为“网页桌面”。不经反向代理、直接访问端口时也能用 |
| **单独改名** | 列表里点铅笔就能改名，这也是唯一的改名入口，编辑配置时不会带上名称。`POST /api/profiles/<env_id>/rename` 只接受 `name`，不会误改指纹、代理等参数，也不需要重启浏览器 |
| **启动前就能看出口 IP** | 不启动浏览器也会显示每个环境的实际出口 IP 和归属地，代理不通会直接标出来，先确认再启动；点击可重新检测，出口时区与环境时区不一致时给出提示 |
| **重启后恢复现场** | 容器重启后自动拉起之前在运行的环境，浏览器启动时恢复上次的标签页；手动停止的环境不会被拉起。停止、重启和关闭容器时先让浏览器自己退出、写完数据，刚登录的账号不会掉线；上游直接结束进程，会丢掉最近约 30 秒的 Cookie |
| **下载文件取回本机** | 环境的“更多操作”菜单里有“下载文件”，可以把浏览器下载的文件存到本机或删除，环境没在运行也能用。每个环境用自己的下载目录（`downloads/<env_id>/`），重建容器不会丢；上游是所有环境共用容器内的一个目录，重建就没了 |
| **账号数据与缓存分开存放** | 缓存放 `cache/`、下载的文件放 `downloads/`，`profile/` 只剩登录状态和配置，备份这一个目录就够，见[数据目录与备份](#5-数据目录与备份)；上游的缓存和账号数据混在 `profile/` 里 |
| **AI 可以上传文件** | 新增 MCP 工具 `fp_upload_files`：把 AI 助手所在电脑上的图片、视频传到服务器，再交给网页的上传按钮，见[上传文件](#上传文件)。上游没有这个能力，点了上传按钮只会在远程桌面上弹出系统对话框 |
| **AI 可以应答页面弹窗** | 网页弹出确认框、“离开此页？”时立刻告诉 AI，由它用 `accept_dialog` / `dismiss_dialog` 应答；上游会一直等到超时 |
| **识别嵌在页面里的人机验证** | 登录页、表单里嵌的 Turnstile、reCAPTCHA、hCaptcha 也能认出来，AI 不会去点它。Turnstile 常常自己就通过了，所以先只提示 AI 等一等、其他内容照常填；没通过或弹出选图题时再交给人工。上游只认整页拦截和写在主页面里的文案 |
| **AI 用完可以关浏览器** | `fp_release_env` 加上 `stop_browser: true`，做完一个账号就关掉它的浏览器，适合账号多、内存不够同时开的情况。登录状态和标签页保留，下次领取时自动恢复；默认不关 |
| **AI 操作更快** | 页面上有长连接或跨域 iframe 时，不再每个动作都等满 2.5 秒；操作不在前台的标签页，点击不再要等 15 秒，也不会切走你正在看的窗口 |
| **任务栏显示环境名** | 任务栏上每个窗口写成“环境名 · 网页标题”，几个环境开着同一个网站也分得清，改名后立即更新；上游显示“网页标题 - Chromium”。只改任务栏显示的文字，浏览器本身和网页看到的内容不变 |
| **任务栏时钟跟随环境** | 桌面右下角显示当前窗口所属环境的城市和当地时间，切换窗口随之变化（上游固定显示容器的 UTC 时间） |
| **升级后不用重新信任证书** | 远程桌面的证书存在 `profile/` 里，重建容器仍用同一张；上游每次重建都换新证书，客户端又要弹窗确认一次 |
| **更流畅的 RDP** | 默认 RFX 优先、60fps 帧间隔，H.264 备用码率上限提高到 16 Mbps |

> 出口归属地由环境通过自己的出口访问 `ip-api.com` 查询；查询失败时改用 `api.ipify.org` 或 `checkip.amazonaws.com`，只取 IP。管理台打开期间，运行中的环境约每 10 分钟查一次；停着的约每 30 分钟一次。查配了代理的停止环境时，会临时起一个代理进程，查完就关，不启动浏览器，也不会改用直连去查。
>
> 代理不通时启动环境也不会走直连：浏览器只能连本地代理端口，表现为网页打不开。

---

## 界面预览

**Web 多环境管理台**（工作区列表、标签筛选、OS / 语言 / DPR / 窗口尺寸、脱敏代理状态与每环境独立的 Agent 开关）：

![Web 多环境管理台](docs/assets/screenshot-console.png)

| 多窗口彩色边框远程桌面（Xorg + `fp_decor`） | 内置指纹参数核验页（`/fp-check`） |
| :---: | :---: |
| ![多窗口彩色边框远程桌面](docs/assets/screenshot-desktop.png) | ![指纹参数核验页](docs/assets/screenshot-fp-check.png) |

---

## 主要功能

### 1. 多账号环境隔离
- **单容器多开与可插拔内核**：默认基于真正开源的 C++ 指纹内核 [heretic-tech/apostate](https://github.com/heretic-tech/apostate)（Chromium `155.0.8059.31`，无 `WidevineCdm` 跨系统泄露，支持 GPU/WebGPU、Canvas 确定性边缘噪声、4 路一致 `deviceMemory`），通过 `server/fp_manager_pkg/browser_engine.py` 的 `BrowserEngineAdapter` 接口支持随时切换其他 Chromium 兼容内核（也保留 `FP_BROWSER_ENGINE=adryfish-chromium` 兼容适配器）。工作区浏览器默认以容器内独立非 root 用户（`fpbrowser`）运行，同时解锁 Linux 端 WebGPU 适配器并与宿主机/管理器敏感文件（`profiles.json`、`/run/fp-internal.token`）做 UID 隔离。
- **独立指纹配置**：每个环境可以分别设置指纹 Seed（自动生成时保障低 12 位互不冲突）、模拟系统（`windows` / `macos` / `linux`）、语言、时区、DPR 缩放（`1.0` / `1.25` / `1.5`）、窗口尺寸和媒体设备模式（模拟设备 / 无设备 / 真实设备）。
- **语言与字体隔离**：镜像内置 12 种常用 UTF-8 系统 Locale（遇到未内置的 Locale 会安全回退到 `C.UTF-8`）及常用开源字体，同时支持将真实的 Windows / macOS 字体放到 `./profile/_fp_fonts` 目录自动挂入 `fontconfig`（无需重建镜像）。
- **自带指纹核验页**：内置 `/fp-check` 页面，打开即可直接核对当前窗口的 UA、语言、`Intl` 时区、屏幕/窗口尺寸、DPR、WebGL、WebGPU、Canvas `toDataURL === toBlob` 一致性和媒体设备是否与配置一致。

### 2. 每个环境独立代理出口
- 内置 `sing-box v1.14.4`，在管理台给某个环境贴一条代理链接后，会自动为该环境分配单独的本地代理端口，并强制走远端解析 DNS，防止本地 DNS 泄露。
- 支持常见节点协议：`ss`、`ss2022`、`vless`（含 Reality / Vision）、`vmess`、`trojan`、`hy2`、`tuic`、`socks5`、`http`。
- 切换代理前会先用 `sing-box check` 和临时端口预检，热切换失败会自动回滚到原来的节点，不会把正在用的账号静默切回直连。

### 3. 远程操作与管理台
- **Web 管理台（`:9300`）**：创建、编辑、启停工作区，给不同账号打标签（如按业务、平台或地区分组），支持右侧栏多选标签和 `AND / OR` 筛选；浏览器下载的文件可以直接在这里存到本机。
- **网页桌面 + RDP 双入口**：支持在浏览器里通过 noVNC 直接看和操作远程桌面，也支持用 RDP 客户端直连（RFX 优先，H.264 备用），画面更清晰、延迟更低。配合 Caddy `forward_auth` 可以做到登录一次管理台，24 小时内打开远程桌面免重复输密码；退出登录时会立即断开已有的 VNC 连接。
- **窗口颜色标识**：桌面上的每个浏览器窗口外围会画一圈对应颜色的鼠标穿透边框和顶部标签，开多个账号时一眼能分清哪个窗口是哪个环境。

### 4. 可选的 AI 辅助维护（CDP 网关 + MCP）
AI 接口是可选功能，用来在维护账号时减少重复操作（比如定时查看页面状态、填表、点按钮、批量核对信息等）：
- **按环境单独授权**：每个环境都有独立的 `agent_enabled` 开关。不勾选的重要账号对 AI 完全不可见，即使拿到网关地址也无法访问。
- **不往网页里注入脚本**：`mcp/fp_browser_mcp.py` 直接走原生 CDP，不依赖 Playwright/Puppeteer，也不向网页注入 JS 标注层；需要视觉定位时在客户端本地用 Pillow 给截图画 `[N]` 编号框，页面 DOM 保持干净。
- **不抢人类焦点，遇验证码自动交回人工**：后台让 AI 操作其他环境时，不会抢走你当前正在输入的窗口焦点。遇到登录过期、二次验证（2FA）或需要人来完成的人机验证时，AI 会暂停该环境的自动化操作，把对应窗口切换为红框置顶提醒你处理，并在你输入密码/验证码期间临时屏蔽该环境的自动化读写和截屏；你在管理台点“完成接管”后即可恢复。
- **防并发撞车**：如果你同时跑多个 Agent 任务，网关层带工作区排他租约（默认 120 秒自动续期）和按标签自动领取空闲环境，也提供硬件级拦截写操作的只读检查模式（`readonly`）。

---

## 整体结构

```mermaid
flowchart LR
    Human["你（浏览器 / RDP）"] -->|"Web 管理台 :9300"| MGR
    Human -->|"noVNC :6081 / H.264 RDP :53389"| X11

    Agent["AI 助手（可选）"] <-->|"MCP stdio"| MCP["fp_browser_mcp.py"]
    MCP <-->|"HTTPS / WSS (Token + Lease)"| GW

    subgraph Container["Docker Compose（专用桥接网络 fp-net）"]
        MGR["fp_manager.py（环境管理 / 控制台 / 代理调度）"]
        GW["fp-gateway :9224（CDP 鉴权 / 租约锁 / 只读过滤）"]
        X11["Xorg :99 + Openbox + 彩色窗口边框"]
        SB["sing-box（按环境独立代理端口）"]
        E1["env-01 (Apostate 155 / fpbrowser)"]
        E2["env-02 .. env-N (Apostate 155 / fpbrowser)"]

        GW <-->|"内部鉴权"| MGR
        GW <-->|"CDP"| E1
        GW <-->|"CDP"| E2
        MGR --> SB
        MGR --> E1
        MGR --> E2
        SB --> E2
        X11 -.-> E1
        X11 -.-> E2
    end
```

---

## 快速部署（Docker Compose）

### 1. 前置条件
- Linux 服务器（推荐 Debian 12+ / Ubuntu 22.04+，`x86_64`）
- Docker 24+ 与 Docker Compose v2

### 2. 配置环境变量

```bash
git clone https://github.com/maihb/fp-browser.git
cd fp-browser
cp .env.example server/.env
```

生成两个随机密钥，填入 `server/.env`：

```bash
openssl rand -hex 24   # 填入 CDP_TOKEN
openssl rand -hex 32   # 填入 MANAGER_INTERNAL_TOKEN
```

主要配置项说明（完整模板见 [`.env.example`](.env.example)）：

| 变量名 | 必填 | 默认值 / 说明 |
| :--- | :---: | :--- |
| `ADMIN_PASSWORD` | 是 | Web 管理台（`:9300`）登录密码（带失败限速与 PBKDF2 校验） |
| `CDP_TOKEN` | 是 | CDP 网关路径鉴权密钥；为空时网关拒绝启动 |
| `MANAGER_INTERNAL_TOKEN` | 是 | 容器内部组件通信密钥（`X-Internal-Token`），与 `CDP_TOKEN` 独立 |
| `RDP_USER` / `RDP_PASSWORD` | 是 | H.264 RDP 远程桌面登录账号和密码 |
| `ENABLE_NOVNC` | 否 | 默认 `true`；只用 RDP 时可设为 `false` 关闭网页桌面 |
| `VNC_PASSWORD` | 条件必填 | `ENABLE_NOVNC=true` 时必填，强制 `VncAuth`（缺失会中止启动，不会无密运行） |
| `PUBLIC_GATEWAY_URL` | 否 | 公网网关地址（如 `https://cdp.example.com`），用于管理台展示 |
| `PUBLIC_RDP_PORT` | 否 | 管理台“远程桌面”按钮连接的宿主机端口，默认跟随 `RDP_PORT`；`0` 表示不显示该入口 |
| `PUBLIC_NOVNC_PORT` | 否 | 不经反向代理、直接访问 noVNC 端口时填写（如 `6081`）；留空则“网页桌面”打开反向代理的 `/` |
| `PUBLIC_WS_BASE` | 否 | 公网 WSS 地址（如 `wss://cdp.example.com`），用于重写 CDP WebSocket 地址 |
| `FP_BROWSER_ENGINE` | 否 | 默认 `apostate-chromium`（Chromium 155）；可选 `adryfish-chromium` 回退旧适配器 |
| `FP_USE_SANDBOX` | 否 | 默认 `auto`（宿主机允许非特权 userns 时自动启用真实沙箱并去掉 `--no-sandbox` 提示条） |
| `FP_APOSTATE_NOISE` | 否 | 默认 `false`（100% 原生像素，通过 PixelScan 无伪装检测）；可在控制台按工作区独立开启 `--fingerprint-noise`（同机同系统多号拆分 Canvas 哈希，但可能触发反噪点标记） |
| `FP_SEED` / `FP_PLATFORM` | 否 | 默认环境 `env-01` 的初始种子和平台（`windows` / `macos` / `linux`） |
| `FP_LANG` / `FP_TIMEZONE` | 否 | 默认环境的语言（如 `en-US`）与时区（如 `UTC`、`Asia/Shanghai`） |
| `SCREEN_SIZE` | 否 | 虚拟桌面分辨率，默认 `1920,1080` |

### 3. 构建并启动

```bash
cd server
docker compose up -d --build
```

> [!NOTE]
> `fp-browser` 与 `fp-gateway` 通过专用 Docker 桥接网络 `fp-net` 通信，拥有各自独立的网络命名空间与健康检查。单独重建 `fp-browser` 或 `fp-gateway` 后，网关会通过短 TTL DNS 自动重新解析并恢复连接，无需强制联动重启两个容器。

### 4. 端口与反向代理

| 宿主机端口 | 容器端口 | 用途 | 建议 |
| :--- | :---: | :--- | :--- |
| `0.0.0.0:53389` | `3389/tcp` | H.264 RDP 远程桌面 | 按需放行，建议配合防火墙限制来源 IP |
| `127.0.0.1:6081` | `6080/tcp` | Web noVNC 远程桌面 | 仅本机监听，通过 Caddy 反代 |
| `127.0.0.1:9300` | `9300/tcp` | Web 管理台与 `/fp-check` | 仅本机监听，挂在反代 `/panel/*` 下 |
| `127.0.0.1:9224` | `9224/tcp` | 受控 CDP 网关 | 仅本机监听，反代为单独域名（如果不用 AI 接口可不暴露） |

<details>
<summary>Caddyfile 反向代理参考（一次登录，同时保护管理台和网页桌面）</summary>

```caddyfile
{
    admin localhost:2019
}

browser.example.com {
    encode zstd gzip
    redir /panel /panel/ 308
    handle_path /panel/* {
        reverse_proxy 127.0.0.1:9300 {
            header_up X-Real-IP {client_ip}
            header_up X-Forwarded-For {client_ip}
        }
    }
    handle {
        forward_auth 127.0.0.1:9300 {
            uri /api/auth/verify?next={uri}
        }
        @websockify path /websockify /websockify/*
        handle @websockify {
            reverse_proxy 127.0.0.1:6081 {
                flush_interval -1
                transport http {
                    keepalive off
                }
            }
        }
        @novnc_static path /app/* /core/* /vendor/* /fp-ui.css /fp-sso.js /fp-favicon.svg /defaults.json /mandatory.json /package.json
        handle @novnc_static {
            reverse_proxy 127.0.0.1:6081 {
                @ok status 200
                handle_response @ok {
                    header Cache-Control "private, max-age=3600"
                    copy_response
                }
                transport http {
                    keepalive 15s
                    keepalive_idle_conns 4
                }
            }
        }
        handle {
            header Cache-Control "no-store"
            reverse_proxy 127.0.0.1:6081 {
                flush_interval -1
                transport http {
                    keepalive 15s
                    keepalive_idle_conns 4
                }
            }
        }
    }
}

cdp.example.com {
    reverse_proxy 127.0.0.1:9224
}
```

> 说明：标准 RFB `VncAuth` 协议只校验密码前 8 位，这里仅作为本机回环的纵深校验；外网准入由 `ADMIN_PASSWORD` + `forward_auth`（24 小时滑动 Cookie）控制。

</details>

### 5. 数据目录与备份

`compose.yaml` 挂载三个目录，都在 `server/` 下。**只需要备份 `server/profile/` 和 `server/.env`**，不用写排除规则：

| 宿主机目录 | 容器内 | 内容 | 要备份吗 |
| :--- | :--- | :--- | :--- |
| `./profile` | `/profile` | 各环境的登录状态、标签页、指纹与代理配置、自定义字体，远程桌面的证书和私钥 | **要**，丢了每个账号都得重新登录 |
| `./downloads` | `/downloads` | 浏览器下载的文件，按环境分目录；`.uploads/` 是 AI 上传时的中转文件，7 天没再用到就自动删除 | 自己决定 |
| `./cache` | `/cache` | 网页缓存、脚本缓存、着色器缓存等 | 不用，停掉容器后可以直接删 |

- Chromium 不支持单独指定大部分缓存的位置，所以 `profile/` 里的缓存目录是指向 `/cache` 的符号链接，备份工具保存链接本身即可，不要跟随。
- 从旧版本或上游升级：以前下载的文件在容器内的 `/home/fpbrowser/Downloads`，**重建就没了**，要留的先用 `docker cp fp-browser:/home/fpbrowser/Downloads .` 取出来。改过 `compose.yaml` 的，加上后两个挂载再重建。第一次启动会自动把缓存搬出 `profile/`，缓存多时要多等几秒。
- 恢复：停掉容器，还原 `profile/`，再启动。`cache/` 不用恢复，文件属主会自动修正。
- 从没有这项的旧版本升级，证书会最后换一次，客户端要再点一次信任。不想点就在重建前把旧证书带过来：`docker exec fp-browser sh -c 'mkdir -p /profile/_fp_manager/tls && cp /etc/xrdp/cert.pem /etc/xrdp/key.pem /profile/_fp_manager/tls/'`。要换新证书，删掉 `profile/_fp_manager/tls/` 再重启容器。
- `profile/` 里有登录状态和代理密码，备份存放的地方必须加密。

---

## 代理协议支持与切换说明

在管理台编辑环境时直接填入单条代理链接即可（留空为直连），前端和 API 仅回显脱敏摘要（`<scheme>://***@<host>:<port>`），运行时配置文件权限为 `0600`。

| 协议 | 链接前缀 | 示例格式（占位符） |
| :--- | :--- | :--- |
| Shadowsocks | `ss://` | `ss://aes-256-gcm:<PASSWORD>@proxy.example.com:8388#node` |
| Shadowsocks 2022 | `ss://` | `ss://2022-blake3-aes-256-gcm:<BASE64_KEY>@proxy.example.com:8389#ss2022` |
| VLESS | `vless://` | `vless://<UUID>@proxy.example.com:443?security=reality&sni=www.example.com&fp=chrome&pbk=<KEY>&sid=<SID>&type=tcp&flow=xtls-rprx-vision#reality` |
| VMess | `vmess://` | `vmess://<BASE64_ENCODED_VMESS_JSON>` |
| Trojan | `trojan://` | `trojan://<PASSWORD>@proxy.example.com:443?security=tls&sni=proxy.example.com&type=ws&path=/ws#trojan` |
| Hysteria 2 | `hy2://` / `hysteria2://` | `hy2://<PASSWORD>@proxy.example.com:8443?sni=proxy.example.com&obfs=salamander&obfs-password=<OBFS_PW>#hy2` |
| TUIC v5 | `tuic://` | `tuic://<UUID>:<PASSWORD>@proxy.example.com:8444?congestion_control=bbr&alpn=h3&sni=proxy.example.com#tuic` |
| SOCKS | `socks5://` / `socks5h://` / `socks4://` | `socks5://<USER>:<PASS>@198.51.100.10:1080` |
| HTTP / HTTPS | `http://` / `https://` | `http://<USER>:<PASS>@198.51.100.10:8080` |

**运行中修改代理的行为**：
- **代理 A 换到代理 B**：先在临时端口验证代理 B 可用，再热切换到当前环境的固定端口；如果失败会自动拉回代理 A。
- **直连与代理互切**：运行中的浏览器由于启动参数已固定，在 Web 管理台保存后会保持当前网络不断线并标记“配置待重启生效”，需要时手动点击“重启浏览器进程”即可切换；如需一步生效，可通过管理 API `PATCH /api/profiles/<env_id>` 传入 `apply_immediately: true` 自动重启该窗口（若存在活跃 AI 租约、直连会话或待人工接管状态，默认返回 `409` 拦截防误杀，除非显式传 `force: true`）。

---

## 按需接入 AI 助手（MCP）

如果你只需要手动在远程桌面维护账号，这一步可以跳过。需要让 AI 助手帮忙操作已授权环境时，在运行 AI 客户端的机器上安装 MCP 依赖即可（Python 3.10+，支持 Linux / macOS / Windows）：

```bash
# Linux / macOS
python3 -m venv ~/.fp-browser-venv
~/.fp-browser-venv/bin/pip install -r mcp/requirements.txt

# Windows (PowerShell)
python -m venv $HOME\.fp-browser-venv
& "$HOME\.fp-browser-venv\Scripts\pip.exe" install -r mcp\requirements.txt
```

提供的 8 个 MCP 工具：

| 工具名 | 作用 |
| :--- | :--- |
| `fp_list_envs` | 查看已授权的环境列表、标签、空闲状态和当前标签页（支持 `tag` 过滤） |
| `fp_claim_env` | 锁定指定环境（或按 `tags` 自动挑一个空闲环境），未启动时在后台拉起 |
| `fp_observe` | 获取当前页面状态头、可交互元素列表（`@eN`）及可选离屏编号截图（`compact` / `som` / `raw`） |
| `fp_act` | 执行单步或批量操作（点击、输入、按键、滚动、跳转、新开/切换标签页、应答网页弹窗等） |
| `fp_upload_files` | 把本机的图片、视频等文件交给当前页面的上传按钮 |
| `fp_verify_readonly` | 临时以只读租约抓一次页面快照，不改页面也不抢焦点 |
| `fp_request_handoff` | 遇到登录失效、2FA 或验证码时暂停自动化，红框提醒人工处理 |
| `fp_release_env` | 结束任务并释放环境锁；`stop_browser: true` 时同时关闭浏览器，腾出内存 |

#### 上传文件

`fp_upload_files` 读的是**运行 MCP 的那台电脑**上的文件，AI 助手给出路径和页面上的上传按钮即可：

```json
{"env_id": "env-01", "paths": ["/Users/me/videos/demo.mp4"], "ref": "@e5"}
```

- 文件先经网关传到服务器，再由浏览器交给网页，不会弹出系统的文件选择框。跨域 iframe 里的上传按钮也能用。
- 不传按钮时，直接使用页面里符合文件类型的 `<input type=file>`。
- 单个文件最大 4 GB。同一个文件重试时不会重传，长时间传输会自动续租约。
- 工具返回只代表网页拿到了文件，网站自己的上传和转码进度要继续观察页面。
- 网关前面有反向代理时，要放开请求体大小限制（如 nginx 的 `client_max_body_size`）；AI 客户端有工具超时限制的（如 Codex 默认 60 秒），传大视频要调大。

网关地址读取优先级：`FP_BROWSER_CDP_URL` -> `BROWSER_CDP_URL` -> `~/.hermes/config.yaml` 里的 `browser.cdp_url`。配套的助手操作说明在 [`skills/remote-shared-browser/SKILL.md`](skills/remote-shared-browser/SKILL.md)，复制到对应客户端的技能目录即可。

<details>
<summary>Hermes / Claude Code / Codex / Cursor 挂载配置示例</summary>

**Hermes**（`~/.hermes/config.yaml`）：
```yaml
browser:
  cdp_url: "https://cdp.example.com/your-cdp-token"

mcp_servers:
  fp_browser:
    command: "/home/your-user/.fp-browser-venv/bin/python"
    args: ["/path/to/fp-browser/mcp/fp_browser_mcp.py"]
    env:
      FP_AGENT_OWNER: "hermes-main"
```

**Claude Code**：
```bash
claude mcp add --transport stdio fp-browser \
  --env FP_BROWSER_CDP_URL="https://cdp.example.com/your-cdp-token" \
  -- ~/.fp-browser-venv/bin/python /path/to/fp-browser/mcp/fp_browser_mcp.py
```

**Codex**（`~/.codex/config.toml`）：
```toml
[mcp_servers.fp_browser]
command = "/Users/your-user/.fp-browser-venv/bin/python"
args = ["/path/to/fp-browser/mcp/fp_browser_mcp.py"]

[mcp_servers.fp_browser.env]
FP_BROWSER_CDP_URL = "https://cdp.example.com/your-cdp-token"
FP_AGENT_OWNER = "codex-cli"
```

**Cursor**（`~/.cursor/mcp.json`）：
```json
{
  "mcpServers": {
    "fp-browser": {
      "command": "/Users/your-user/.fp-browser-venv/bin/python",
      "args": ["/path/to/fp-browser/mcp/fp_browser_mcp.py"],
      "env": {
        "FP_BROWSER_CDP_URL": "https://cdp.example.com/your-cdp-token",
        "FP_AGENT_OWNER": "cursor-agent"
      }
    }
  }
}
```

Windows 下将 `command` 替换为 `C:\\Users\\your-user\\.fp-browser-venv\\Scripts\\python.exe`。

</details>

<details>
<summary>受控 CDP 网关 HTTP / WebSocket 接口参考</summary>

除 `/healthz` 外，所有接口均以 `/<CDP_TOKEN>` 为前缀（无 Token 或错误 Token 返回 `403`）：

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /healthz` | 健康检查 |
| `GET /<CDP_TOKEN>/profiles[?tag=...]` | 列出已开启授权的环境及状态 |
| `GET /<CDP_TOKEN>/profiles/<env_id>` | 查看单个环境详情、窗口几何与接管状态 |
| `POST /<CDP_TOKEN>/profiles/claim` | 按可选 `tags` 从空闲环境中申领一个租约 |
| `POST /<CDP_TOKEN>/profiles/<env_id>/claim` | 申领指定环境的 `exclusive` 或 `readonly` 租约（支持 `Idempotency-Key`） |
| `POST /<CDP_TOKEN>/profiles/<env_id>/renew` | 续期租约（默认 120s，上限 1800s） |
| `POST /<CDP_TOKEN>/profiles/<env_id>/release` | 释放租约 |
| `PUT /<CDP_TOKEN>/profiles/<env_id>/uploads/<sha256>/<文件名>` | 上传一个文件，返回浏览器可用的路径；同一路径用 `GET` 查询是否已存在。都要带 `X-Lease-Id`（独占租约） |
| `POST /<CDP_TOKEN>/profiles/<env_id>/handoff` | 触发人工接管挂起并断开自动化 WS（`4423`） |
| `GET /<CDP_TOKEN>/profiles/<env_id>/wait-resume` | 长轮询等待人工在 Web 管理台点击“完成接管”恢复（网关不提供 Agent 侧 `resume` 接口，仅限人类操作解除挂起） |
| `WSS /<CDP_TOKEN>/l/<lease_id>/p/<env_id>/devtools/browser/...` | 带租约约束的 CDP WebSocket 入口 |

常见状态码：`403 / 4403` 未开启授权或被撤权，`409 / 4409` 环境已被占用，`423 / 4423` 正在人工接管、租约过期或存在隐式写连接占用；`readonly` 模式下调用任何非白名单写方法会被网关直接拒绝。

</details>

---

## 目录结构

```text
.
├── .github/workflows/tests.yml          # CI 回归测试工作流
├── docs/assets/                         # README 海报、社交封面与界面截图
├── server/
│   ├── Dockerfile                       # fp-browser 镜像（Apostate 155 + xrdp H.264 + sing-box + Locales + Fonts）
│   ├── entrypoint.sh                    # 精简启动编排脚本（Xorg / xrdp / noVNC / 非 root 权限 / 自定义字体挂入）
│   ├── novnc_assets/                    # 独立抽离的 noVNC UI 样式、SSO 状态机 JS 与 HTML 补丁脚本
│   ├── desktop_assets/                  # 独立抽离的 xrdp / Openbox / tint2 配置文件
│   ├── fp_manager.py                    # 多环境管理守护进程薄入口与兼容外观层
│   ├── fp_manager_pkg/                  # 模块化管理后端（配置/代理/环境/内核适配/租约/HTTP/静态前端）
│   │   ├── browser_close.py             # 停止前让浏览器自己退出，先把 Cookie 和标签页写进硬盘
│   │   ├── browser_engine.py            # 可插拔 Chromium 内核适配器（Apostate 155 / Adryfish 150）
│   │   ├── downloads.py                 # 每个环境的下载目录，管理台列出 / 取回 / 删除
│   │   ├── exit_probe.py                # 出口 IP 与归属地查询
│   │   ├── session_resume.py            # 记录运行中的环境，容器重启后自动拉起
│   │   ├── uploads.py                   # 接收 AI 助手传来的文件，供网页的上传按钮使用
│   │   ├── storage_layout.py            # 把缓存和下载移出账号目录，让 profile/ 只剩要备份的数据
│   │   └── static/                      # 独立抽离的控制台 HTML/CSS/JS 与 /fp-check 页面
│   ├── fp_decor.py                      # X11 彩色边框与顶部状态条
│   ├── taskbar_titles.py                # 任务栏上的“环境名 · 网页标题”
│   ├── compose.yaml                     # Docker Compose 编排
│   └── gateway/
│       ├── Dockerfile                   # fp-gateway 镜像
│       ├── app.py                       # CDP 网关薄入口与兼容外观层
│       └── gateway_pkg/                 # 模块化网关（配置/SSRF 安全校验/只读清洗/Manager 客户端/代理/路由）
├── mcp/
│   ├── fp_browser_mcp.py                # 标准 stdio MCP Server
│   ├── fp_harness_core.py               # 原生 CDP 调度薄入口与兼容外观层
│   ├── fp_harness_pkg/                  # 模块化 CDP 执行核（会话/输入分发/DOM+AX 观测/Pillow SoM/租约/文件上传/网页弹窗/人机验证组件识别）
│   └── requirements.txt
├── skills/remote-shared-browser/
│   └── SKILL.md                         # 配套 AI 助手使用规范
├── tests/
│   ├── test_security_and_concurrency.py # 鉴权、代理回滚、指纹配置、隔离与并发竞态回归套件
│   ├── test_console_usability.py        # 改名、出口 IP、远程桌面入口与重启恢复测试
│   ├── test_downloads.py                # 下载目录、取回与删除、路径安全测试
│   ├── test_uploads_and_dialogs.py      # 文件上传全链路、网页弹窗应答、长连接下的等待时间测试
│   ├── test_captcha_widgets.py          # 嵌入式人机验证的识别、提示与防误点测试
│   ├── test_stop_on_release.py          # 停止、重启、关容器和 AI 释放环境时正常关闭浏览器的测试
│   ├── test_storage_layout.py           # 缓存迁移、只恢复 profile/、挂载与清理测试
│   └── test_fp_manager_modular_architecture.py # 模块化 DAG、体量门禁、资产校验与内核适配器测试
├── .env.example
├── AGENTS.md                            # AI 编码助手的项目规则（提交身份、隐私、测试方式）
├── LICENSE
└── README.md
```

---

## 运行测试

```bash
pytest tests -v
```

测试覆盖登录鉴权与 CSRF/XSS 防护、内部令牌隔离、代理热切换与回滚、Apostate 155 与 Adryfish 150 双内核适配、语言/字体/DPR/窗口尺寸配置、noVNC SSO 状态机、模块化无环依赖护栏、下载文件的存取与路径安全、AI 上传文件与网页弹窗应答、嵌入式人机验证识别、缓存迁移与只恢复 `profile/`，以及多连接并发租约锁等完整回归用例。

用例会占用固定端口（`19201` 起），请串行运行，不要并行拆分。

### 同步上游

```bash
git remote add upstream https://github.com/ashvvvvv/agent-fingerprint-browser.git
git fetch upstream
git merge upstream/main
```

---

## License

原项目版权归 [ashvvvvv](https://github.com/ashvvvvv) 所有，本 fork 沿用同一协议。本项目自身源码采用 [MIT](LICENSE) 协议开源。Docker 构建阶段默认下载运行的外部预编译浏览器二进制（[heretic-tech/apostate](https://github.com/heretic-tech/apostate)）遵循其上游 GPL-3.0 协议，你也可以通过 `FP_BROWSER_ENGINE` 与 `FP_URL` 构建参数替换为任意自有或第三方 Chromium 兼容内核。

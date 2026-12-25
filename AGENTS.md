# AGENTS.md

给 AI 编码助手（Claude Code、Codex 等）的项目规则。项目介绍、目录结构和功能说明看 [`README.md`](README.md)，这里只写容易做错的事。

## 🔴 这是公开仓库

推送上来的内容任何人都能看到，提交前逐条确认：

- **提交身份必须是 GitHub 匿名邮箱**。各台机器的全局 Git 配置是私人邮箱，克隆后要先在本仓库单独设置，否则私人邮箱会永久留在公开历史里：

  ```bash
  git config user.name maihb
  git config user.email 39506857+maihb@users.noreply.github.com
  ```

  提交前用 `git config user.email` 核对，结果不是 `@users.noreply.github.com` 结尾就不要提交。
- **不写任何私人信息**：内网地址、真实域名、服务器代号、密码、Token、节点链接、真实账号和环境名。示例一律用 `example.com`、`203.0.113.x`、`198.51.100.x`、`192.0.2.x`。
- **截图只用演示数据**，不要截真实环境。
- 部署配置和密码在另一个私有仓库，不要搬到这里。

## 与上游的关系

本仓库是 [`ashvvvvv/agent-fingerprint-browser`](https://github.com/ashvvvvv/agent-fingerprint-browser) 的 fork，还会继续合并上游，所以：

- **尽量不改 `mcp/`**，上游正在大幅重构，改了以后很难合并。必须加的能力放新文件，目前有 `uploads.py`（上传文件）、`dialog_actions.py`（应答网页弹窗）和 `captcha_widgets.py`（识别嵌在页面里的人机验证），接入点在 `harness.py`、`cdp_session.py`、`lease_mixin.py`（另有释放时关浏览器）、`fp_browser_mcp.py`；`cdp_session.py` 里还改了 `inflight_requests` 的等待判断。上游的 RC 分支有自己的 `dialogs.py`，合并时二选一。
- 新功能优先放到新文件（如 `exit_probe.py`、`session_resume.py`），原文件只留少量接入代码。
- 不改浏览器内核；内核版本由 `server/Dockerfile` 的 `FP_URL` 和 `FP_SHA256` 决定。
- 和上游有差异的功能，同步更新 README 的“与上游的区别”。
- 只推送到 `origin`（自己的 fork），不向 `upstream` 推送或提 PR，除非用户明确要求。

## 改完业务代码，过一遍 README

收尾前通读 [`README.md`](README.md)，看有没有因为这次改动变得过时、缺失或不准确的内容，有就一起改，没有也在回复里说一声。不要只搜关键词，容易漏掉：

- “与上游的区别”“主要功能”有没有写到新功能。
- 部署步骤、环境变量表、端口表、数据目录与备份是否还对，照着做能不能成功。
- 升级时用户要不要手动处理，会不会丢数据。
- 目录结构和测试说明里有没有新增或删除的文件。

环境变量有增减时，`.env.example` 也要改；影响 AI 助手用法的，还要改 `skills/remote-shared-browser/SKILL.md`。

## 测试

```bash
python -m pip install pytest aiohttp websockets Pillow PyYAML
python -m pytest tests -q
```

- **必须串行**：用例会占用 `19201` 起的固定端口，拆开并行会互相抢端口而失败。
- 测试里的浏览器和代理都是假的。涉及 Chromium 启动参数、标签页恢复、X11 桌面的改动，还要构建镜像，用**临时容器 + 临时数据目录**实际跑一遍，不要拿正在使用的环境试。
- `test_file_size_guardrails` 限制了单文件行数（如 `entrypoint.sh` 350 行）。超了就拆文件，不要改大上限。

## 容易踩的坑

- `rdp://` 链接里的冒号必须转义，否则整个链接会被浏览器和系统当成非法地址，点了没反应也不报错。
- 控制台的输入框要保证最小宽度：内容宽度为 0 时，Chromium 的光标会停在开头，输入的字会倒过来。
- 重建容器会关掉正在运行的浏览器。环境和标签页会自动恢复，但没保存的表单内容会丢，动手前先确认没有人在用。
- `profile/` 只放要备份的数据，缓存和下载的文件放 `/cache`、`/downloads`（`storage_layout.py`）。升级浏览器内核后，看一下 `profile/` 里有没有新冒出来的大缓存目录，有就加进 `CACHE_DIRS`。

## 提交

提交信息用中文，写清改了什么。用户没有要求时不要提交或推送。

发布时打 `fp-v*` 标签。版本号平时只加末位（`1.5.0` → `1.5.1`），小功能和修问题都算；有大功能或升级时要手动处理的，才加中间位。

## 版本 tag

- 自己的版本用 **`fp-v主.次.修`**（如 `fp-v1.0.0`），单独编号。**不要用 `v*`**，那是上游的格式，合并上游时会撞名。
- 加功能升中间一位（`fp-v1.1.0`），只修问题升最后一位（`fp-v1.0.1`），不兼容的改动升第一位。
- 用带说明的 tag（`git tag -a`），说明里分类列出相对上一个 `fp-v*` 的改动；合并过上游的，注明合并到上游哪个提交。
- 打 tag 同样会公开邮箱，先按上面的要求核对提交身份。
- 只推送这一个 tag：`git push origin refs/tags/fp-vX.Y.Z`。不要用 `git push --tags`，会把上游的 tag 一起推上来。
- 已推送的 tag 不移动、不覆盖，有问题就打新版本。
- 用户没有要求时不要打 tag。

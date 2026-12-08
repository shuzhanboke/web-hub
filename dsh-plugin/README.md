# dsh-web-hub

DeepSeek Harness 的 Web Hub 插件：在本机启动 Web Hub 管理台，并用宿主自带的右侧栏浏览器打开页面。

## 安装

1. 打开 DeepSeek Harness 的 **插件（Plugins）** 页面。
2. 选择 **添加插件（Add plugin）**，选中本目录 `dsh-plugin`。
3. 启用后新开一个会话，输入框上方会出现 **Web Hub** 按钮。

本目录安装是按目录链接的，`vendor/server` 里的后端不会被复制到别处。

## 使用

- 点击输入框上方的 **Web Hub** 按钮，管理台会在右侧栏以浏览器标签打开。
- 在管理台里发现本机网页服务、选一个服务，生成公网地址。
- 通道会自动准备：cpolar 已登录就直接用；没登录会自动改用并下载 Cloudflare；Tailscale 只需要完成一次登录。
- 不需要填写 token、authtoken 或程序路径。
- 隧道用完请在管理台里停止，避免公网地址一直可访问。

## 配置项

在插件行的 `config` 里修改（`cordis.patch.yml` 默认值如下）：

管理台端口固定为 `8300`，与客户端按钮打开的地址一致。

| 键 | 默认值 | 说明 |
| --- | --- | --- |
| `executable` | `vendor/server/WebHub.exe` | 后端可执行文件，可填绝对路径 |
| `home` | 插件目录的上一级 | 传给后端作为 `WEBHUB_HOME`，用于查找同级的 `gpu-lab` 工具目录；留空即用默认值 |
| `autoStart` | `true` | 插件启用时是否自动启动后端 |
| `stopOnUnload` | `true` | 插件停用时是否停止自己启动的后端和隧道 |
| `startupTimeoutMs` | `25000` | 等待后端就绪的最长时间 |

## 实现方式

- **宿主半区** `index.js`：通过 `ctx.subprocess` 启动随包携带的 `WebHub.exe --no-browser`，轮询 `/api/health` 确认可用；插件停用时先调用管理台接口停止活动隧道，再结束整个进程树。若本机已有 WebHub 在运行则直接复用。
- **客户端半区** `client.js`：在 `conversation.composer.dock` 槽位注册一个入口按钮，点击调用 `ctx.sidebarRight.openTab('browser', { params: { url } })`。
- **页面承载**：DeepSeek Harness 官方规则不允许宿主自己 serve HTML 再嵌 iframe；右侧栏 Browser 是官方提供、明确支持 `127.0.0.1` 等回环地址的页面承载方式，因此管理台页面放在这里。
- **渠道自动准备**：后端只检测本机已有的工具和登录态；cpolar 不可用时自动切换到 Cloudflare，cloudflared 缺失时从 Cloudflare 官方地址静默下载到用户数据目录；Tailscale 未登录时只打开登录页并轮询结果。

## 权限与边界

- Harness 插件没有单独的权限清单，安装后以当前用户权限运行；本插件只依赖宿主提供的 `subprocess` 服务。
- 只访问 `127.0.0.1:8300` 上的本地接口；不读取、不保存任何账号密钥。
- 会读取本机监听端口，并可能启动 cpolar / cloudflared / tailscale 子进程；隧道开启期间对应服务会暴露到公网。
- cloudflared 缺失时会从 `github.com/cloudflare/cloudflared` 官方发布地址下载可执行文件；不发送遥测。

## 验证情况

- 已验证：插件脚本与清单语法、补丁 YAML；用假上下文运行宿主入口可启动后端、通过健康检查、清理后释放 8300 端口；客户端入口能注册到输入框槽位并调用侧栏浏览器打开地址；管理台步骤 3 的自动准备面板没有任何 input/textarea/password 输入框；自动准备接口能在本机直接复用 cpolar / cloudflared。
- 未验证：在 DeepSeek Harness 内实际安装后的按钮渲染与右侧栏打开效果（本机无法通过 TRAE 调用 Harness 的 `plugin_manager`，需在 Harness 插件页安装后确认）；cloudflared 真实下载流程（本机已有 cloudflared，接口走的是复用路径，下载地址已确认返回 200）。

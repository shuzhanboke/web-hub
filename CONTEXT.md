# WebHub 当前进度

- 正在做：本机 Web 服务统一面板完成；单文件 exe 与 DeepSeek Harness 插件已交付
- 位置：D:\ai\自制ai应用\网站集成\web-hub，端口 8300，数据在 ~/.web-hub
- 关键决定：Python 标准库 HTTP + psutil；渠道一条龙自动准备，用户只负责账号登录
- 渠道策略：只展示 cpolar + Tailscale；Cloudflare 快速隧道在本机被边缘 404/429，命名隧道被其安全策略 403，已隐藏；ngrok/frp 未接入，已隐藏
- 验证结果：3018 上 cpolar 公网地址 200、Tailscale 地址 200，均已停止；Tailscale 改用 HTTP Serve 规避证书申请失败
- 插件：目录名 dsh-plugin，通过 ctx.subprocess 守护随包 onedir 后端，页面由宿主侧栏浏览器打开
- 一键准备：cpolar 未登录只打开官方登录页，登录后自动继续；未安装则打开下载页，不要求填 token/路径
- 交付状态：WebHub.exe 与插件 vendor 已用最新代码重打包，临时测试文件已清理
- 打包细节：单文件 exe 每次构建用新的解压目录（APPVER 时间戳），避免双击复用旧缓存；已验证解压内容、页面和扫描
- 注意：打包版在沙箱内读取 Tailscale 状态被系统拒绝，真实双击环境需再确认
- GitHub（exe 版）：https://github.com/shuzhanboke/web-hub（公开）
- GitHub（插件版）：https://github.com/shuzhanboke/web-hub-dsh（公开）
- DSH 导入格式：包根 package.json 声明 dsh.bundle.patch；添加插件可填 Git 地址、本地绝对路径或压缩包；插件仓库已补全 exports/icon/client inject，并实测 GitHub 安装成功


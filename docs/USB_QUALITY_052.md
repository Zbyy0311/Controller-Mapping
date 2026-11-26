# 0.5.2 USB 画质与 AirPlay 重启

本版在当前 Controller Mapping 目录修改；`E:/software/iphonemirror` 和参考源码目录始终只读。

## 使用和当前结论

- 运行 `Launch.cmd` 或 `release/0.5.2/win-unpacked/Controller Mapping.exe`。
- 在“设备连接 → 实时投屏”可以选择 USB 或 AirPlay。“重启 AirPlay”在 USB 模式也可用，只重启本应用附带的接收进程和发现注册，不重启 USB、映射后端或 Windows 网络服务。
- USB 保留“清晰优先”和“流畅优先”，增加“原生采集 · 实验”。切换 USB 采集模式前必须停止映射和投屏；原生采集启动和结束可能导致 USB 重新枚举。
- **USB 模糊尚未解决。** 0.5.1 的 LTRP 调整后，用户仍反馈“模糊，但操作正常”；没有将原生输出尺寸或助手的视觉判断当作画质已解决的证据。
- 原生 USB 路线已接入，但本机实际启动失败，未收到帧；不能声称其画质或与多指控制共存通过。

## 原生 USB 的实现和限制

原生采集复用 iPhoneMirror 的 QuickTime USB 通道，使用原组件的设备尺寸请求及自动解码。通过 C ABI 获取 full-range BT.709 NV12，再分离 UV 平面，沿既有 I420 通道传给 Electron。没有本地缩小或再次有损编码。目标 60 只限制读取/显示频率，不保证设备输出 60 FPS。

采集在独立子进程运行，stdin 关闭请求正常恢复设备配置；不强制杀死正在切换配置的采集进程。视频先启动，用户请求映射时才建立原 CoreDevice 多指认证会话。单独隐藏视频不会撤销映射持有的采集资源。上述生命周期有离线 fixture 覆盖，不能代替真机共存验证。

本机真实启动日志记录：libusb0 和 libusb1 均 `target_not_found`，UsbDk 返回 `LIBUSB_ERROR_NOT_FOUND`。没有进入采集、USB 配置切换或驱动安装阶段。

父节点为 `USB\\VID_05AC&PID_12AB\\0000811000123D090285401E`，使用 usbccgp，现有 `LowerFilters=AppleLowerFilter`；管理接口使用 WinUSB/AppleKmdfFilter。原项目 `AppleUsbDiscovery.cpp` 明确把 libusb0 上层过滤器与 AppleLowerFilter/AppleKmdfFilter 下层过滤器叠加判为不安全。其驱动安装器只快照 UpperFilters，不能据此认为安装时会自动清除冲突。**本轮不执行安装或修复驱动。** 新 host 会在激活前拒绝已知冲突组合。

原项目 DLL、libusb 用户态 DLL 和配置 helper 作为副本随当前包提供，ABI 18 已通过只读检查。内核驱动、驱动管理器、WPF、蓝牙输入不在启动路径中。配置 helper 按原 ABI 的要求与 worker EXE 同目录放置，原安装目录不参与运行。

## AirPlay 真机附近检查

接收器真实启动及两次重启均完成 Ready 握手，Windows 监听 15001/17001；重启后 USB 来源保持不变。局域网接口的 DNS 查询实际读到 `Controller Mapping._airplay._tcp.local.`，目标 `BooYusPC.local`、地址 `192.168.3.162`。这证明本机注册和回答查询，不等于 iPad 已能发现或成功投屏。

电脑已核对为 `192.168.3.162/24`、网关 `192.168.3.1`；用户报告 iPad 为 `192.168.10.26`。有线与 Wi-Fi 可以同网，但以上地址需要核对路由和 Wi-Fi 的子网配置。通常的 mDNS 发现不跨子网；重启接收器不能替代两端网络互通。没有断开 VPN、修改网卡、路由器或系统网络服务。

## 回归与证据边界

- Python 覆盖有界 native 进程协议、I420 数据转换、取消时保留恢复所有权、延迟建立触摸认证和已知过滤器冲突拒绝；现有映射、RS、USB broker 测试保留。
- Node 覆盖接收器重启、Ready 前退出、保留名称和质量、USB 路由不变、重复请求及退出时清理两个来源。
- TypeScript 和 Vite 生产构建通过。Playwright 检查桌面及窄窗口 UI；Browser 插件未提供，使用已有 Edge。预览页正确拒绝真实硬件操作；运行中仍可点 AirPlay 重启，USB 模式选择受保护。
- 实测发现安装包缺少 `pytun_pmd3/wintun/bin/amd64/wintun.dll`，已加入构建收集和离线包的哈希核对。
- 原生采集失败后，兼容 USB 曾恢复 `2266×1488`、约 58.6–60.1 FPS。随后画面中断，程序显示等待状态；未将历史帧称为直播正常。
- 本次重开工作台后 Windows 报告手柄未连接，启动真实映射被拒绝，没有声称映射已恢复，也没有主动发送测试触摸或切换 iPad 页面。

画质、UI、启动失败和 DNS 收据位于本机 Codex 可视化目录 `quality-airplay-052`。最终包的离线检查和 SHA-256 见本版 `verification.json` 与 `SHA256SUMS.txt`；离线结果不证明原生 USB 真机成功。

最终 Python 101 项、Node 50 项通过，包内源文件、运行库和闲置后端核对 54 项通过。最终包为 204,206,516 字节，SHA-256 为 `57119b5263ded3d0d83d607c89f907ba057c90067b5fc456e727480dccb50b78`。一次在打包尚未结束时并发启动验证发生 PyInstaller 归档打开失败，待打包进程退出后重试通过；最终收据针对已完成的包。

最终免安装包已实际打开，修正后的 frozen 后端接收兼容 USB `2266×1488` 帧（观测 56.6 FPS、帧龄 2 ms），原 AirPlay Ready 握手与端口也再次成功。当前手柄未连接，真实映射仍停用。没有把这次恢复当作 USB 清晰度改善或原生采集成功。

上游调查：[pymobiledevice3 PR 1764](https://github.com/doronz88/pymobiledevice3/pull/1764)，其 `SERVE_WEB_NOTES.md` 更正了“解码无报错等于画面清楚”的早期解释，并记录调整码率表未解除设备端压缩限制。该记录来自上游设备，本机没有测得当前流的协商码率。

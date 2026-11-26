# 原生 USB 与多指映射的软件共存适配

0.5.9 测试候选的最新软件实现、驱动确认边界和验证记录见 [WDM 共存测试候选](NATIVE_USB_WDM_059.md)。以下 0.5.7/0.5.8 内容保留为历史记录。

0.5.7 完成原生视频与多指映射的软件共存适配，0.5.8 进一步修复 UsbDk 的设备预检和配置查询。最新真机仍为 0 帧：采集接口需要配置 5，UsbDk 接管后实际使用配置 1，因此原生采集及多指共存尚未通过真机验收。当前结果和驱动回退状态见 [0.5.8 生命周期修复与真机结果](NATIVE_USB_LIFECYCLE_058.md)。

## 通道与所有权

原生视频仍由独立 worker 持有 iPhoneMirror Core 会话。项目内的 `ControllerMapping.Native.dll` 保留 ABI 18 视频接口，另提供版本 1 的 `cm_session_mux_*` 扩展。扩展只允许在现有 QuickTime 设备句柄上 claim 同配置的 mux 接口；不能为 HID 再执行一次 `libusb_open`，不能通过这个接口切换设备配置。

`native_mux_protocol.py` 实现设备侧 TCP-over-USB 复用，`native_mux.py` 在 worker 内提供有界的 loopback usbmuxd 服务。worker 发布的地址必须是 `127.0.0.1`，能力包含本次随机 token 和精确 UDID，后端拒绝远程地址、其他设备和失效的能力。

共享桥只服务本次目标设备。worker 的端口需要 token；标准 pymobiledevice3 客户端由后端生命周期内的本地 relay 接入。桥拒绝读取、保存或删除配对记录。原有配对记录在设备被接管前从目标设备的 Apple 配对文件读入后端内存，创建 Lockdown 时显式传入；worker 的拥有者管道只传 UDID 和 BUID，不传配对私钥。

`native_touch.py` 显式指定共享 usbmux 地址和现有配对，禁止自动配对和 Wi-Fi 回退。用户态隧道适配固定到 pymobiledevice3 11.49.1，保留该版本的 PyTCP 单隧道生命周期；没有替换全局 usbmux factory 或修改 `USBMUXD_SOCKET_ADDRESS`。HID 仍使用上游的媒体认证会话，避免报文发送成功但触摸被设备丢弃的假成功。

## 生命周期与失败行为

- 先完成原生设备接管并收到真实视频帧，再初始化同句柄 mux 接口；只有握手和本地 bridge 完成后才发布共享能力。
- 用户请求映射时才建立共享通道上的 Lockdown、CoreDevice 隧道和 HID 认证。单独开启视频不发送触摸。
- 关闭时先等待触点使用方释放 HID 和隧道，再关闭 relay、设备侧 mux 和原生采集，最后恢复正常 USB。
- 原生读取失败即撤销共享能力。缺少新扩展、mux 未就绪、设备不匹配、现有配对无效或会话关闭时，真实映射明确失败，不自动改用第二路 Apple 连接。
- bridge 与 relay 的关闭任务由拥有者保存，调用方取消不会遗弃底层清理。mux 读写有大小和超时限制，不能让读取等待长期堵住写入。

## 构建与离线验证

`native/iphonemirror-core/` 是项目内的 GPL-3.0 源码副本。参考源码 `E:/workspace/iphonemirror-input-fix/source` 和安装目录 `E:/software/iphonemirror` 均只读。来源、源码清单和产物 SHA-256 记录在 `vendor/iphonemirror/native-extension.json`。

使用项目内便携编译环境构建，不运行 Visual Studio 全局安装器或任何 USB 驱动安装器：

```powershell
npm run build:native
```

构建脚本检查源码与产物哈希，只有本地 DLL 与源快照一致才复用。新构建需通过原生离线 fixture；打包时把新 DLL 与既有用户态依赖一起复制到 `mirror-runtime`。旧的 `iPhoneMirror.Core.dll` 保留原始哈希，供版本对照，不修改原安装程序。

Python 专项覆盖本地真实 pymobiledevice3 客户端通过共享 bridge 枚举/连接、目标与能力校验、请求上限、私钥不离开后端、媒体认证的显式路由、正常/异常隧道清理，以及原生停止前先释放 HID 的顺序。设备侧协议另用双端 fixture 覆盖握手、TCP 数据和关闭/失败唤醒。

所有这些测试只使用本地 fixture；不安装驱动，不向 iPad 发送真实触摸。

2026-11-07 的 0.5.7 历史验证结果：Python 148 项、桌面 shell 52 项、原生 CTest 4 组、安装包检查 59 项全部通过。新增端到端软件 fixture 使用真实 pymobiledevice3 客户端，经过 relay、bridge 和实际设备侧协议引擎与独立的原始传输替身完成数据往返；异常停止 fixture 验证读写线程退出延迟时仍持有清理任务，不提前释放共享句柄。打包后的原生 worker 确认 ABI 18 / shared-mux 1，检查过程未枚举设备或启动采集。

0.5.7 阶段的桌面测试通过项目内 Playwright Electron 工作流运行（当时没有 Browser 插件），覆盖开发版和打包版：应用启动、窗口按钮、配置导入/编辑/保存、500 Hz 选择及应用重启保留、后端正常退出；页面和控制台错误均为 0。使用独立 userData。该阶段原有用户配置哈希未变，仍为 500 Hz；当时未关闭运行中的 0.5.5，也未安装新包。这是历史验证状态，后续已更新桌面版本。

0.5.7 软件适配阶段未安装 UsbDk，驱动配置与当时准备基线匹配。用户随后批准官方 UsbDk 的安装、测试及失败回退。2026-11-08 用户重启后，确认产品注册已移除、类过滤器已恢复，UsbDk 状态为 Stopped，当前 18 个 USB 设备栈均无 UsbDk 挂载；普通 Apple USB 连接和现有配对正常。停止的服务登记与驱动文件仍保留，本次未修改，不能把内核退出等同于所有安装痕迹均已删除。

0.5.7 历史交付物保留在 `release/0.5.7/`，历史原始日志位于本次聊天附件目录的 `native-coexist-build/`。当前版本为 `release/0.5.8/Controller-Mapping-0.5.8-Setup.exe`；`verification.json` 和 `SHA256SUMS.txt` 同目录保存软件检查和安装包哈希，当前原始日志位于 `native-lifecycle-fix/`。

## 仍需的真机验证

当前原生视频仍为 0 帧，先保留兼容 USB。后续需要新的可验证驱动方案，并在用户确认涉及系统的操作后继续以下验收；本轮不再重装驱动或重启试错：

1. 确认精确 iPad、正常 Apple 连接及现有配对，在原生采集期间收到真实视频。
2. 在视频不中断时验证共享 mux、CoreDevice 与 HID 媒体认证；设备可能不支持两条编码流同时运行，此项不能从离线测试推出。
3. 由用户在训练场景确认双摇杆/按键与触点释放；记录真实发送能力和帧率，不把 500 Hz 目标值当作 iPad 吞吐。
4. 停止后确认普通 USB 恢复，并检查重复启动/停止与异常拔线后的恢复。

设备没有连接、共享接口枚举成功、DLL 能加载或离线测试通过，都不是上述真机验收的替代。

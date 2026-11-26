# 0.5.9 原生视频与手柄映射测试候选

2026-11-08。软件已完成集成、构建与离线验证，并在用户批准后完成了精确 iPad 的临时 WDM 绑定和限时测试。**配置 5、共享 USBMux、现有配对和 CoreDevice 只读查询已在诊断中成功；原生视频仍为 0 帧，不能交付为“原生视频 + 手柄映射已可测试”的版本。**失败测试后已恢复 Apple 绑定，桌面快捷方式继续使用 0.5.8。

## 已实现

- libusb-win32 后端的视频与 mux 共用一个设备句柄、同一配置中的不同接口。读取可并行，写入有长度和总超时限制，短写与 USB 零长度包有明确处理；mux 关闭后恢复 DLL 的视频接口选择，再按顺序释放接口和设备。
- 画面输出移出共享 mux 的 asyncio 循环。积压只保留最新帧，输出线程不持有 Core/USB 资源，管道堵塞不会阻止 USB 清理。
- 仅在精确序列号、真实已启动 WDM 设备栈、服务状态、1.4.0.2 驱动版本以及固定 SYS/DLL SHA-256 均匹配时，允许 claim 前选择配置。配置来自同一句柄读到的视频与 mux 描述符，选择后再次执行 GET_CONFIGURATION。没有放宽 UsbDk 的配置校验，没有裸发 SET_CONFIGURATION。
- 激活辅助程序验证精确序列号，并订阅 WDM 的 `20343A29-6DA1-4DB8-8A3C-16E774057BF5` 设备接口；旧过滤模式的接口 GUID 不适用于 WDM。其版本和哈希随源码重新构建、打包。
- 激活期间临时设置该设备硬件键的 `InitialConfigValue=5`，使 WDM 在 START_DEVICE 时直接选择配置 5；观察到精确重新枚举后恢复原注册表值。原值与设备绑定一起保存在恢复快照，退出失败也尝试恢复。该设置影响后续启动策略，不代表视频握手已成功。
- 根据真机报文修复设备侧 mux v2 接收标记 `0xFACEFACE`、Apple 应答未定义的 TCP 保留位，以及主机数据报只使用 ACK 的约束；主机发出的标记仍为 `0xFEEDFACE`。回归夹具保留脱敏握手头，不包含配对密钥或业务载荷。
- 原生模式启动不依赖外部 Apple usbmuxd。设备发现通过现有 hub 只读核对真实序列号；映射通过拥有者的共享 mux 验证现有配对、开发者模式、CoreDevice 隧道与媒体认证。没有私钥写入测试记录，没有另外打开 Apple USB 会话。
- 界面识别原生设备驱动时自动选择原生采集；开发者模式尚未读取时显示“映射时检查”，不会假报已开启。
- 映射时每秒在 backend 日志记录视频计数/FPS/帧年龄，以及主机采样、发送 P50/P95。500 Hz 仍是采样目标，记录不代表 iPad 触摸吞吐或游戏端到端延迟。

## 驱动候选与恢复

候选为官方 [libusb-win32 1.4.0.2](https://github.com/mcuee/libusb-win32/releases/tag/release_1.4.0.2)。保留原 INF、CAT 和架构子目录。官方样例 INF 的硬件 ID 不匹配 iPad；没有修改 INF 或加入自签证书。用户已批准用 DiInstallDevice 在这一个设备的信息集中显式选择原包的 `LIBUSB_WIN32_DEV_NEW` 节点。真实绑定和后续恢复均已成功；这仍不是视频兼容性通过的证据。

目标仅为 `USB\VID_05AC&PID_12AB\0000811000123D090285401E`。准备工具是 `scripts/native-wdm/wdm_driver.py`，默认仅 prepare，install/restore 必须同时提供 `--execute`、精确 UDID、准备快照及其 SHA-256；执行还会核对源码、原驱动和候选包哈希，并拒绝运行中的旧内核驱动、其他 libusb0 设备或仍开启的工作台。

切换会暂时替换这台 iPad 的 Apple USB 父设备绑定，并移除这个父节点上的 AppleLowerFilter；不改全局 USB 类过滤器，不改其他 USB 设备，不自动重启。WDM 驱动持有整台 iPad 后，普通 Apple USB 连接会暂时不可用。捕获结束只恢复设备运行配置，恢复 Apple 连接须使用准备好的 restore。

原绑定 `oem36.inf` / Apple 538.0.0.0、设备过滤属性及既有停止的 libusb0 服务登记已保存；Apple 驱动包已通过 pnputil 只读导出备份。安装或设备栈验证失败时，工具尝试恢复明确的原 Apple 节点和过滤属性。如果 Windows 要求重启、内核驱动未退出或恢复未核实，将报告需要人工处理，不能承诺无需重启。不会把“已改回注册表”当作内核回退成功，也不会删除仍在使用的驱动文件。

## 已完成的软件验证

- Python：217 项通过。
- 原生 CTest：9 组通过，包括真实传输实现配合假 libusb0 API 的同句柄、配置选择、并发读取及释放顺序回归，以及启动配置临时值的恢复。
- 桌面通信：52 项通过。
- 安装包：60 项检查通过，含后端源文件内容哈希、原生源码/产物、辅助程序、打包版本及仅加载运行库检查。
- 开发版和打包版 Electron：窗口控制、配置编辑/保存、500 Hz 保存与重启、正常退出通过；使用独立 userData，无真实触摸。
- 原生设备 UI fixture：原生设备自动选 native、普通设备保持 sharp，并核对点击启动发送的精确参数。Browser 插件不可用，使用项目内 Playwright 和已安装 Edge；截图和零页面/控制台错误记录在聊天附件。
- hub 只读描述符：本机正常 Apple 连接活动配置为 3；正常描述符有配置 1–4，没有原生 FF/2A 接口。这不等于原生激活失败，配置 5 需要激活后再核验。

## 本轮真机结果与剩余阻塞

目标为 iPad mini 6 / iPad14,1 / iPadOS 27.0。已批准的 WDM 试验没有使用 UsbDk，没有叠加旧 libusb0 过滤驱动；所有试验均未打开 HID、未发送触摸。

- 激活请求发生了精确移除/重新到达。内核启动后及采集句柄打开时均读到活动配置 5，视频接口 2、mux 接口 1。
- 独立限时端点诊断使用同一已审核设备句柄，mux OUT `0x04` / IN `0x85` 完成版本握手。修复上述协议兼容问题后，项目真实 `NativeMuxBridge` / `NativeMuxRelay` / `pymobiledevice3` 完成了现有配对与 TLS 服务查询。
- 同一共享通道建立了项目 `_explicit_tunnel`，读取 CoreDevice 显示信息成功；设备报告 `backlightState=activeOn`，开发者模式为 true。该诊断没有创建 HID 或媒体认证会话，不代表视频编码与触摸共存已经通过。
- 视频 IN `0x86` / OUT `0x05` 仍超时，未收到 PING，所有视频样本/帧均为 0。亮屏解锁即时测试、显式 alt 0、重置视频端点管道、先完成共享配对、官方 usbmuxd 形式的模式请求，以及用户手动重启 iPad 后，均没有恢复视频。GET_MODE 响应在实际激活前后从 `3:3:3:0` 变为 `5:3:3:0`。无效模式请求变体已从正式 helper 源码撤回。
- 采集内部恢复请求未观察到完整重新枚举；随后使用已准备的外部 restore 恢复了 Apple `oem36.inf` / `usbccgp` / `AppleLowerFilter`，libusb0 与 UsbDk 内核服务均为 Stopped，设备未标记需要 Windows 重启。不能把内部恢复超时隐藏为一次完整的成功会话。
- 本机还有火绒设备监控过滤器 `hrdevmon`。已核对其厂商和签名，但没有找到指向本次 iPad 的拦截证据，不能据此归因为火绒，也未更改安全软件设置。

证据在本聊天附件目录 `native-coexistence-delivery/`：`native-video-initial-result.json`、`native-endpoints-result.json`、`native-mux-lockdown-result.json`、`native-shared-coredevice-result.json`、`native-video-ipad-reboot-result.json` 及相应恢复日志。`scripts/native-wdm/probe_endpoints.py` 仅供明确执行的限时诊断，不是应用自动安装入口，运行后仍须外部恢复 Apple 绑定。

下一交付门槛仍是收到真实原生视频，并在同一捕获拥有者中完成共享通道检查；不能用独立 mux 诊断代替打包应用的联合验收。在此之前不把 0.5.9 候选替换成桌面的可用版本，也不要求用户反复启动必然失败的原生模式。视频恢复后，用户再测试训练场景的双摇杆/组合键、持续画面、F8 停止、触点释放及真实游戏响应。

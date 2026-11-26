# GitHub 原生 USB 与 Android 适配评估

日期：2026-11-08（北京时间）。本轮完成 GitHub 一手资料检索、固定提交的源码核对和本项目静态审计；没有修改系统驱动、安装 ADB、启动手机会话、发送触摸或重新打包。目标是保留 iPad 功能，同时评估小米、vivo、OPPO 等 Android 设备；华为不在本次范围。

## 当前能力和结论

- 0.5.8 仍只实现 iPad 的连接与真实输出，尚未实现 Android 支持。
- 现有配置、手柄输入、双摇杆/按键映射、触点调度和视频画布有复用基础。Android 需要新增连接、视频和触摸适配；不能仅修改设备名称或增加一个界面选项。
- 推荐以官方 scrcpy 的固定版本服务端为 Android 音视频及控制基础，接入本项目现有映射引擎。QtScrcpy 可参考其键位映射设计，无需迁移整个 Electron 界面。
- iPad 原生采集已有公开实现，但本机的原生视频仍为 0 帧。检索结果没有提供可直接用于本机、同时证明视频与多指共存的替换方案。

## “冲突”需要区分的两件事

**已实测的阻碍是配置不匹配。** iPad 激活后出现包含 QuickTime 采集接口的配置 5，官方 UsbDk 1.0.22 接管后，真实 `GET_CONFIGURATION` 返回 1。0.5.8 因此停止，而不是在错误的端点上继续读取。证据见 `NATIVE_USB_LIFECYCLE_058.md` 与本轮日志目录中的 `native-live-result.json`。

**另一件是候选驱动组合的兼容风险。** 当前 iPad 父设备有 `AppleLowerFilter`；本地及上游代码均拒绝将旧 `libusb0` UpperFilter 与 `AppleLowerFilter` / `AppleKmdfFilter` 叠加。本机没有执行这一组合试验，不能把它说成已发生的系统故障，也没有证据将问题归因于火绒过滤器。

2026-11-08 用户重启后，已确认 UsbDk 为 Stopped，当前 18 个 USB 设备栈无 UsbDk 挂载；正常 Apple USB、现有配对及开发者模式查询通过。停止的服务登记和驱动文件仍保留。该回退结果与“原生采集已修复”是不同结论。

## GitHub 项目核对

以下 SHA 为本次通过 GitHub API 读取的默认分支提交，不把 README 功能说明视为本机硬件验收。

| 项目 | 固定提交 | 可复用内容与实际限制 |
|---|---|---|
| [RayrenSX/iPhoneMirror](https://github.com/RayrenSX/iPhoneMirror/tree/eceab25e7c8a50beaefa0afb124be2e17a2dd14d) | `eceab25e7c8a` | 本项目原生核心同源，支持 Windows QuickTime 路径；[驱动清单](https://github.com/RayrenSX/iPhoneMirror/blob/eceab25e7c8a50beaefa0afb124be2e17a2dd14d/docs/DRIVER_DEPENDENCIES.md)仍使用 libusb0 1.2.6.0。最新源码仍检查 Apple 过滤器的不安全叠加，换成上游应用不等于解决本机问题。 |
| [elghifari/USBMirror](https://github.com/elghifari/USBMirror/tree/3fca10f1654a814285cf66e2186108be383a053e) | `3fca10f1654a` | Windows 原生采集前端，保留同类捕获核心和过滤驱动；[验证记录](https://github.com/elghifari/USBMirror/blob/3fca10f1654a814285cf66e2186108be383a053e/VALIDATION.md)明确区分视频观察与尚未完成的真实驱动安装/卸载验收，没有本应用多指共存证明。 |
| [chotgpt/quicktime_video_hack_windows](https://github.com/chotgpt/quicktime_video_hack_windows/tree/9e67447e5746fd30930ef43c9101da1da2cd3b1c) | `9e67447e5746` | QuickTime 协议和 Windows 视频实现参考；[README](https://github.com/chotgpt/quicktime_video_hack_windows/blob/9e67447e5746fd30930ef43c9101da1da2cd3b1c/README.md)要求驱动并说明 Apple 驱动兼容问题。 |
| [danielpaulus/quicktime_video_hack](https://github.com/danielpaulus/quicktime_video_hack/tree/d81396e2e7758d98c2a594853b64f98b54a8a871) | `d81396e2e775` | QuickTime USB 协议及离线样本参考，README 未提供可直接采用的 Windows 支持。 |
| [Genymobile/scrcpy](https://github.com/Genymobile/scrcpy/tree/a60891aea193d92e7e5c3942700eca63f9d19a5f) | `a60891aea193` | 推荐 Android 基础：USB/网络视频与控制，不要求 root；服务端按 pointer id 管理触点，[PointersState](https://github.com/Genymobile/scrcpy/blob/a60891aea193d92e7e5c3942700eca63f9d19a5f/server/src/main/java/com/genymobile/scrcpy/control/PointersState.java)上限 10 个。 |
| [barry-ran/QtScrcpy](https://github.com/barry-ran/QtScrcpy/tree/b018bec82cc32113cfd13e4ca7e0f198d71c69ef) | `b018bec82cc3` | 参考自定义键位与多触点设计；核心推荐仍选固定版本的官方 scrcpy 服务端，保留现有 Electron 产品界面。 |

原始仓库元数据、提交及下载源码快照保存于本次聊天工作目录的 `github-platform-research/`，不包含安装程序执行结果。

## iPad 原生路线剩余条件

[微软 USB 配置说明](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/configuring-usb-devices)与 [libusb Windows 限制](https://github.com/libusb/libusb/wiki/Windows#known-restrictions)说明了常规 WinUSB/KMDF 配置切换的限制；不能把改用 WinUSB/libusbK 当作已证实的配置 5 修复。

微软另有 [Usbccgp 选择非默认配置](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/selecting-the-configuration-for-a-multiple-interface--composite--usb-d)的文档，可作为下一轮候选研究，但还需要解决激活顺序、精确设备的配置选择、视频接口的可访问驱动绑定和正常连接恢复。它涉及设备配置/重新枚举，不是现有代码中已经实现的不改系统修复，也不能承诺无需重启。

另一候选是支持配置切换的 libusb0 路线，但必须先解决本机 Apple 过滤器组合，并补齐该后端的共享 mux。现有 `CaptureSession.cpp` 的 legacy 后端明确不支持 mux 扩展，不能把只出视频当作原生投屏和多指映射全部成功。更换驱动的实际效果仍需单独方案和真机验收。

## Android 接入边界

1. **设备与路由。** 在 `backends.py`、`service.py` 和 `ui/types.ts` 引入明确的平台、设备 ID、系统版本与能力。iPad 继续走原路由，Android 使用明确 ADB serial；旧的 UDID 请求保持兼容，禁止自动选另一台设备。Android 档案不覆盖已有 iPad 配置。
2. **会话与视频。** 参考 `usb_broker.py` 的视频/触摸独立生命周期，增加 Android 会话拥有者。官方服务端与自有客户端必须固定一致版本；[开发文档](https://github.com/Genymobile/scrcpy/blob/a60891aea193d92e7e5c3942700eca63f9d19a5f/doc/develop.md)明确其内部协议不保证跨版本兼容。视频单独解码成已有 I420 帧协议，保持有界缓冲、尺寸/旋转信息和旧帧失效行为。
3. **触摸适配。** 现有 `TouchBackend.send(contacts)` 可新增 Android 实现，把稳定 contact identity 转换成 DOWN/MOVE/UP。现有 5 指映射可先保留；需要维护按下状态、复用 ID 前抬起、停止和失败清理，不能用多次单点 `adb shell input tap/swipe` 替代持续多指。现有 HID 坐标有 0..65535 范围及方向变换，接入 scrcpy 前必须明确转换为当前屏幕坐标，避免重复旋转。
4. **界面与校准。** 保留双摇杆、按键和实时视频画布，增加 Android 检测、USB 授权与控制能力提示。按设备保存屏幕布局；旋转、分辨率变化及刘海/黑边不能直接沿用 iPad 的像素坐标。
5. **验收。** 先做协议编码、触点状态和断连清理的离线验证，再用实际机型验收视频、双摇杆与按键同时操作、触点释放、旋转和停止恢复。离线测试通过、服务端支持 10 指和应用配置 500 Hz，都不能推出手机已实现相同触摸吞吐或游戏延迟。

scrcpy 的 [手柄透传](https://github.com/Genymobile/scrcpy/blob/a60891aea193d92e7e5c3942700eca63f9d19a5f/doc/gamepad.md)模拟的是系统手柄；本产品的屏幕键位映射仍要通过上述触摸适配实现。

## 多品牌覆盖范围

小米、vivo、OPPO 及其他标准 Android 设备按实际 ADB、视频编码与事件注入能力检测，品牌只作为目标覆盖列表，不作为已通过的兼容认证。首轮使用 USB 调试和明确授权，可能需要设备厂商的 ADB 驱动。[scrcpy README](https://github.com/Genymobile/scrcpy/blob/a60891aea193d92e7e5c3942700eca63f9d19a5f/README.md)说明部分小米机型另需开启 USB 调试安全设置，并可能需要重启手机生效，不能承诺所有品牌首次接入都零配置、零重启。

本轮只有研究和静态审计，未接入或测试任何 Android 真机，0.5.8 的功能范围没有因此改变。

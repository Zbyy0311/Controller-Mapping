# 2026-11-11 USB 投屏中断复核与修复

## 目前能够确认的事实

- 用户补充：画面中断后，Windows 仍能实际读取、导入 iPad 照片。这证明文件传输通道可用，不能把现象统称为“整条 USB 连接中断”。
- 本轮只读检查：三个 Apple USB PnP 节点均为 `OK`；`Apple Mobile Device Service` 运行，PID 8524 监听 `127.0.0.1:27015`；同一时间 `.venv/Scripts/python.exe -m pymobiledevice3 usbmux list` 返回 `[]`。
- 文件传输使用 WPD/PTP 接口；兼容 USB 投屏依赖 usbmux、CoreDevice 隧道和 ScreenStream。前者可用与后者失效可以同时发生。
- 历史记录 `artifacts/usb-ab-controlled-r1-off.json`：11.4 秒内收到 408 帧，随后视频接收任务结束，`decode_errors=0`。`artifacts/usb-ab-leg4-on.json` 则记录后续 `DeviceNotFoundError`。这是两次运行的记录，不能当成精确连续的断开时间线。

目前能定位到 Apple 视频/调试通道或其会话失效；尚未证实是 iPad 的 lockdownd/usbmuxd 卡死，也没有获得首次故障瞬间的设备端崩溃记录。

## 对 Claude 报告的修正

原始报告保存在 `docs/BUG-usbmux-device-not-found-2026-11-11.md`。

1. 当前源码的 `CoreDeviceMediaSession.__aenter__` 已捕获 `BaseException`，并非遗漏了 `CancelledError`。仍需处理被取消时尚未完成的资源建立与清理。
2. 当前心跳已有 `phase != error` 判断，不会单靠心跳把致命错误改成 `waiting`。实际缺陷是旧帧回调仍可把状态改回 `streaming`，以及已失败会话仍被缓存。
3. 原清理各段允许 2+3+4 秒，而 broker 对兼容会话只等 8 秒；超时后会丢弃引用，但内部 shield 的清理可能仍在运行，下一次打开会与上一次清理重叠。
4. PnP 正常、配对记录存在、重启 iPad 后恢复，不能单独排除所有线材、驱动或主机软件问题。用户验证照片可读，进一步缩小到视频/调试通道，但仍不等于确认设备端守护进程是根因。
5. 报告要求每个清理阶段可等 5 秒，同时又要求总清理 5 秒，二者不相容。实际按阶段记录并保留整个清理任务的所有权，超时也不得放行重开。

## 本轮修复

- 致命错误立即使媒体会话失效，拒绝迟到帧与旧映射令牌；手动重新开始创建全新会话。
- 停止、异常和退出统一经过同一清理任务；外层等待超时不会取消或丢弃内部清理，也不会允许另一个隧道抢先打开。
- 建立中的会话先收到关闭请求，在安全检查点回滚；必要的取消仍必须等其清理完成。
- 保留首次错误、末次视频管线快照和只读连接诊断；收到过画面与首帧前失败分别提示。
- 退出时先释放映射，再关闭视频和后端；清理仍在进行时保留后端并允许再次退出，已结束但失败的清理会记录错误，不会把应用永久卡在退出状态。
- 连接前只做一次有超时的预检。Windows 有所选 iPad 但 usbmux 为空时，明确提示 Apple USB 视频/调试通道未枚举到设备；解锁、重插无效后才建议重启 iPad。
- 不根据“暂时无新画面”自动重开会话，不自动重装驱动、重启 Apple 服务或高频重试。

## 验证边界

0.5.11 为独立修复候选，入口为项目根目录的 `Launch-USB-Fix.cmd`。原 `Launch.cmd` 和正在运行的 0.5.10 保持原入口；停止映射和投屏并退出旧版后，再手动启动候选版，避免两个版本同时访问设备。

测试使用假媒体、假 usbmux 与可控清理任务，覆盖 50 次快速启停、连接中取消、失败后重连、清理超时与迟到回调。完整 Python 测试 `256 passed`；桌面通信与退出测试 `58 passed`；`npm run build` 通过。日志存放在 `artifacts/usb-session-fix-20261111/`。

`npm run package:win` 成功；`node scripts/verify-release.mjs` 的 60 项离线检查通过，确认包内脚本、冻结后端及源码凭据一致。另已检查冻结归档包含新增的 `controller_mapper.usb_diagnostics`。安装包与免安装目录位于 `release/0.5.11/`；`verification.json` 和 `SHA256SUMS.txt` 同目录保存。以上检查没有打开 iPad 会话或发送触摸。

14:59:52（北京时间）只读连接快照再次确认 `usbmux=[]`、所选 Windows USB 设备仍存在、AMDS 运行、27015 监听及配对记录存在；详见同目录 `live-connection-snapshot.json`。没有开启视频或触摸会话。

本轮未执行真实设备 50 次启停、拔线重插或 30 分钟投屏。修复处理的是已确认的软件生命周期缺陷；首次画面中断的完整根因及设备长期稳定性仍需新版本真机记录证明。

## 后续现场恢复检查

桌面入口已按用户要求指向 0.5.11，并确认当前主程序及其冻结后端均来自 0.5.11。

再次检测不到设备时，Windows 的原 Apple USB 节点已不在场；同一父集线器、同一物理端口出现“未知 USB 设备（设备描述符请求失败）”，问题代码为 43。用户确认数据线保持连接，但尚未重启 iPad。

用户随后拔线、重启并解锁 iPad、重新接线。15:43:44 的检查确认三个 Apple USB 节点重新正常，Code 43 消失；但 usbmux 仍为空，0.5.11 自带后端的 `detect` 仍返回 `devices=[]`。因此，当前不能声称重启 iPad 已完全恢复连接。

之后仅重启一次 Apple Mobile Device Service（PID 8524 → 8672），服务恢复 Running、27015 正常监听，设备表仍为空。驱动检查为 Apple `oem36.inf` / 538.0.0.0 / WINUSB，libusb0 与 UsbDk 均停止；只读描述符探测核对了目标序列号，活动配置为 3。

最后，对所选 iPad 的 MI_01 接口执行一次定向 `pnputil /restart-device`。Windows 返回 **3010：需要重启系统才能完成配置操作**；随后三次有间隔的设备枚举仍为空。

当时待办：保存工作并重启 Windows，完成该接口重新初始化，再核对 PnP、usbmux、冻结后端检测和实际首帧。该阶段尚未验证恢复成功，没有安装驱动、修改过滤栈、删除配对记录或发送触摸。

证据与续查状态保存在 `artifacts/usb-session-fix-20261111/recovery-checkpoint.json`，同目录有重启 iPad 后、重启 Apple 服务后和重启接口后的原始结果。

## Windows 重启后的真机验证

用户完成 Windows 重启，系统启动时间为 2026-11-11 15:56:39（北京时间）。16:03:27 的只读检查确认三个 Apple USB 节点正常，Apple 服务正常监听，`usbmux` 重新列出目标 iPad 的 USB 记录。该结果说明主机重启后通道恢复，但不能单独证明之前首次断流的完整根因。

随后使用 **0.5.11 安装目录内的冻结后端与 app.asar 中的 USB 客户端**验证真实视频；没有创建 HID 或发送触摸。

| 检查 | 结果 |
|---|---|
| 冻结后端检测 | 正确返回目标 UDID、iPad14,1、iPadOS 27.0、开发者模式开启 |
| 第一轮首帧 | 2.931 秒，2266×1488，真实 I420 像素负载 5,125,632 字节 |
| 第一轮连续接收 | 首帧后持续 60 秒，共接收 1217 帧，无致命错误 |
| 第一轮停止 | 103 ms；cleanupPending=false，cleanupFailed=false |
| 手动停止后的新会话 | 等待 2.5 秒再重开；1.058 秒收到首帧，继续接收 10 秒，共 219 帧 |
| 第二轮停止 | 97 ms；cleanupPending=false，cleanupFailed=false |

设备当前画面下观测约 20 fps，不是固定运动场景的 60 fps 性能验收。结果覆盖真实 USB 收包、HEVC 解码、loopback 像素传输及两次会话清理；未覆盖桌面渲染、真实游戏触摸、多轮快速启停或 30 分钟稳定性。

详细凭据：`artifacts/usb-session-fix-20261111/post-windows-reboot-video.json` 与 `.log`；停止后的设备枚举保存在 `post-video-connection.json`。当前可以确认检测与视频接收已恢复，长期断流是否完全消除仍需持续使用验证。

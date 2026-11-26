# 0.5.11 投屏中断复核：先断 CoreDevice 隧道，后报 RTP EBADF

2026-11-11。用户报告 0.5.11 再次中断，并确认当时只运行 USB 投屏，没有启动手柄映射。

## 本次现场事实

保存的完整日志：`artifacts/usb-session-fix-20261111/backend-recurrence-rtp-bad-fd.log`。

日志顺序如下：

1. `pymobiledevice3.remote.userspace_tunnel` 报 `userspace tunnel transport closed ...; tearing down`。
2. `RemotePairingTcpTunnel` 报 `got connection reset in tun-read-...`。
3. 媒体接收报 `USB RTP 视频接收已结束：OSError: [Errno 9] Bad file descriptor`。
4. broker 才开始清理本应用会话，约 10.4 ms 结束。
5. 随后 usbmux 查询成功，但设备列表为空；再次启动在预检处失败。

断流快照中：

- `decoded_frames=5155`，`decode_errors=0`，最近解码速率约 59.7 Hz。
- `tunnel_open=false`，RTP 接收任务已经结束，订阅没有等待关键帧。
- Windows 的三个 Apple USB 节点仍正常，主设备最后一次到场时间仍为 15:56:44；未观察到与故障对应的物理移除或重新枚举。
- 旧 Apple Mobile Device Service 的 PID 5180 在故障前后保持运行并监听 27015；未找到该进程在故障时崩溃的事件。

因此，**Bad file descriptor 是外层传输死亡、隧道关闭后，接收端使用失效套接字的结果；当前证据不支持把它当作首次故障原因，也不支持归因于 HEVC 解码或映射。**

## 与上一次验证的关系

Windows 重启后，确实完成了 60 秒视频接收和一次短重连；相应凭据仍有效，但不能代表持续运动场景的长期稳定性。此次复发说明 0.5.11 尚未解决首次断流的完整根因。

## 当前最具体的候选原因

主机上的 Apple USB/mux 或 CoreDeviceProxy 会话失效。当前运行的旧 AMDS 为 538.0.0.14；电脑已安装的官方 Apple Devices 包含 560.60.2.13 的用户态 mux 组件，但故障时并未由它处理 27015。这是值得对照的组件差异，**还不是已证实的兼容性故障**。

缺少 keep-awake 或没有配套音频会话，可能影响闲置锁屏或媒体策略；本次没有证据表明它们能导致 usbmux 设备表消失，故未据此增加唤醒、音频或自动重试补丁。

## 本轮主机操作及结果

- 已保存原服务状态；临时停止旧 Apple 服务，尝试启动已安装且签名有效的新版 Apple USB 后台。
- Windows 拒绝直接启动 Store 包内的后台 EXE。没有修改访问权限、复制 EXE 绕开包机制或改注册表。
- 已恢复原 Apple Mobile Device Service，PID 22108，仍为自动启动；当前监听 27015。设备表仍为空。
- 已通过注册的 Windows 应用别名启动官方“Apple 设备”应用，等待核对其是否能看到 iPad；其后台未接管 27015。
- 没有安装驱动、修改过滤栈、删除配对记录或发送触摸；没有再次重启 iPad/Windows。

## 后续需要的证据

先核对官方“Apple 设备”的检测结果。如果官方应用同样无法检测，再考虑换一个电脑直连 USB 端口（最好换到另一个主控制器）做一次恢复与对照，或通过官方流程启用/修复已安装的 Apple 后台。新一轮连续投屏需要同时保留带时间的主机 mux 关闭记录及设备日志，才能区分主机 USB 错误、服务内部主动移除与设备端主动关闭。

当前未宣布根治，也没有把报错提示改动当作修复交付。

## 官方应用提示与 Apple 组件变更

用户随后提供官方应用截图，提示“已检测到 iPad，但未能正确识别”。这只证明发现了设备，不能当作已成功读取设备信息的证据。截图保存为 `artifacts/usb-session-fix-20261111/official-apple-device-unrecognized.png`。

用户确认其间更改了 Apple 组件，但没有在更改后重启 Windows。Windows Installer 日志显示：16:59:18 旧 `Apple Mobile Device Support 17.0.0.21` 被成功卸载；随后 `AppleMobileDeviceProcess.exe` 560.60.2.13 启动，PID 8156 监听 27015。此时旧 AMDS 服务已不存在，不能继续按旧服务状态判断当前通道。

17:00–17:01 的 System 日志确实记录了目标 `USB\VID_05AC&PID_12AB&MI_01\A&376B39E7&2&0001` 的用户模式驱动宿主终止/设备离线（10110、10116）。这些事件发生在本次组件变更之后；15:56–16:20 区间未查到相同事件，故不能用它们解释更早的 0.5.11 断流。

17:01:23 后该接口重新到场，随后直接读取成功：usbmux 列出目标 USB 设备，lockdown 返回 iPad14,1 / iPadOS 27.0 / HostAttached=true / 开发者模式开启。当前仍使用 Apple 538.0.0.0 驱动，新旧后台并非同时占用 27015。

在上述新后台下开始一轮受控的 5 分钟视频检查，沿用 **未修改的 0.5.11 冻结后端与包内客户端**，不启动映射、不发送触摸；结果写入 `artifacts/usb-session-fix-20261111/modern-apple-video-5min.json` 与 `.log`。该检查用于评估环境变更后的行为，不是额外的应用代码修复。

## 新后台下的 5 分钟结果

17:06–17:11 的检查通过：

| 项目 | 结果 |
|---|---|
| 连续视频 | 首帧后 300.02 秒，17989 帧，2266×1488 |
| 帧率中位数 | 60.1 fps；采样画面有 60 个不同像素哈希，确认内容持续变化 |
| 解码错误 | 0 |
| 第一轮停止 | 93 ms，清理无挂起、无失败 |
| 重新连接 | 1.413 秒收到首帧，随后 10.01 秒收到 602 帧 |
| 第二轮停止 | 112 ms，清理无挂起、无失败 |
| 停止后设备枚举 | 目标 iPad 仍在 usbmux USB 列表中 |
| Apple 后台 | 560.60.2.13，PID 8156 全程保持，监听 27015 |
| 新驱动崩溃事件 | 检查期间未查到新增 UMDF 10110/10116 |

冻结后端 SHA-256 与原 0.5.11 源码凭据一致，没有通过本轮改应用代码获得这一结果，也没有新装驱动或修改其过滤栈。凭据为同目录 `modern-apple-build-scope.json`、`modern-apple-validation-summary.json`、`modern-apple-after-video.json`。

**目前结论：更换 Apple 组件后的当前环境已恢复设备检测和连续视频接收，这轮没有复现断流。**这不能证明旧 AMDS 是唯一根因，也不等于长期根治；桌面渲染、真实触摸、30 分钟以上持续使用仍未在本轮验证。测试连接已经正常释放，可回 Controller Mapping 重新检测设备并开启投屏。

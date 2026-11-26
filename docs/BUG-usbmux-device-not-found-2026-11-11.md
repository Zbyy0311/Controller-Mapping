# 缺陷报告：USB 会话反复启停后 iPad usbmux 失联（DeviceNotFoundError）

- 报告日期：2026-11-11
- 应用版本：0.5.10（`release/0.5.10/win-unpacked`）
- 严重程度：高（USB 投屏与映射完全不可用，只能重启 iPad 恢复）
- 状态：现场已恢复，根因未确认，需修复与加固

## 1. 摘要

在兼容 USB 路径（CoreDevice ScreenStreamServer，HEVC over USB）下，反复启动/停止 USB 投屏、或在投屏中断后重连，会让 iPad 的 usbmux/CoreDevice 通道失联。此时：

- Windows 仍能枚举 Apple USB 复合设备和 usbmux 接口，驱动无错误；
- `Apple Mobile Device Service` 正常运行并监听 `127.0.0.1:27015`；
- 但 `pymobiledevice3 usbmux list` 返回 `[]`；
- 应用报 `DeviceNotFoundError: Device not found: usbmux has no device matching udid 00008110-00123D090285401E over USB`；
- 拔插数据线、重启 AMDS、关闭所有应用进程、重启 USB 设备均无效，**只有重启 iPad 能恢复**。

当天已多次复现。此前 LTRP A/B 测试中也出现过投屏约 40 秒后断开、随后 usbmux 为空、重启 iPad 才恢复的情况。

## 2. 环境

| 项目 | 值 |
|---|---|
| 主机 | BooYusPC，Windows 11 Pro 10.0.22631 |
| iPad | iPad14,1，iPadOS 27.0（Build 24A437），UDID `00008110-00123D090285401E` |
| 应用 | Controller Mapping 0.5.10，Electron 45.2.1 |
| 后端 | Python 3.14.7，PyInstaller 冻结后端 |
| pymobiledevice3 | 11.49.1 |
| PyAV | 19.0.2 |
| Apple 驱动 | `appleusb.inf` 538.0.0.0，设备无错误码 |
| Apple 服务 | 服务名 `Apple Mobile Device Service`（注意名称含空格，不是 `AppleMobileDeviceService`），监听 27015 |
| 配对记录 | `C:\ProgramData\Apple\Lockdown\00008110-00123D090285401E.plist`（2026-11-01） |

## 3. 用户影响

- 应用无法建立 USB 会话，USB 投屏、触摸映射全部不可用。
- 普通用户无法自行恢复：重装应用、重启服务、换口拔插都无效，必须重启 iPad。
- 错误信息只说明“找不到设备”，没有指出是 iPad 侧 usbmux 失联，也没有给出重启 iPad 的指引。

## 4. 现场证据（2026-11-11）

### 4.1 失联期间

```
pymobiledevice3 usbmux list  ->  []
```

Windows PnP（`Get-PnpDevice -PresentOnly`，VID_05AC）：

```
Status OK  WPD         Apple iPad                    USB\VID_05AC&PID_12AB&MI_00\...
Status OK  USBDevice   Apple Mobile Device USB Device USB\VID_05AC&PID_12AB&MI_01\...
Status OK  USBDevice   Apple Mobile Device USB Composite Device USB\VID_05AC&PID_12AB\0000811000123D090285401E
```

- 三个设备 `DEVPKEY_Device_ProblemCode` 均为 0。
- usbmux 接口（MI_01）绑定 `WINUSB`，Provider 为 `Apple, Inc.`，版本 538.0.0.0，属正常驱动栈。
- `Apple Mobile Device Service` 运行中，`netstat` 显示 27015 由其监听。
- 配对记录存在且 UDID 匹配。
- 已执行但无效的恢复动作：
  - 重启 `Apple Mobile Device Service`（新旧进程 PID 均正常监听 27015）；
  - 结束全部 `Controller Mapping` 进程；
  - `pnputil /restart-device` 重启复合设备（返回“需要重启系统才能完成”，MI_01 于 14:06:56 重新枚举，usbmux 仍为空）；
  - 拔插数据线（多次）。

### 4.2 恢复过程

- 14:09:07：后台轮询曾短暂看到设备一次；
- 14:09:14：`lockdown info` 立即报同样的 `DeviceNotFoundError`；
- 14:09:21–14:09:57：轮询全部为空（iPad 重启过程中）；
- 14:10:43 起：稳定出现设备；
- 14:11 左右：`pymobiledevice3 lockdown info --udid ...` 成功，返回 `HostAttached: true`、`ProductVersion 27.0`，说明 iPad 重启后 usbmux/lockdown 完全恢复；
- 14:11:35：重新启动 0.5.10 应用；重启后的投屏尚未复测（本报告完成时）。

## 5. 复现步骤（建议 Codex 用于验证）

优先尝试软件路径，不一定每次都能复现，但历史上重复启动/停止后出现概率高：

1. 启动应用，USB 投屏选择 sharp，开始投屏；
2. 在“正在建立连接”阶段（`start_video` 返回后的 1–3 秒内）立即停止；
3. 重复 10–20 次，或连续运行 `scripts/usb-video-ab.py --both --seconds 20` 多轮；
4. 观察 `pymobiledevice3 usbmux list` 是否变为 `[]`；一旦为空，拔插、重启 AMDS 均无效，只能重启 iPad。

另有一条历史复现路径：单次投屏持续约 40 秒后 iPad 主动断开，随后 usbmux 为空。

## 6. 报错调用链

1. Electron/UI 调用后端 `usb_mirror_start`。
2. `UsbSessionBroker._start_video` → `_warm_video` → `_ensure_media` → `_open_media`。
3. `_open_media` 构造并进入 `CoreDeviceMediaSession.__aenter__`（`src/controller_mapper/usb_media.py:252`）。
4. 在 `__aenter__` 内：
   - `create_using_usbmux(serial=self.udid, autopair=False, connection_type="USB")`（`usb_media.py:267`）；
   - `UserspaceRsdTunnel(serial=self.udid, autopair=False, remotepairing_fallback=False)`（`usb_media.py:271`）。
5. pymobiledevice3 在 `service_connection.py:392` 抛出：

```python
raise DeviceNotFoundError(udid, f"Device not found: usbmux has no device matching udid {udid}{over}")
```

触发条件是 `select_device(udid, connection_type="USB")` 返回 `None`，即 usbmux 列表里没有该 UDID 的 USB 设备。

6. 异常经 `_warm_video` 进入 `UsbSessionBroker._media_error`（`src/controller_mapper/usb_broker.py:325`），状态变为 `phase="error"`，消息为 `USB 投屏中断：DeviceNotFoundError: ...`。

## 7. 相关代码路径与可疑点

### 7.1 停止/清理

- `UsbSessionBroker._stop_video_locked`（`usb_broker.py:432`）→ `_close_if_unused`（`usb_broker.py:290`）
  - 取消 `connect_task`，最多等 6 秒；
  - `media.__aexit__` 最多等 8 秒。
- `CoreDeviceMediaSession._close`（`usb_media.py:430`）：
  - 先取消 `_consume`、`_rctl_feedback_loop`、`_recover_keyframe`；
  - `service.stop_media_stream(stop_all=True)` 只等 2 秒；
  - `server._stop_active_stream()` 等 3 秒；
  - `stack.aclose()` 等 4 秒；
  - **以上全部用 `contextlib.suppress(Exception)` 吞掉异常，没有日志**。

可疑点：如果 iPad 侧 ScreenStream 服务已半死，2 秒内 `stop_media_stream` 可能超时；异常被吞，调用方无法知道 teardown 未完成，iPad 侧可能残留会话，反复累积后 usbmux 失联。

### 7.2 失败后的会话缓存

- `_media_error`（`usb_broker.py:325`）只更新状态，不丢弃 `self.media`、不重置 `connect_task`/`media_generation`；
- 心跳在无帧时把状态改回 `waiting`，界面看似“可重试”，但实际复用同一个可能已损坏的会话对象；
- 建议失败时递增 `media_generation`、关闭并丢弃 `self.media`，让下一次启动创建全新会话。

### 7.3 握手中途取消

- `_close_if_unused` 会 `task.cancel()` 正在 `__aenter__` 的 `connect_task`；
- 取消可能落在 `create_using_usbmux` 或 `UserspaceRsdTunnel` 的任意 await 点，留下半建立的隧道；
- 这是“快速开始→停止”最可疑的触发路径，建议专项复现。

## 8. 根因假设（按优先级）

1. **iPad 侧 CoreDevice/ScreenStream 会话未被完整终止**，导致 lockdownd/usbmuxd 卡死；主机侧只能观察到 usbmux 不再枚举。重复启停或握手阶段取消会放大该问题。
2. **握手中途取消**（`connect_task.cancel()`）在 RSD/USB 接口已部分建立时发生，iPad 等待一个永远不会完成的 teardown。
3. **错误路径缓存坏会话**，用户反复点击开始/停止，多次半开连接叠加。
4. Windows AMDS 枚举问题：证据不支持。同一台机器、同一根线、同一端口，iPad 重启后立刻恢复；AMDS 重启无效。
5. 线材/端口/信任/驱动：已排除（PnP 正常、配对记录存在、重启后无需重新信任即可连接）。

## 9. 修复要求（给 Codex 的实现清单）

### 9.1 清理必须可靠且可观测

- `CoreDeviceMediaSession._close` 每一步记录开始/耗时/结果；禁止无日志的 `suppress`；
- teardown 顺序：停止 RTP 订阅 → `stop_media_stream(stop_all=True)` 等确认 → 停止活动流 → 关闭服务 → 关闭 RSD tunnel；
- 给 `stop_media_stream` 更合理的超时（建议 5 秒）并在超时后记录警告；
- 应用退出、停止投屏、异常断开三条路径都必须走同一套 teardown。

### 9.2 失败即失效

- `_media_error` 中关闭并置空 `self.media`，递增 `media_generation`，取消/清理 `connect_task`；
- 下一次 `usb_mirror_start` 必须创建全新会话，不复用失败对象；
- 避免心跳把致命错误“洗白”为 `waiting`，至少保留 `lastFatalError`。

### 9.3 避免握手中途硬取消

- `_close_if_unused` 对尚在 `__aenter__` 的任务优先“请求取消并等待其自身清理”，必要时延长等待；
- 或者引入关闭标志：`__aenter__` 在关键 await 之后检查并主动回滚，而不是外部直接 cancel；
- 对快速 start/stop 做串行化与冷却（teardown 完成后至少 1–2 秒再允许重开）。

### 9.4 连接前预检与差异化报错

- 建立 tunnel 前先 `usbmux list`/`select_device`，失败快速返回，不要空转；
- 后端返回结构化错误码，例如：
  - `usbmux_empty`：Windows 有设备但 usbmux 无记录 → “iPad USB 调试通道未就绪，请解锁并重插；若仍无效请重启 iPad”；
  - `device_not_found`：确实没有该 UDID；
  - `developer_mode_off`：保持现有提示；
  - `locked_or_untrusted`：需要解锁/信任。
- 提供“重新检测”按钮，触发一次预检并显示结果，不做自动重试风暴。

### 9.5 诊断信息

- 在 `mapping_performance`/错误日志中附带：`usbmux list` 结果、配对记录是否存在、AMDS 服务状态与 27015 监听、设备是否在 Windows PnP 中（可通过 `pnputil`/WMI 查询，失败可忽略）；
- 记录每次 teardown 的耗时分段，便于确认是否超时。

### 9.6 测试与验收

- 增加 broker 单元测试（fake media/usbmux）：断言停止顺序、超时处理、错误后会话失效、重叠启停不并发；
- 增加压力脚本：连续 50 次“开始后 1 秒停止”，再连续投屏 30 分钟；
- 验收标准：
  1. 50 次快速启停 + 30 分钟连续投屏后，`usbmux list` 仍能看到设备，应用无需重启 iPad；
  2. 强制拔线再插回，应用能重新连接；
  3. usbmux 为空时，界面给出明确原因和“重启 iPad”指引，且不崩溃；
  4. teardown 在 5 秒内完成并有日志。

## 10. 非目标

- 不恢复原生 USB 采集路线；
- 不改 LTRP 默认值（当前默认关闭）；
- 不通过重装驱动/应用规避问题。

## 11. 相关文件

- `src/controller_mapper/usb_media.py`（会话建立与清理：252–297、425–455）
- `src/controller_mapper/usb_broker.py`（生命周期：133–148、201–220、256–328、428–454）
- `src/controller_mapper/service.py`（RPC 与日志）
- `electron/usb-mirror-client.cjs`、`electron/main.cjs`（错误透传与界面提示）
- `scripts/usb-video-ab.py`（复现用）
- `docs/USB_PIPELINE_MEASUREMENT.md`（当天管线与 A/B 记录）

## 12. 现场命令记录

```powershell
.venv\Scripts\python.exe -m pymobiledevice3 usbmux list
.venv\Scripts\python.exe -m pymobiledevice3 lockdown info --udid 00008110-00123D090285401E
Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like 'USB\VID_05AC*' } | Format-List
Get-CimInstance Win32_Service | Where-Object { $_.Name -match 'Apple' } | Format-List Name,State,ProcessId,PathName
Restart-Service 'Apple Mobile Device Service' -Force
pnputil /restart-device 'USB\VID_05AC&PID_12AB\0000811000123D090285401E'
```

失联时 `usbmux list` 恒为 `[]`；iPad 重启后同一命令立即返回设备，`lockdown info` 正常。

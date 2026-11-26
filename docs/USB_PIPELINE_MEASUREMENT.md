# USB 画面链路分段测量与 LTRP A/B

2026-11-10。本轮只增加测量与实验开关，不改变默认画质，也没有重新引入原生采集或安装驱动。

## 已实现的测量点

诊断记录页新增“USB 画面链路”面板；导出记录包含 `mirror.pipeline` 与 `videoDisplay`。所有数值都是电脑侧观测，不是 iPad 玻璃到玻璃延迟。

| 阶段 | 字段 | 来源 |
|---|---|---|
| 接收 | `receive_hz`、`receivedFrames` | 后端 broker 每秒统计的 AU 到达 |
| 编码帧队列 | `queue_ms`、`queue_depth_last/max` | 入队到出队；队列保存有参考关系的 HEVC 帧 |
| 解码入口 | `annexb_ms` | 长度前缀转 Annex B |
| 解码器初始化 | `init_ms` | 仅关键帧重建解码器时出现 |
| HEVC 解码 | `decode_ms` | FFmpeg（或 PyAV 硬解）解码调用 |
| 旋转 | `rotate_ms` | 仅帧带旋转时非零 |
| 缩放 + 色彩 | `reformat_ms`、`scaled` | swscale 单次完成；`scaled` 表示是否同时缩放 |
| 像素拷贝 | `copy_ms` | 各平面转 bytes 并拼接为 I420 |
| 解码合计 | `total_ms` | 单帧上述阶段合计 |
| 解码帧率 | `decode_hz`、`decoded_frames`、`decode_errors` | 最近 2 秒成功解码 |
| RTP 丢包估算 | `rtp.loss_packets/loss_pct` | 依赖库的包计数；自首个观测包起算，不能等同 `drop_fps` |
| 传输 | `transportMs` | Python 产出时间到主进程收到时间 |
| 主进程持有 | `mainAgeMs` | 主进程收到到交给渲染进程 |
| IPC | `ipcMs` | 渲染进程 `mirrorFrame` 请求往返 |
| 绘制 | `videoFrameMs`、`drawMs`、`endToEndMs` | `VideoFrame` 构造、`drawImage`、产出到绘制完成 |
| 显示帧率 | `displayHz`、`frameIntervalMs` | 渲染进程实际绘制节奏 |

说明：

- 每阶段窗口保留最近 240 个样本，给出 P50 / P95 / 最大值。
- 显示阶段的指标只在键位页存在实时 `MirrorVideo` 时更新；切到诊断页后保留最后一次快照。
- `drawMs` 是 `drawImage` 的提交调用耗时；GPU 完成可能异步，因此它不等于像素真正显示到屏幕的时间。
- 编码帧队列不能改成“只保留最新帧”：丢弃 HEVC delta 会破坏参考关系，常见结果是等待关键帧的冻结。解码后的显示本来就只保留最新画面。
- 诊断页的“产出到绘制”只覆盖电脑内部，不包含 iPad 采集、USB 编码、无线传输和游戏渲染。

## LTRP 单变量 A/B

固定“清晰优先”、同一画面与同一运动场景，只改变 `CM_USB_LTRP`：

```bat
set CM_USB_LTRP=0
Launch.cmd
```

另一次运行改为 `set CM_USB_LTRP=1`。变量在开始投屏时读取，切换后需要停止并重新开启 USB 投屏；打包版从桌面快捷方式启动时不继承这个环境变量，需要从带 `set` 的命令行启动。

2026-11-11 在本机 iPad mini 6 / iPadOS 27.0、同一段持续运动画面下的结果（LTRP 开启 1 组，关闭 2 组）：

| 指标 | LTRP 开 | LTRP 关 #1 | LTRP 关 #2 |
|---|---|---|---|
| 设备 Tx | 60.0 fps | 60.0 fps | 60.0 fps |
| drop_fps 总和 | 0 | 0 | 0 |
| Avg_QP 中位 | 38.06 | 38.72 | 39.25 |
| 码率中位 | 5.40 Mbps | 5.41 Mbps | 5.41 Mbps |
| Enc_time 中位 | 18.81 ms | 14.50 ms | 14.41 ms |

两组都保持 60 FPS、没有掉帧，码率都接近 5.49 Mbps 目标；关闭 LTRP 的设备编码耗时少约 4.3 ms，QP 只高约 0.7–1.2。基于这组数据，**清晰优先的默认已改为 LTRP 关闭**；`CM_USB_LTRP=1` 可恢复开启做对比。本轮没有制造 UDP 丢包，因此不能否定依赖库关于 LTRP 关闭在丢包下减少撕裂的记录；开启组只有一个样本，后续仍建议补测。

也可以只跑视频、不启动界面和 HID：

```powershell
.venv/Scripts/python.exe scripts/usb-video-ab.py --udid <UDID> --both --seconds 20 --output ab.json
```

该脚本只打开 USB 画面，不发送触摸；不要与正在运行的映射同时使用。两组结果都会输出 `queue_ms`、`decode_ms`、`reformat_ms`、`copy_ms`、`total_ms`、`decode_hz` 和接收帧率。

建议同时用 iPad 侧编码统计对照：

```powershell
.venv/Scripts/python.exe -m pymobiledevice3 syslog live -m VCPEnc
```

记录相同运动场景下的 `drop_fps`、`Tx_fps`、`QP`。`CM_USB_LTRP` 只改 LTRP，`motion_idr=False` 与 `rctl_enabled=True` 保持不变；不要把一次设备/场景的结论直接推广到其他 iPad 或系统版本。

判断标准：接收/解码/显示帧率是否接近 60、编码帧队列是否长期为 1 左右、`drop_fps` 是否增加、运动中是否出现新的撕裂或冻结。当前默认关闭；换 iPad 型号、系统版本或线材后，建议重新复核再调整。

## PyAV 硬件解码验证

本机 PyAV 19.0.2 的 `av.codec.hwaccel` 提供 `HWAccel`，`CodecContext.create(..., hwaccel=...)` 可创建 HEVC 硬解；已确认 D3D11VA、DXVA2、CUDA 配置存在并能实际解码。当前代码通过环境变量启用：

```bat
set CM_USB_HWACCEL=d3d11va
```

支持 `d3d11va`、`dxva2`、`cuda`；不可用时自动回退软件解码，`pipeline.hwaccel` 会显示实际请求的路径。

无设备基准：

```powershell
.venv/Scripts/python.exe scripts/bench-hevc-decode.py --width 2266 --height 1488 --frames 40
```

本机 2026-11-10 的合成片段结果（libx265 ultrafast，40 帧，单帧 P50）：软件合计约 6.2 ms；D3D11VA 约 9.6 ms；DXVA2 约 9.3 ms；CUDA 约 8.3 ms。硬件解码调用本身不慢，但 PyAV 需要把 GPU 帧下载到 CPU，再做 NV12 → I420 与 BT.709 满范围转换，当前路径反而更慢。**因此不把硬件解码设为默认**；真实 USB 流仍需用诊断面板或 `usb-video-ab.py` 重新测量后再决定。真正的 GPU 加速需要把解码、色彩转换和显示都留在 GPU/渲染进程，属于后续 WebCodecs 原型范围。

## 拷贝与 IPC 的下一步

2266×1488 的 I420 单帧约 5.05 MB，60 FPS 约 303 MB/s（单份原始帧）。当前路径至少经过：PyAV 平面拷贝 → 拼接 → loopback TCP → 主进程 Buffer → IPC 结构化克隆 → `VideoFrame` → GPU 上传。先用 `transportMs`、`mainAgeMs`、`ipcMs` 判断哪一段最大，再优化：

- 渲染进程直连受控本地流可以减少一次主进程中转，但需要保留 token 校验、只监听 127.0.0.1，并核对 CSP。
- Electron `MessagePortMain` 的转移列表只接受消息端口，不能直接照搬浏览器的 `ArrayBuffer` 转移；不要假设“换 MessagePort 就是零拷贝”。
- WebCodecs 方案可把编码帧直接送渲染进程硬解，减少原始帧传输；需要验证当前 Electron、显卡/驱动是否能实际硬解 HEVC，并保留 OBS/截图的原始帧回退路径。

## 验收记录

建议固定一次 60 秒、清晰优先、真实运动场景，记录：

1. 接收 / 解码 / 显示帧率，编码帧队列深度，解码错误。
2. `decode_ms`、`reformat_ms`、`copy_ms`、传输、IPC、绘制的 P50/P95。
3. RTP 丢包估算与 iPad 侧 `drop_fps`，分别记录，不能互相替代。
4. 同场景 LTRP 0/1 两组对比。
5. 同时运行映射，检查视频负载变化是否影响采样率、发送 P95 和输入抖动。

阶段耗时相加只能说明电脑内部分布；是否达到“像 iOS 屏幕镜像”仍需在同一 iPad、同一场景下做画面与延迟对照，不能由离线测试推出。

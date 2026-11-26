# 0.3.0 实时投屏与 R3 验证

日期：2026-11-01。改动在 E:/workspace/Controller Mapping 内实现。原安装目录 E:/software/iphonemirror 只读。

## 已交付

- `release/0.3.0/Controller-Mapping-0.3.0-Setup.exe`，202,398,912 字节（约 193 MiB）。
- `release/0.3.0/win-unpacked/Controller Mapping.exe`，完整目录可免安装运行；`Launch.cmd` 已切换到此版本。
- 前版 0.2.0 的 release 产物保留。
- `release/0.3.0/verification.json`、`SHA256SUMS.txt` 保存验证摘要和指纹。

## 真实 iPad 投屏

用户通过控制中心连接本项目接收器后，真实 iPad mini 6 / iPadOS 27.0 连续投屏成功。先验证均衡档约 30 FPS，随后按用户要求切为默认清晰档 60 FPS。

60 FPS 档的 mini 6 横屏实际帧尺寸 **1646×1080**。接收器协商上限是 1920×1080，实际帧保持 iPad 比例，不拉伸到 16:9。主进程状态、画布与参数栏均使用实际帧尺寸；每帧采用带 stride/offset 的全范围 BT709 I420 VideoFrame 绘制。

连续八个观测 FPS：60.1、59.9、59.9、60.0、59.8、60.0、59.9、60.1。主机收到帧后的画面年龄样本为 1–16 ms，它不等于 iPad 到显示器的端到端延迟。一次一秒窗口记录到 61 次 Canvas 绘制，证明画布没有继续受旧 30 FPS 节流限制；有限采样不能保证所有网络条件下恒定 60 FPS。

在真实训练场画面中完成：

- 实时画面和原参考图切换，完整截图比例正确，虚拟键位叠加。
- 冻结后绘制计数不变，LIVE 标记消失；恢复后继续接收。
- 冻结画面拖动右摇杆，R3 中心同步；校验后还原保存配置，没有留下测试坐标。
- 保存当前帧为 1646×1080 PNG，bootstrap 读取到持久参考图。
- 独立预览窗口显示真实画面；尝试从该窗口启动映射被主进程拒绝，关闭预览不停止主窗口接收。
- 页面未出现运行时异常。

接收器两档 Native Ready/停止均单独通过。通过关闭命名管道可令本项目启动的 host 退出；单元测试也覆盖超时后仅结束自己拥有的子进程。

## R3 真手柄模拟

用户实际按住并松开右摇杆按键两次，程序使用 **simulate**，没有向 iPad 发送该轮触摸。

411 个状态样本中，57 个包含 rs。所有 rs 按住样本都恰好保留 **一个**右中心触点，原生 HID 坐标 `(17000,52389)`。用户同时移动左摇杆的样本另有一个左触点，未出现两根右中心手指。末尾活动触点为空，停止响应报告 `releaseSucceeded: true`。

R3 和右摇杆轴切换、松开恢复拖动、自定义 R3 点独立、旧 profile 保持原行为、左摇杆和肩键身份稳定均有定向测试。

真实游戏辅助防守效果尚未由用户反馈确认。此次没有由助手主动开启真实映射或继续已暂停的 LB 故障复现；用户后续可自行勾选校准后开始真实输出。

## 回归

- Python：48 项通过，13 条 Windows pytest 旧临时目录清理警告，无测试失败。
- Node：22 项通过，含 IPC 分包/错误边界、帧尺寸、PCM 有界缓存、设备上限、stale、启动取消、关闭和强制退出、R3 配置迁移。
- TypeScript 与 Vite 生产构建通过。
- 开发 Electron 与最终打包 EXE 的 IPC、配置/截图导入、数值与拖动保存、重启保留、模拟启动/停止与后端退出检查通过。本次检测到真实 XInput 手柄，因此模拟分支实际执行。
- 冻结后端在旧 Windows 管道编码环境下仍能无损往返中文与 emoji 配置名，修复了可能出现的中文状态乱码。
- 桌面 1440×920、1180×760，以及 420px 窄屏的主要页面已截图检查；工具条无横向溢出。独立预览具有标题栏拖动、最小化、最大化和关闭。
- 安装包已构建；没有执行 NSIS 安装流程，不将打包 EXE 验收等同于安装或升级验收。

## 原安装目录保护

开始前记录原目录全部 **1377 个文件**的大小与 SHA-256；结束检查无改变、无新增。接收器从本项目 `vendor/iphonemirror` 运行，打包版从 `resources/mirror-runtime` 运行。没有启动原 WPF 程序、改原设置或安装/更换 USB 驱动。

本机为两个复制后接收器路径添加 TCP/UDP 入站规则，限定程序完整路径与 LocalSubnet，未放开全局端口。换安装位置后需允许新路径的局域网访问。原项目接收器使用同一稳定 AirPlay 身份，使用本项目时应关闭原接收器。

## 证据

全部本次 QA 截图与报告在：
`C:/Users/Administrator/.codex/visualizations/2026/11/01/01a19606-fca2-7163-896a-8e6132e9b218/mirror-integration-qa/`

包括 `live-60-training.png`、`live-60-preview.png`、`live-60-receipt.json`、`r3-physical-simulate.json`、`installed-baseline.json`、`installed-unchanged.json` 与 `final-package-regression/report.json`。

## 保留限制

USB/CoreDevice 多指映射与 AirPlay 画面分别运行，仍需要 Windows 电脑和同局域网画面连接。音频管线支持 PCM16/32 和手动取消静音，但当前训练会话没有收到 PCM 音频，声音播放未完成真机验收。LB 偶发停中问题未定位，继续保持暂停复现。没有把帧率提升当作该问题的修复。

## SHA-256

```text
b95b68c875c1ffcfc84443d57986e93a9fb60e23214309dd3a5712215e4c350c  Controller-Mapping-0.3.0-Setup.exe
b3096d90d1cd0b5b27b3698dab758f6ff9a43099f527f8f35137ff05163efb29  win-unpacked/resources/app.asar
9abbbbe10e9c91d871d8f9e61300a176da0f179565c22294ebccfd6cea69c084  win-unpacked/resources/backend/mapper-backend.exe
9d2cb0ffd211abc6175de3a3bcebf3c8c7eea0f3a69ec02996fa8c0359376ca2  win-unpacked/resources/mirror-runtime/iPhoneMirror.WirelessHost.exe
```

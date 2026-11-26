# Electron 0.2.0 验证记录

日期：2026-11-01。目标环境为 Windows 11 x64；构建使用 Node.js 24.18.0、Electron 45.2.1、React 19.3.1、Python 3.14.7 与 PyInstaller 6.22.3。

## 交付

- 安装包：`release/Controller-Mapping-0.2.0-Setup.exe`，186,383,691 字节，约 177.7 MiB。
- 免安装目录：`release/win-unpacked/`；入口为 `Controller Mapping.exe`，需保留完整目录。
- 项目内 `Launch.cmd` 优先运行免安装版；`Launch-Tk.cmd` 保留旧面板。
- 已完成安装包构建和免安装 EXE 启动验收；没有执行 NSIS 安装流程，不能将构建成功描述为安装或升级验证通过。
- `release/verification-0.2.0.json` 保存构建产物指纹和验证摘要，`release/SHA256SUMS.txt` 保存校验值。

## 界面与配置

三栏暗色工作台包含导航/连接状态、游戏参考图、右侧键位属性。完整截图按比例显示，支持拖动、坐标和摇杆范围编辑，另提供大画布与 Esc 退出、实时输入、诊断日志、配置导入和截图导入。

默认配置仍为 `nba2k-allstar-mini6-controller-layout.json`，双摇杆中心、右摇杆范围和用户已经确认正常的左摇杆最外加速圈均未修改。新面板保存到 `%APPDATA%/Controller Mapping/profiles/default.json`，参考图保存到同目录的 `reference/`；验证使用独立 userData，不覆盖用户配置。

初次打包检查发现 Electron 在 Windows 上的 `nativeImage` 不能读取 WebP 尺寸，导致参考图为空。已改用 `image-size` 校验尺寸，并提供 PNG 内置参考图；后续真实 Electron 验证确认 PNG 与 WebP 均可读取和持久保存。

## 自动与实际程序验证

- `npm run build`：TypeScript 检查与生产构建通过。
- `python -m pytest -q`：43 项通过；另有 10 条 Windows pytest 旧临时目录清理告警（WinError 145），没有测试失败。
- `npm run test:shell`：8 项通过，覆盖 JSON-lines 通信、超时、EOF、退出清理、停止确认及释放失败状态。
- Playwright 浏览器检查通过：1440×920、1180×760 与 420px 宽度；拖动/脏状态、保存、大画布/Esc、高级配置、设备空状态与日志切换。没有横向溢出或页面异常。
- 使用合成 API 的界面检查通过：模拟启动、实时触点、运行时编辑锁定、停止超时仍等待、释放失败、后台退出状态未知、主进程通知。它是合成界面测试，不是真实手柄或 iPad 验证。
- `npm run qa:electron -- --packaged`：开发 Electron（加载生产前端）和打包 EXE 均通过真实 IPC 检查，包括受限 renderer、默认配置/参考图、PNG/WebP 导入、参考图替换、JSON 导入、日志导出、数值修改、拖动、原子保存、重启后配置与截图一致。
- 两种 Electron 模式均没有页面异常和控制台错误。开发模式的后端 PID 32240、21896，打包版 PID 340、31192；程序关闭后，通过主进程退出收据与 tasklist 确认这些后端均已退出。
- 冻结后端已独立运行并响应 ping/detect；打包后使用 `resources/backend/mapper-backend.exe`，不要求用户另装 Python 或 Node.js。

最终 Electron 检查报告与截图位于：
`C:/Users/Administrator/.codex/visualizations/2026/11/01/01a19606-fca2-7163-896a-8e6132e9b218/electron-release-qa/`。

当前只读检测返回 **0 个手柄、0 台 iPad**，因此真实手柄模拟启动分支按条件跳过。Python 的模拟后端/假输入及前端合成状态验证通过，不等同于本轮完成了真实手柄输入验收。没有调用 live start，也没有调用 iPad capture 或继续暂停的游戏触摸复现。

停止时界面遵循后端确认：停止等待超时保持 stopping，释放失败明确显示；后端退出后不宣称 iPad 触点已经释放。F8、Back+Start 及正常退出保留停止流程，锁屏和系统挂起也会请求停止。

## 产物 SHA-256

```text
a63697b54d6921f173958d251b24c8837d8e900f33e685858790de8cddb104aa  Controller-Mapping-0.2.0-Setup.exe
a15b7c7ae55069f7926dcedeaa8ebd1464b7ed4a587c4ff4abc70cd0776f18bd  win-unpacked/resources/app.asar
d5134055c689ce40727842b417eb29c84f4a2bee878d826bccdb341adeec6561  win-unpacked/resources/backend/mapper-backend.exe
```

## 保留边界

LB 与左摇杆偶发停留中心的问题仍未确定根因、未宣称修复，继续遵守用户暂停复现的要求。此前用户确认的基础对齐与加速范围不等于正式对局、所有按键或长时稳定性已经通过。当前方案仍依赖 Windows 电脑，Electron 封装不会改变 iPad 跨应用触摸接口的限制。

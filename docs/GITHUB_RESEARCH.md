# GitHub 调研

检索与源码核对日期：2026-11-01。未进行 iPad 真机或游戏兼容性实测。

## 优先采用的基础

### doronz88/pymobiledevice3

- 仓库：https://github.com/doronz88/pymobiledevice3
- 固定安装版本：**11.49.1**，GitHub 发布于 2026-10-31。
- 核对的 master 提交：`5234545da296950807ed04f94ceb2651c3dd36a2`，该提交是 GitHub latest release 的目标内容。
- [发布记录](https://github.com/doronz88/pymobiledevice3/releases/tag/v11.49.1)
- [Python 连接 API](https://github.com/doronz88/pymobiledevice3/blob/5234545da296950807ed04f94ceb2651c3dd36a2/docs/guides/python-api.md)
- [HID 源码与认证前提](https://github.com/doronz88/pymobiledevice3/blob/5234545da296950807ed04f94ceb2651c3dd36a2/pymobiledevice3/remote/core_device/hid_service.py)
- [多指报文测试](https://github.com/doronz88/pymobiledevice3/blob/5234545da296950807ed04f94ceb2651c3dd36a2/tests/remote/core_device/test_hid_touch_reports.py)
- [Windows 安装要求](https://github.com/doronz88/pymobiledevice3/blob/5234545da296950807ed04f94ceb2651c3dd36a2/docs/installation.md)

源码提供 `PreferredRsdTunnel`、`touch_session`、`send_multitouch` 和稳定的 0..4 手指身份，最多五指。每帧必须包含所有仍按住的手指，释放时带同一个身份及 `touching=False`。这适合验证“摇杆持续移动，同时按住投篮/加速”，优于每个动作分别启动一次命令。

一个重要前提是保持开发者视频流活动：源码说明，没有该流时系统会丢弃 HID 触摸。`touch_session` 负责保持流并丢弃画面数据；我们的原型复用它，而不是只调用 `send_report`。

这是**开发者服务协议的第三方实现**，不是 Apple 为普通 iPad App 提供的跨 App 映射 SDK。上游接口、源码测试和其他设备的成功记录，均不能证明它已经适配这台 mini 6、iPadOS 27 正式版和目标游戏。尤其需要核实横屏方向、同时五指、断开时抬起和实际延迟。

## 其他候选

| 项目 | 已确认的作用 | 本需求的适用判断 |
| --- | --- | --- |
| [appium/WebDriverAgent](https://github.com/appium/WebDriverAgent) | XCTest 自动化触摸和设备控制 | 备用研究方向；需要签名与测试运行环境，不是装一个图标就能常驻映射。优先验证较直接的 CoreDevice 多指接口。 |
| [PlayCover/PlayTools](https://github.com/PlayCover/PlayTools) | 在 PlayCover 中为游戏增加键鼠和手柄映射 | 依赖 macOS/PlayCover 环境，不能当作可直接安装到 iPad 的映射器。 |
| [LiveContainer/LiveContainer](https://github.com/LiveContainer/LiveContainer) | 运行容器内应用，并可加载 tweak | 本身不是通用手柄映射器；尚无此设备、系统和游戏的映射成功证据。涉及在容器内运行游戏，不能直接当作原游戏的外置映射 App。 |
| [Epic0001/zxtouchrootless](https://github.com/Epic0001/zxtouchrootless) | 越狱环境中的触摸模拟与脚本 | 维护者列出的版本范围不包括 iPadOS 27，不能作为当前设备的可用方案。 |
| [opa334/TrollStore](https://github.com/opa334/TrollStore) | 特定旧系统的 IPA 安装/永久签名工具 | 官方兼容范围不包括 iPadOS 27，也不等于手柄触屏映射器。 |
| [Shyri/TouchMapper](https://github.com/Shyri/TouchMapper) | Android 手柄到触屏映射 | 平台不符，不能移植后直接获得 iPad 系统权限。 |

截至这次调研，没有找到明确验证“mini 6 + iPadOS 27 + 光剑 Plus + 美职篮全明星”、可脱离电脑直接使用的开源映射器。

## 游戏和手柄资料

- [《美职篮全明星》App Store 官方页面](https://apps.apple.com/cn/app/id6711336814)：页面的“还原手柄体验/平台操作”描述不足以证明已原生适配外接手柄；目前没有据此作出支持承诺。
- [光剑 Plus 官方教程](https://www.leadjoy.top/general-tutorial/saberplus-tutorial/)：连接电脑时参照厂商的 PC/XInput 说明。此原型不要求购买另一款手柄。
- [LEADJOY Saber Plus 产品页](https://www.leadjoy.ai/products/leadjoy-saber-plus-wireless-gaming-controller)：平台兼容与按键重映射不能直接等同于任意 iPad 游戏的屏幕坐标映射。
- [Apple：iPad 手柄连接与按键自定](https://support.apple.com/guide/ipad/ipad2746a7e9/ipados)：系统改键用于支持的游戏，不会自动替不支持手柄的游戏增加任意坐标触摸。
- [Apple：运行时沙箱](https://support.apple.com/en-gb/guide/security/sec15bfe098e/web)：普通第三方 App 通过明确开放的系统服务与其他应用交互。

## 依赖与代码来源

此项目自行编写映射状态机、Windows XInput 适配、控制面板与运行循环；没有复制上述候选的源码。`pymobiledevice3` 以正常 Python 依赖方式使用（GPL-3.0-or-later）；其余传递依赖保留各自许可证。当前范围为用户本地个人使用。

# 在自己的 iPad 上使用

## 当前方案不需要 iPad 安装包

使用路径是：**光剑 Plus → Windows → 数据线 → iPad 上运行的游戏**。电脑负责读取手柄和发送触摸，iPad 保留 App Store 安装的原游戏。主路线不使用自写 IPA、WDA 或游戏重签包。

## 第一次准备

1. 在 Windows 双击 `Launch.cmd`，先用模拟模式确认手柄输入正常。手柄必须连接电脑，采用 PC/XInput 模式；不要让它只连在 iPad 上。具体连接组合键参照 [厂商教程](https://www.leadjoy.top/general-tutorial/saberplus-tutorial/)。
2. 用能传输数据的 USB-C 数据线连接 iPad。解锁 iPad，按系统提示信任此电脑。点击面板“检测设备”，应显示设备 UDID。
3. 在 iPad“设置 → 隐私与安全性 → 开发者模式”中开启开发者模式。此步骤由你在 iPad 上操作，可能需要重启并再次确认。原型不自动替你修改该设置。
4. 准备开发者镜像服务。下面的命令会下载/安装或挂载开发者镜像；**它会改变设备的开发者环境，区别于只读检测**。在前面步骤完成后，手动运行一次：

```powershell
.venv\Scripts\python.exe -m pymobiledevice3 mounter auto-mount --udid '你的iPad UDID'
```

固定版本 11.49.1 的帮助和源码说明，会为 iPadOS 27 选择 cryptex 形式的 DDI；这条命令在目标 iPad 上的实际结果尚待验证。遇到失败先保留报错，不要为此恢复系统或降级。

如果 iPad 设置里找不到开发者模式开关，上游提供只显示该开关的命令；它不会自动代替你完成开启确认：

```powershell
.venv\Scripts\python.exe -m pymobiledevice3 amfi reveal-developer-mode --udid '你的iPad UDID'
```

命令成功后，完全退出 iPad 的“设置”App，再重新进入“隐私与安全性”，检查页面底部。此命令只请求显示开关；开启、重启和重启后的确认仍需在 iPad 上完成。

上游 [Windows 安装说明](https://github.com/doronz88/pymobiledevice3/blob/v11.49.1/docs/installation.md) 推荐 Apple 官网经典 iTunes 提供的 Apple Mobile Device Service。先尝试现有 USB 连接；不需要为了本原型盲目卸载 Apple 软件。Wi-Fi 发现支持因服务版本不同而不同，因此首轮使用 USB。

## 第一次校准与实测

项目包含一个只记录触点、不发送控制指令的空白测试页。先在电脑启动：

```powershell
.venv\Scripts\python.exe -m controller_mapper touch-test --host 0.0.0.0
```

将 iPad 和电脑连在同一局域网，在 iPad Safari 打开 `http://电脑的局域网IPv4地址:8765/`。可以先用自己的手指确认页面会显示当前手指数及释放次数。该服务只提供这一张页面，不浏览项目目录、不收集触摸数据。Windows 如弹出网络访问权限提示，由你决定是否允许当前专用网络访问；此测试页不是映射服务必需条件。

1. 先在 iPad 空白测试页面验证触摸方向，避免示例坐标在其他应用中触发操作。方向名跟随 Apple 的设备方向：`landscape-left` 为显示坐标 `(x,y)` → 原生竖屏 `(1-y,x)`，`landscape-right` 为 `(y,1-x)`。本机 mini 6 / iPadOS 27.0 的 `landscapeLeft` 已经进入真机验证；另一侧横屏仍需单独确认。
2. 先只配置一个按钮为画面中心，验证按下、长按、松开。再启用左摇杆与一个按钮，验证两个触点能同时保持。
3. 在游戏训练模式取得完整横屏截图，导入面板，以游戏实际的虚拟按键中心重设坐标。截图应与游戏的方向、布局和全屏显示一致；不要裁剪掉边缘后直接作为全屏坐标。
4. `left_stick.radius` 的两个值分别为屏幕宽/高的比例。先使用较小范围，确认移动方向与松手回中。按钮按下多久，映射的手指就按住多久。
5. 保存为 `profiles/private-nba2k-mini6.json`。选“真实输出”、明确选择 iPad UDID，勾选已校准，点击“开始”。启动时先松开所有输入再操作。
6. 同时验证移动+传球、移动+投篮、移动+加速、停止/F8、拔掉手柄后的触点释放，以及至少一局训练的稳定性。界面的本机发送耗时不能替代录像测得的操作延迟。

最多五个触点。已有触点加上一次性释放触点仍必须在五指报文内，因此容量满后新输入可能延后一帧取得空闲指头，界面会显示未采纳输入。设备断线时抬起报文可能无法送达，必须在 iPad 上确认状态。

## 以后每次使用

连接 iPad、启动 Windows 面板、选择已保存的个人配置、确认 UDID 与方向、启动真实输出，再进入游戏训练或游玩。电脑在游戏期间需要保持运行且不休眠。原型保持一个开发者视频会话以允许触摸，虽不显示投屏画面，仍有设备与链路开销；不要同时启动另一个 CoreDevice 投屏/控制工具抢占会话。

## 如果未来改成独立 iPad App

个人 App 可以通过 Mac + Xcode + 自己的 Apple 账号安装到自己的设备，免费 Personal Team 的描述文件一般七天到期，需要重新签名。没有 Mac 时，普通已构建 IPA 可研究 Windows AltServer/AltStore 等个人侧载方式，但构建和签名仍是单独步骤。

这解决的是“安装”。**侧载不会提供跨 App 的任意触摸权限**；目前没有已证明能让这台 iPad 在 iPadOS 27 上脱离电脑映射此游戏的实现，因此不先购买开发者会员、证书或新硬件。

参考：[Apple 个人开发账号](https://developer.apple.com/help/account/basics/about-your-developer-account)、[AltStore 七天限制](https://faq.altstore.io/altstore-classic/your-altstore)。

# DeltaForceScript · Neonration 公开改进版

基于 PyQt6、DXGI 截图和 PaddleOCR 的《三角洲行动》交易行桌面自动化工具。本 fork 主要修复关注页倒计时漂移、提前确认、购买页识别中断和截图缓存不一致问题，包含离线回归测试。

维护与本版改进：**Neonration**。来源为 [xiaofeng1023/DeltaForceScript](https://github.com/xiaofeng1023/DeltaForceScript)，基于提交 [`0bec13597c447b1fc4eb2e346f449464f23b2990`](https://github.com/xiaofeng1023/DeltaForceScript/commit/0bec13597c447b1fc4eb2e346f449464f23b2990)；原项目为 [BugNotFoundX/DeltaForceScript](https://github.com/BugNotFoundX/DeltaForceScript)。保留原作者来源说明。

两个上游均未附 `LICENSE`。本仓库作为公开 fork 保留其来源和技术学习交流用途说明，原有代码的权利仍由相应权利人保留；不将整个项目声明为 MIT 或其他新增许可证。

## 本版行为

在「我的关注」页，最后 5 秒可通过「公示中」进入购买页。开启刷新时，先刷新并重新识别列表；进入购买页后等待解锁，确认倒计时为零或显示售卖剩余时间、且识别到有效价格，才点击确认。

```text
我的关注 → 最后5秒刷新（可关闭）→ 点击公示中进入购买页
         → 等待5→4→3→2→1→0 → 核对购买页和价格 → 确认
         → 识别结果页/返回列表 → 核对余额 → 继续下一件或按数量停止
```

- 倒计时定期重新 OCR 校准；长时间漏帧后不再只减一秒；刷新后清除旧商品时间。
- 排除倒计时前锁图标的干扰，避免把「6分」错误拼成「16分」。
- 使用完整画面的购买页文字与价格判断状态，不再把按钮悬停造成的颜色变化当作页面关闭。
- 局部识别也保留完整同帧截图，解决静止购买页的新帧被提前消耗后无法继续确认的问题。
- 解锁前等待有上限；识别不确定时保留画面。确认后仅允许短时缓存重试，避免长期使用旧画面点击。
- 每次尝试重新读取当前余额；无法核实结果时显示「未确认」，不计入成功或未扣款次数。
- 修复 NumPy 数组真假判断异常、浅色界面字体、暂停/停止后的部分残留输入。

详细变更见 [CHANGELOG.md](CHANGELOG.md)，操作与排障见 [使用说明.md](使用说明.md)。

## 已验证范围

- Windows 64 位，Python **3.11.15**，NVIDIA GPU。
- 当前附带坐标是 **1920×1080**。文件仍沿用上游名称 `regions_2k.json`，不代表它仍是 2K 坐标。
- 实测依赖包括 PyQt6 6.9.1、DXcam 0.0.5、PaddleOCR 3.2.0、PaddlePaddle GPU 3.4.0、OpenCV 4.10.0.84、NumPy 2.2.6；其余见 `requirement.txt`。
- 本版发布前收到用户一次实机购买成功反馈，并通过离线模拟与截图识别验证。这不代表每次都能抢到，也不代表其他机器、分辨率或所有模式均已验证。
- 本轮实机修复集中在「仅在我的关注页抢购」。保留上游自动筛选、加关注功能，但未对其完整流程重新做实机验收。

## 安装与启动

先解压源码，在项目根目录打开 PowerShell。使用 64 位 Python 3.11；以下命令中的 `py -3.11` 需要安装 Python 启动器。如果使用 `python` 替代，先确认它确实是 3.11。

### NVIDIA GPU 路线

`start.bat` 默认安装 GPU 版 PaddlePaddle，并请求管理员权限。先明确创建 Python 3.11 虚拟环境，再运行它：

```powershell
py -3.11 -m venv .venv
.\start.bat
```

也可手动安装。下面是本机验证所用的 Paddle GPU 版本与 cu129 包源，驱动仍须与该构建兼容：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirement.txt
.\.venv\Scripts\python.exe -m pip uninstall -y paddlepaddle
.\.venv\Scripts\python.exe -m pip install paddlepaddle-gpu==3.4.0 --extra-index-url https://www.paddlepaddle.org.cn/packages/stable/cu129/
.\.venv\Scripts\python.exe main_gui.py
```

首次运行需要下载依赖和 OCR 模型。模型不随源码分发。也可将模型放到下面两个目录；每个目录都需包含 `inference.json` 和 `inference.pdiparams`：

```text
models/PP-OCRv5_server_det/
models/PP-OCRv5_server_rec/
```

### CPU 手动路线（未完成本版实机验收）

无兼容 NVIDIA GPU 时可尝试 CPU 版，性能和算子兼容性需自行验证。**CPU 路线不要运行 `start.bat`，它会重新尝试安装 GPU 版。** 使用以下安装及直接启动命令：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirement.txt
.\.venv\Scripts\python.exe -m pip uninstall -y paddlepaddle-gpu
.\.venv\Scripts\python.exe -m pip install paddlepaddle==3.4.0 --extra-index-url https://www.paddlepaddle.org.cn/packages/stable/cpu/
.\.venv\Scripts\python.exe main_gui.py
```

安装命令始终显式使用虚拟环境解释器。升级源码后需彻底关闭旧程序再重新打开；点击「停止」后再「开始」不会重新加载 Python 文件。

## 首次使用

**运行前建议先限制游戏的局外帧数。** 为保证截图和 OCR 的处理效率，需要给 GPU 留出余量；局外帧数不受限制时可能造成 GPU 高占用，拖慢识别，让脚本倒计时和确认响应滞后。本次排障中，限制局外帧数后识别速度恢复。具体上限按机器调整，以 GPU 不持续满载、识别连续同步为准。

1. 保持游戏画面可见，在游戏内手动选好关注商品，进入「我的关注」页。
2. 核对分辨率和区域预览。其他分辨率、缩放或布局必须重新校准，不能直接套用当前坐标。
3. 勾选「仅在我的关注页抢购」，检查停止数量和市场关闭时段，再点击「开始」。
4. 运行时脚本会移动鼠标并点击。需要手动操作时，先暂停或停止。

**仅关注模式沿用上游行为：不使用界面中的价格上限，也不按赛季、品阶和成色重新筛选。请在手动关注时确认这些条件。** 默认完整准备模式才会使用这些筛选条件。

## 离线测试

发布副本已使用**既有虚拟环境**通过 72 项离线测试，其中 13 项为完整购买流程模拟；11 个 Python 文件通过语法解析。发布副本的 11 个运行时文件与已验证安装版逐文件 SHA256 一致。本次没有重新验证全新安装，也没有在发布验收中启动游戏或 GUI。

安装依赖后，在项目根目录执行。测试替换截图和输入边界，不会点击游戏，也不需要启动 GUI 或下载 OCR 模型：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
```

只运行完整购买流程模拟：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -p test_purchase_flow.py
```

模拟覆盖提前进入、正秒不确认、静态与重复帧、短时漏读恢复、等待超时、吞首次点击后的短时重试、余额变化、暂停/停止、连续两件和数量停止。测试结果不等于真实游戏成功率。

## 限制

- 游戏窗口最小化、其他窗口遮挡识别区域、切换分辨率或界面更新，都可能造成识别失败。
- 购买页锚点和锁图标裁剪按当前布局校准；修改 JSON 坐标不一定足以适配所有缩放，详见使用说明。
- 日志中的点击次数表示脚本已发送输入，不代表游戏或服务器已接受交易。实际结果以游戏为准。
- 自动化可能涉及游戏平台规则及账号风险。本项目不提供成功率、账号安全或免处罚保证。

发布内容不包含个人配置、运行日志、模型、虚拟环境和本地备份。12 张测试图已脱敏并经检查，不含 UID。打包脚本沿用上游，源码测试通过不等于已验证便携 EXE 的全新机器安装流程。

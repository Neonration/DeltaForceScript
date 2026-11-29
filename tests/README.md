# 离线回归测试

在 Windows、Python 3.11 和项目依赖已安装的环境中，从仓库根目录运行：

```powershell
$env:PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK = "True"
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

2026-11-29：72 项测试通过，其中 `test_purchase_flow.py` 包含 13 个完整流程模拟场景。

- `test_capture.py`：DXGI 新帧与缓存、画面一致性、断线恢复。
- `test_countdown.py`：倒计时重同步、锁图标裁剪、缺字、五秒触发和取消。
- `test_buy_result.py`：购买页识别、等待解锁、确认重试、结算与取消边界。
- `test_purchase_flow.py`：虚拟时间下的关注页 → 购买页 → 解锁 → 确认 → 结算，以及卡帧、吞点、停止和下一件商品。

截图接口和游戏输入调用均由测试替身替代，不启动 GUI、不读取当前游戏画面、不移动鼠标、不购买。
测试导入 Windows 依赖；DXcam 导入时仍可能枚举显卡，尚未验证 Linux 或无显示设备的 CI 环境。
测试不初始化 OCR 模型，不能替代真实 OCR 性能或服务器接受点击的验证。

`fixtures/` 为只保留所需识别区域的脱敏测试图；全尺寸样本的其余区域已清空，不含玩家 UID、昵称、账户余额或图像元数据。测试从仓库内读取这些文件，不依赖个人临时目录。

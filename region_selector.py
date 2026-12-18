# -*- coding: utf-8 -*-
# @Author: BugNotFound
# @Date: 2025-10-04
# @Description: 屏幕区域选择器 - 支持多屏幕蒙版框选

import ctypes
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import sys
import time
import cv2
import numpy as np
from typing import Tuple, Optional, Dict
from PIL import Image, ImageDraw, ImageFont
import dxcam
from dxcam.dxcam import Output, Device
from dxcam.util.io import (
    enum_dxgi_adapters,
)


class RegionSelector:
    """屏幕区域选择器类
    
    支持在指定屏幕上显示蒙版图层，通过鼠标拖动框选区域。
    可以命名选框并获取(left, top, right, bottom)格式的坐标。
    """
    
    BASE_RESOLUTION = (1920, 1080)

    def __init__(self, detect_display: bool = True):
        """初始化区域选择器
        
        Args:
            detect_display: 是否立即枚举物理 DXGI 显示器（离线测试可传 False）
        """
        self.output_idx = 0
        self.device_idx = 0
        self.regions: Dict[str, Tuple[int, int, int, int]] = {}
        self.base_size: Tuple[int, int] = self.BASE_RESOLUTION
        self._viewport_provider = None
        self.devices, self.outputs = [], []
        self.screen_width, self.screen_height = self.BASE_RESOLUTION

        if detect_display:
            p_adapters = enum_dxgi_adapters()
            for p_adapter in p_adapters:
                device = Device(p_adapter)
                p_outputs = device.enum_outputs()
                if len(p_outputs) != 0:
                    self.devices.append(device)
                    self.outputs.append([Output(p_output) for p_output in p_outputs])
            
            # 获取屏幕分辨率
            outputs = self.outputs[self.device_idx]
            if self.output_idx >= len(outputs):
                raise ValueError(f"output_idx {self.output_idx} 超出范围，可用屏幕数: {len(outputs)}")

            output_info = outputs[self.output_idx]
            self.screen_width = output_info.resolution[0]
            self.screen_height = output_info.resolution[1]
            print(f"屏幕 {self.output_idx} 分辨率: {self.screen_width}x{self.screen_height}")

        # 鼠标状态
        self.drawing = False
        self.start_point = None
        self.current_point = None
        
        # 尝试加载中文字体
        try:
            # Windows 系统字体路径
            self.font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 24)  # 微软雅黑
            self.font_large = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 32)
        except:
            try:
                # 备选：黑体
                self.font = ImageFont.truetype("C:/Windows/Fonts/simhei.ttf", 24)
                self.font_large = ImageFont.truetype("C:/Windows/Fonts/simhei.ttf", 32)
            except:
                # 如果都失败，使用默认字体（不支持中文）
                self.font = ImageFont.load_default()
                self.font_large = ImageFont.load_default()
                print("警告: 无法加载中文字体，可能无法正确显示中文")
        
    def _mouse_callback(self, event, x, y, flags, param):
        """鼠标回调函数"""
        if event == cv2.EVENT_LBUTTONDOWN:
            self.drawing = True
            self.start_point = (x, y)
            self.current_point = (x, y)
        elif event == cv2.EVENT_MOUSEMOVE:
            if self.drawing:
                self.current_point = (x, y)
        elif event == cv2.EVENT_LBUTTONUP:
            self.drawing = False
            self.current_point = (x, y)
            
    def _normalize_rect(self, pt1: Tuple[int, int], pt2: Tuple[int, int]) -> Tuple[int, int, int, int]:
        """标准化矩形坐标为(left, top, right, bottom)格式"""
        x1, y1 = pt1
        x2, y2 = pt2
        left = min(x1, x2)
        top = min(y1, y2)
        right = max(x1, x2)
        bottom = max(y1, y2)
        return (left, top, right, bottom)

    def _put_chinese_text(self, img: np.ndarray, text: str, position: Tuple[int, int], 
                          font: ImageFont.FreeTypeFont, color: Tuple[int, int, int] = (0, 255, 0),
                          bg_color: Optional[Tuple[int, int, int]] = None) -> np.ndarray:
        """在图像上绘制中文文本
        
        Args:
            img: 输入图像（numpy数组，BGR格式）
            text: 要显示的文本
            position: 文本位置 (x, y)
            font: PIL字体对象
            color: 文本颜色 (B, G, R)
            bg_color: 背景颜色，None表示无背景
            
        Returns:
            绘制后的图像
        """
        # 转换为PIL图像（RGB格式）
        img_pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
        draw = ImageDraw.Draw(img_pil)
        
        # 转换颜色从BGR到RGB
        text_color = (color[2], color[1], color[0])
        
        # 如果有背景色，先绘制背景
        if bg_color is not None:
            # 获取文本边界框
            bbox = draw.textbbox(position, text, font=font)
            bg_color_rgb = (bg_color[2], bg_color[1], bg_color[0])
            draw.rectangle(bbox, fill=bg_color_rgb)
        
        # 绘制文本
        draw.text(position, text, font=font, fill=text_color)
        
        # 转换回OpenCV格式（BGR）
        img_cv = cv2.cvtColor(np.array(img_pil), cv2.COLOR_RGB2BGR)
        return img_cv
    
    def select_region(self, name: str = "region", pre_delay: float = 0.0) -> Tuple[int, int, int, int]:
        """选择屏幕区域
        
        Args:
            name: 选框名称，用于标识和保存
            pre_delay: 截屏前的等待秒数。用于框选"需要先手动展开"的控件：
                按下回车后立刻切回游戏打开该控件，等待结束后脚本才截屏，
                避免游戏因为失去焦点而自动收起下拉框
            
        Returns:
            (left, top, right, bottom) 格式的坐标元组
        """
        if pre_delay > 0:
            print(f"⏳ {pre_delay:.0f} 秒后自动截屏，请立刻切回游戏并打开要框选的控件...")
            time.sleep(pre_delay)

        # 截取当前屏幕作为背景（抓完立即释放捕获对象，避免每次选区域泄漏一个 dxcam 实例）
        camera = dxcam.create(device_idx=self.device_idx, output_idx=self.output_idx, output_color="BGR")
        try:
            screenshot = camera.grab()
        finally:
            camera.stop()
        if screenshot is None:
            raise RuntimeError(f"无法截取屏幕 output_idx={self.output_idx}")
        
        # 预先算好压暗后的背景（原实现 addWeighted 的 alpha 传 1，蒙版实际不生效，且每帧重复计算）
        mask_alpha = 0.3  # 蒙版透明度（0.3 表示压暗 30%）
        background = cv2.addWeighted(screenshot, 1 - mask_alpha, np.zeros_like(screenshot), mask_alpha, 0)
        
        # 创建窗口
        window_name = f"区域选择器 - {name}"
        cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
        cv2.setWindowProperty(window_name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
        cv2.setMouseCallback(window_name, self._mouse_callback)
        
        # 重置状态
        self.drawing = False
        self.start_point = None
        self.current_point = None
        
        region = None
        
        while True:
            # 直接复用预先算好的压暗背景
            display = background.copy()
            
            # 如果正在绘制或已完成绘制，显示矩形框
            if self.start_point and self.current_point:
                # 绘制矩形框
                cv2.rectangle(display, self.start_point, self.current_point, (0, 255, 0), 2)
                
                # 在选框内部绘制半透明填充以突出显示
                rect = self._normalize_rect(self.start_point, self.current_point)
                overlay = display.copy()
                cv2.rectangle(overlay, (rect[0], rect[1]), (rect[2], rect[3]), (0, 255, 0), -1)
                cv2.addWeighted(overlay, 0.1, display, 0.9, 0, display)
                
                # 显示坐标信息（纯 ASCII，改用 OpenCV 绘制，避免逐帧 PIL 整图转换的开销）
                coord_text = f"({rect[0]}, {rect[1]}) -> ({rect[2]}, {rect[3]})"
                text_x = self.current_point[0] + 10
                text_y = self.current_point[1] - 10
                
                # 确保文本不超出屏幕边界
                if text_x + 300 > self.screen_width:
                    text_x = self.current_point[0] - 310
                if text_y < 40:
                    text_y = self.current_point[1] + 40
                
                # 先描黑边再画绿字，保证在浅色背景上也能看清
                cv2.putText(display, coord_text, (text_x, text_y),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4)
                cv2.putText(display, coord_text, (text_x, text_y),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
            
            # 显示提示信息（使用中文字体）
            help_text = f"选择区域: {name} | ENTER-确认 | ESC-取消"
            display = self._put_chinese_text(display, help_text, (20, 20), 
                                            self.font_large, color=(0, 255, 0), bg_color=(0, 0, 0))
            
            cv2.imshow(window_name, display)
            
            key = cv2.waitKey(1) & 0xFF
            
            # ENTER 确认
            if key == 13:
                if self.start_point and self.current_point:
                    region = self._normalize_rect(self.start_point, self.current_point)
                    self.regions[name] = region
                    print(f"✓ 区域 '{name}' 已保存: {region}")
                    break
                else:
                    print("! 请先框选一个区域")
            
            # ESC 取消
            elif key == 27:
                print("✗ 已取消选择")
                break
        
        cv2.destroyWindow(window_name)
        
        if region is None:
            raise ValueError("未选择有效区域")
        
        return region
    
    def select_multiple_regions(self, names: list, pre_delay: float = 0.0) -> Dict[str, Tuple[int, int, int, int]]:
        """批量选择多个区域
        
        Args:
            names: 区域名称列表
            pre_delay: 每次截屏前的等待秒数（见 select_region）
            
        Returns:
            字典，键为区域名称，值为(left, top, right, bottom)坐标
        """
        results = {}
        for name in names:
            if pre_delay > 0:
                hint = f"\n>>> 按回车后请在 {pre_delay:.0f} 秒内切回游戏、打开「{name}」要框选的控件并停住，脚本不会立刻截屏"
            else:
                hint = f"\n>>> 请先在游戏里显示「{name}」所在界面（需要展开的控件请先点开，脚本会在按下回车的那一刻截屏）"
            input(hint + "\n>>> 准备好后按回车，框好后在弹窗里按回车确认 / 按 ESC 跳过：")
            try:
                region = self.select_region(name, pre_delay=pre_delay)
                results[name] = region
            except ValueError:
                print(f"跳过区域 '{name}'")
                continue
        
        return results
    
    @classmethod
    def infer_base_size(cls, regions: Dict[str, Tuple[int, int, int, int]]) -> Tuple[int, int]:
        """根据区域坐标范围推断标定基准分辨率（内置 regions_2k.json 基准为 1920x1080）。"""
        if not regions:
            return cls.BASE_RESOLUTION
        max_r = max((int(coords[2]) for coords in regions.values() if len(coords) == 4), default=1920)
        max_b = max((int(coords[3]) for coords in regions.values() if len(coords) == 4), default=1080)
        if max_r <= 1920 and max_b <= 1080:
            return (1920, 1080)
        if max_r <= 2560 and max_b <= 1440:
            return (2560, 1440)
        if max_r <= 3840 and max_b <= 2160:
            return (3840, 2160)
        return (max(1920, max_r), max(1080, max_b))

    def set_viewport_provider(self, provider):
        """注入当前游戏视口查询回调 () -> (vx, vy, vw, vh)，实现窗口化及多分辨率自动映射。"""
        self._viewport_provider = provider

    def get_viewport(self) -> Tuple[int, int, int, int]:
        """返回当前有效游戏视口 (vx, vy, vw, vh)；未注入回调时返回基准全屏尺寸。"""
        if callable(self._viewport_provider):
            vp = self._viewport_provider()
            if vp and len(vp) == 4 and vp[2] > 0 and vp[3] > 0:
                return (int(vp[0]), int(vp[1]), int(vp[2]), int(vp[3]))
        return (0, 0, self.base_size[0], self.base_size[1])

    def _already_calibrated_to_window(self, vx: int, vy: int, vw: int, vh: int) -> bool:
        """若用户已在高分屏桌面直接用 region_selector 框选过窗口位置，避免二次叠加窗口偏移。"""
        if self.base_size == self.BASE_RESOLUTION or (vx == 0 and vy == 0) or not self.regions:
            return False
        if vw >= self.base_size[0] and vh >= self.base_size[1]:
            return False
        tol = 16
        return all(
            len(c) == 4
            and c[0] >= vx - tol and c[1] >= vy - tol
            and c[2] <= vx + vw + tol and c[3] <= vy + vh + tol
            for c in self.regions.values()
        )

    def map_region(self, region: Optional[Tuple[int, int, int, int]],
                   base_size: Optional[Tuple[int, int]] = None) -> Optional[Tuple[int, int, int, int]]:
        """将基准分辨率下的区域 (l, t, r, b) 映射到当前游戏视口。"""
        if not region:
            return None
        bw, bh = base_size or self.base_size
        vx, vy, vw, vh = self.get_viewport()
        if vx == 0 and vy == 0 and vw == bw and vh == bh:
            return tuple(region)
        if base_size is None and self._already_calibrated_to_window(vx, vy, vw, vh):
            return tuple(region)
        sx = vw / bw
        sy = vh / bh
        l, t, r, b = region
        return (
            int(round(vx + l * sx)),
            int(round(vy + t * sy)),
            int(round(vx + r * sx)),
            int(round(vy + b * sy)),
        )

    def map_ratio(self, ratio: Tuple[float, float, float, float]) -> Tuple[int, int, int, int]:
        """将相对比例矩形 (r_left, r_top, r_right, r_bottom) 映射到当前游戏视口。"""
        vx, vy, vw, vh = self.get_viewport()
        r0, r1, r2, r3 = ratio
        return (
            int(round(vx + vw * r0)),
            int(round(vy + vh * r1)),
            int(round(vx + vw * r2)),
            int(round(vy + vh * r3)),
        )

    def get_raw_region(self, name: str) -> Optional[Tuple[int, int, int, int]]:
        """获取未做视口缩放的原始标定坐标。"""
        return self.regions.get(name)

    def get_region(self, name: str) -> Optional[Tuple[int, int, int, int]]:
        """获取映射到当前游戏视口后的区域坐标"""
        return self.map_region(self.regions.get(name))
    
    def get_all_regions(self) -> Dict[str, Tuple[int, int, int, int]]:
        """获取所有映射到当前游戏视口后的区域"""
        return {name: self.map_region(coords) for name, coords in self.regions.items()}
    
    def save_regions_to_file(self, filepath: str):
        """保存区域配置到文件
        
        Args:
            filepath: 文件路径
        """
        import json
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(self.regions, f, indent=2, ensure_ascii=False)
        self.base_size = self.infer_base_size(self.regions)
        print(f"✓ 区域配置已保存到: {filepath}")
    
    def load_regions_from_file(self, filepath: str):
        """从文件加载区域配置
        
        Args:
            filepath: 文件路径
        """
        import json
        with open(filepath, 'r', encoding='utf-8') as f:
            data = json.load(f)
            # 转换为元组格式（忽略非四元组元数据项）
            self.regions = {
                name: tuple(coords)
                for name, coords in data.items()
                if not str(name).startswith("_") and isinstance(coords, (list, tuple)) and len(coords) == 4
            }
        self.base_size = self.infer_base_size(self.regions)
        print(f"✓ 已从文件加载 {len(self.regions)} 个区域配置（基准分辨率 {self.base_size[0]}x{self.base_size[1]}）")

if __name__ == "__main__":
    # 示例：选择单个区域
    selector = RegionSelector()

    # 先加载已有配置，这样只重新标定部分区域时不会丢掉其他区域
    config_path = "regions_2k.json"
    try:
        selector.load_regions_from_file(config_path)
    except FileNotFoundError:
        print(f"未找到已有配置 {config_path}，将新建")

    # 支持只标定指定区域：python region_selector.py season_options [区域名...]
    # --delay N 表示"按下回车后等待 N 秒再截屏"，用于框选需要手动展开的控件（如下拉框选项）
    # 不传区域名时按下面的完整清单依次标定，不需要的按 ESC 跳过
    args = sys.argv[1:]
    pre_delay = 0.0
    if "--delay" in args:
        idx = args.index("--delay")
        pre_delay = float(args[idx + 1])
        del args[idx:idx + 2]

    names = args or [
        # ---- 抢购阶段（我的关注页倒计时抢购）----
        "time", "buy", "verify", "refresh", "money", "skip", "price",
        # ---- 防卡死恢复用的返回按钮（可选：不标定时恢复动作改为按 ESC）----
        "back",
        # ---- 页面识别特征区域 ----
        "follow_count", "grade_panel_anchor", "dialog_anchor",
        "browse_anchor", "sale_tab",
        # ---- 返航链：大厅 -> 交易行 -> 典藏外观 ----
        "lobby_anchor", "lobby_market_btn", "market_tab_anchor", "appearance_tab",
        # ---- 典藏外观列表页 ----
        "filter_btn", "goods_list", "detail_buy", "my_follow_entry",
        # ---- 我的关注页排序下拉框（进关注页时自动切「按稀有度升序」）----
        "follow_sort", "follow_sort_options",
        # ---- 筛选弹窗 ----
        "season_combo", "season_options", "tier_row", "dialog_confirm",
        # ---- 在售列表页 ----
        "goods_grid", "grade_options", "grade_ok", "follow_star",
    ]
    regions = selector.select_multiple_regions(names, pre_delay=pre_delay)
    print(f"本次标定区域: {regions}")
    # 合并本次选择的区域后保存
    selector.regions.update(regions)
    selector.save_regions_to_file(config_path)

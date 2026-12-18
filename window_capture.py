# -*- coding: utf-8 -*-
# @Author: BugNotFound
# @Date: 2025-10-02 14:45:20
# @LastEditTime: 2025-10-07 14:59:39
# @FilePath: /DeltaForceScript/window_capture.py
# @Description: 窗口截图工具 - 包含Windows Graphics Capture API支持

import ctypes
from ctypes import wintypes
import logging
import os
import time
import weakref
from dataclasses import dataclass
from threading import RLock
from typing import Dict, Optional, Tuple

import dxcam
import win32gui
import cv2
import numpy as np

logger = logging.getLogger(__name__)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
VIEWPORT_CACHE_TTL = 0.25

_IGNORED_WINDOW_CLASSES = frozenset({
    "Chrome_WidgetWin_1",
    "MozillaWindowClass",
    "CabinetWClass",
    "ExploreWClass",
    "ConsoleWindowClass",
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "ApplicationFrameWindow",
})

_SELF_TITLE_KEYWORDS = ("脚本", "监控", "小窗", "区域预览")


@dataclass(frozen=True)
class GameWindowInfo:
    hwnd: int
    title: str
    class_name: str
    exe_name: str
    client_rect: Tuple[int, int, int, int]  # (left, top, right, bottom) in virtual screen coords

    @property
    def width(self) -> int:
        return self.client_rect[2] - self.client_rect[0]

    @property
    def height(self) -> int:
        return self.client_rect[3] - self.client_rect[1]


def _query_process_exe_name(pid: int) -> str:
    """读取窗口所属进程可执行文件名（无需额外特权）。"""
    if not pid or os.name != "nt":
        return ""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _window_pid(hwnd: int) -> int:
    if os.name != "nt":
        return 0
    pid = wintypes.DWORD(0)
    ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def _match_game_window_priority(title: str, class_name: str, exe_name: str) -> int:
    """判定窗口是否为《三角洲行动 / Delta Force》游戏主窗口，返回匹配优先级（0 表示不匹配）。"""
    stripped = (title or "").strip()
    if any(kw in stripped for kw in _SELF_TITLE_KEYWORDS):
        return 0
    exe_lower = (exe_name or "").lower()
    if exe_lower.startswith("deltaforceclient"):
        return 3
    if class_name == "UnrealWindow" and (
        stripped.startswith("三角洲行动") or stripped.lower().startswith("delta force")
    ):
        return 2
    if class_name not in _IGNORED_WINDOW_CLASSES and stripped in ("三角洲行动", "Delta Force"):
        return 1
    return 0


def find_game_window(exclude_pid: Optional[int] = None) -> Optional[GameWindowInfo]:
    """查找可见且未最小化的游戏窗口，返回其真实渲染客户区在虚拟桌面上的坐标。"""
    self_pid = os.getpid() if exclude_pid is None else exclude_pid
    candidates = []

    def enum_callback(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return True
            pid = _window_pid(hwnd)
            if pid and pid == self_pid:
                return True
            title = win32gui.GetWindowText(hwnd) or ""
            class_name = win32gui.GetClassName(hwnd) or ""
            exe_name = _query_process_exe_name(pid) if (
                class_name == "UnrealWindow"
                or "三角洲" in title
                or "delta" in title.lower()
            ) else ""
            priority = _match_game_window_priority(title, class_name, exe_name)
            if priority <= 0:
                return True
            _, _, cw, ch = win32gui.GetClientRect(hwnd)
            if cw < 640 or ch < 360:
                return True
            sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
            info = GameWindowInfo(
                hwnd=int(hwnd),
                title=title.strip() or exe_name,
                class_name=class_name,
                exe_name=exe_name,
                client_rect=(int(sx), int(sy), int(sx + cw), int(sy + ch)),
            )
            candidates.append((priority, cw * ch, info))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(enum_callback, None)
    except Exception as e:
        logger.debug("枚举游戏窗口失败: %s", e)
        return None

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def _query_dxgi_output_rects() -> Dict[Tuple[int, int], Tuple[int, int, int, int]]:
    """枚举各 DXGI 输出在虚拟桌面上的矩形坐标（跳过无输出显卡以对齐 dxcam 的 device_idx）。"""
    rects: Dict[Tuple[int, int], Tuple[int, int, int, int]] = {}
    try:
        from dxcam.dxcam import Device
        from dxcam.util.io import enum_dxgi_adapters
        d_idx = 0
        for p_adapter in enum_dxgi_adapters():
            device = Device(p_adapter)
            p_outputs = device.enum_outputs()
            if not p_outputs:
                continue
            for o_idx, p_output in enumerate(p_outputs):
                desc = p_output.GetDesc()
                rc = desc.DesktopCoordinates
                rects[(d_idx, o_idx)] = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
            d_idx += 1
    except Exception:
        pass
    return rects


def enum_windows_with_title():
    """枚举所有窗口并显示标题"""
    def enum_callback(hwnd, results):
        if win32gui.IsWindowVisible(hwnd):
            window_title = win32gui.GetWindowText(hwnd)
            if window_title:
                results.append((hwnd, window_title))
        return True

    windows = []
    win32gui.EnumWindows(enum_callback, windows)
    return windows


class WindowCapture():
    def __init__(self, device_idx: int = 0, output_idx: int = 0, max_buffer_len: int = 8,
                 auto_detect_window: bool = False):
        """初始化窗口捕获

        Args:
            device_idx: 设备索引
            output_idx: 输出屏幕索引（多屏幕时指定）
            auto_detect_window: 是否自动探测游戏窗口客户区（窗口化/多分辨率/副屏自适应）
        """
        logger.debug("DXGI 设备: %s", dxcam.device_info())
        logger.debug("DXGI 输出: %s", dxcam.output_info())
        self.device_idx = device_idx
        self.output_idx = output_idx
        self.max_buffer_len = max_buffer_len
        self.auto_detect_window = auto_detect_window
        self._last_frame: Optional[np.ndarray] = None
        self._last_frame_ts: float = 0.0
        self._capture_lock = RLock()
        self._retired_camera = None
        self.camera = None
        self._output_rects: Dict[Tuple[int, int], Tuple[int, int, int, int]] = (
            _query_dxgi_output_rects() if auto_detect_window else {}
        )
        self._cached_game_win: Optional[GameWindowInfo] = None
        self._cached_game_win_ts: float = 0.0
        self._last_logged_viewport: Optional[Tuple] = None
        self._create_camera()

    def _create_camera(self):
        self.camera = dxcam.create(
            device_idx=self.device_idx,
            output_idx=self.output_idx,
            output_color="BGR",
            max_buffer_len=self.max_buffer_len,
        )
        if self.camera is None:
            raise RuntimeError(
                f"窗口捕获初始化失败（device_idx={self.device_idx}, output_idx={self.output_idx}），请检查屏幕索引是否正确"
            )

    def capture_fresh(self) -> Tuple[Optional[np.ndarray], bool]:
        """尝试抓取一帧全新画面（不回退缓存）

        DXGI Desktop Duplication 在桌面像素未发生变化时返回 None（代表当前画面与上一帧
        100% 一致，并非错误）。抢购热路径利用此特性可在 <0.1ms 内跳过无变化帧。

        Returns:
            (frame, is_new): 若有新帧返回 (frame, True)；无新帧返回 (self._last_frame, False)
        """
        with self._capture_lock:
            if self.camera is None and not self.reconnect():
                return None, False
            try:
                frame = self.camera.grab()
            except Exception as e:
                logger.warning("DXGI 抓帧异常，尝试重建捕获实例: %s", str(e))
            else:
                if frame is not None and frame.size > 0:
                    self._last_frame = frame
                    self._last_frame_ts = time.perf_counter()
                    return frame, True
                return self._last_frame, False

            # 离开 except 后异常栈才会放开 grab() 对旧相机的引用。
            self.reconnect()
            return None, False

    def capture(self, max_cache_age: float = 1.2) -> Optional[np.ndarray]:
        """抓取画面；若当前瞬间无新帧（桌面静止），复用近期缓存帧

        解决同一毫秒内连续调用 capture()（如主循环截屏后紧接着 OCR 局部区域未传 frame）
        因 DXGI 无新帧返回 None 导致的识别失败问题。
        """
        with self._capture_lock:
            frame, is_new = self.capture_fresh()
            if is_new:
                return frame
            if frame is not None and (time.perf_counter() - self._last_frame_ts) <= max_cache_age:
                return frame
            return None

    def grab_region(self, region: Tuple[int, int, int, int],
                    allow_cached: bool = False,
                    max_cache_age: float = 0.5) -> Tuple[Optional[np.ndarray], bool]:
        """保存完整桌面帧，再裁出指定矩形区域 (left, top, right, bottom)。

        DXcam 0.0.5 的局部抓取也会消耗整屏更新，必须保留同帧其他区域供后续识别。

        Returns:
            (roi, is_new): 有新帧时返回 (roi, True)；无新帧时若 allow_cached 则从缓存裁剪返回 (roi, False)
        """
        with self._capture_lock:
            left, top, right, bottom = (int(v) for v in region)
            frame, is_new = self.capture_fresh()
            if frame is None or frame.size == 0:
                return None, False
            if not is_new and (not allow_cached or self.last_frame_age() > max_cache_age):
                return None, False
            h, w = frame.shape[:2]
            cl, ct = max(0, left), max(0, top)
            cr, cb = min(w, right), min(h, bottom)
            if cr <= cl or cb <= ct:
                return None, False
            return frame[ct:cb, cl:cr], is_new

    def last_frame_age(self) -> float:
        """距离最近一次成功抓到新帧的秒数；从未抓到过返回 inf"""
        with self._capture_lock:
            if self._last_frame is None:
                return float("inf")
            return time.perf_counter() - self._last_frame_ts

    def reconnect(self) -> bool:
        """释放当前 DXGI 捕获器并重建；若有其他持有者，则等下次抓帧重试。"""
        with self._capture_lock:
            self._last_frame = None
            self._last_frame_ts = 0.0
            if self.camera is not None:
                # DXcam 0.0.5 按输出弱缓存相机，最后一个强引用消失时才会释放 DXGI。
                self._retired_camera = weakref.ref(self.camera)
                self.camera = None
            if self._retired_camera is not None and self._retired_camera() is not None:
                return False
            try:
                self._create_camera()
            except Exception as e:
                logger.warning("DXGI 捕获实例重建失败: %s", str(e))
                return False
            self._retired_camera = None
            return True

    def get_output_origin(self) -> Tuple[int, int]:
        """当前捕获显示器在虚拟桌面坐标系中的左上角偏移（主屏为 (0, 0)）。"""
        rect = self._output_rects.get((self.device_idx, self.output_idx))
        if rect is not None:
            return rect[0], rect[1]
        return 0, 0

    def _refresh_game_window(self, force: bool = False) -> Optional[GameWindowInfo]:
        if not self.auto_detect_window:
            return None
        now = time.perf_counter()
        if not force and (now - self._cached_game_win_ts) <= VIEWPORT_CACHE_TTL:
            return self._cached_game_win
        info = find_game_window()
        self._cached_game_win = info
        self._cached_game_win_ts = now
        if info is not None and self._output_rects:
            cx = (info.client_rect[0] + info.client_rect[2]) // 2
            cy = (info.client_rect[1] + info.client_rect[3]) // 2
            cur_rect = self._output_rects.get((self.device_idx, self.output_idx))
            if not (cur_rect and cur_rect[0] <= cx < cur_rect[2] and cur_rect[1] <= cy < cur_rect[3]):
                for (d_idx, o_idx), rc in self._output_rects.items():
                    if d_idx == self.device_idx and rc[0] <= cx < rc[2] and rc[1] <= cy < rc[3]:
                        if o_idx != self.output_idx:
                            logger.info("[截屏] 检测到游戏窗口位于显示器 output_idx=%d，自动切换捕获目标", o_idx)
                            with self._capture_lock:
                                self.output_idx = o_idx
                                self.reconnect()
                        break
        return info

    def get_game_viewport(self, frame: Optional[np.ndarray] = None,
                          force_refresh: bool = False) -> Tuple[int, int, int, int]:
        """获取游戏画面在当前捕获帧中的视口 (vx, vy, vw, vh)。

        - 若启用了 auto_detect_window 且定位到《三角洲行动》窗口，返回其真实客户区在当前显示器帧内的偏移和宽高
          （自动剥离窗口标题栏与边框，完美兼容 1080p/900p/720p 窗口化及 2K/4K 无边框窗口）；
        - 否则回退为当前帧的完整尺寸 (0, 0, frame_w, frame_h)。
        """
        ref_frame = frame if (frame is not None and frame.size > 0) else self._last_frame
        fw, fh = (int(ref_frame.shape[1]), int(ref_frame.shape[0])) if (
            ref_frame is not None and ref_frame.size > 0
        ) else (0, 0)

        info = self._refresh_game_window(force=force_refresh)
        if info is not None:
            ox, oy = self.get_output_origin()
            vx = info.client_rect[0] - ox
            vy = info.client_rect[1] - oy
            vw = info.width
            vh = info.height
            # 确保客户区与当前捕获输出存在有效交集
            if vw >= 640 and vh >= 360 and (fw == 0 or (vx < fw and vy < fh and vx + vw > 0 and vy + vh > 0)):
                sig = ("window", info.title, vx, vy, vw, vh)
                if sig != self._last_logged_viewport:
                    self._last_logged_viewport = sig
                    logger.info("[视口] 已绑定游戏窗口「%s」客户区: %dx%d @ (%d, %d)",
                                info.title, vw, vh, vx, vy)
                return (vx, vy, vw, vh)

        if fw > 0 and fh > 0:
            sig = ("fullscreen", 0, 0, fw, fh)
            if self.auto_detect_window and sig != self._last_logged_viewport:
                self._last_logged_viewport = sig
                logger.info("[视口] 未检测到独立游戏窗口，按全屏画面 %dx%d 映射坐标", fw, fh)
            return (0, 0, fw, fh)

        out_rect = self._output_rects.get((self.device_idx, self.output_idx))
        if out_rect is not None:
            return (0, 0, out_rect[2] - out_rect[0], out_rect[3] - out_rect[1])
        return (0, 0, 1920, 1080)

    def describe_viewport(self, frame: Optional[np.ndarray] = None) -> str:
        """返回供界面日志展示的当前游戏视口描述。"""
        vx, vy, vw, vh = self.get_game_viewport(frame=frame, force_refresh=True)
        info = self._cached_game_win
        if info is not None and info.width == vw and info.height == vh:
            return f"已定位游戏窗口「{info.title}」客户区 {vw}×{vh} 偏移({vx},{vy})"
        return f"全屏桌面视口 {vw}×{vh}（未检测到独立游戏窗口）"

    def stop(self):
        with self._capture_lock:
            if self.camera and self.camera.is_capturing:
                self.camera.stop()
    
if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    wc = WindowCapture()
    from region_selector import RegionSelector
    selector = RegionSelector()
    selector.load_regions_from_file("regions_2k.json")
    frame = wc.capture()
    region = selector.get_region("verify")
    frame = frame[region[1]:region[3], region[0]:region[2]]
    # 打印中心色块颜色
    center_color = frame[frame.shape[0] // 2, frame.shape[1] // 2]
    print("Center color (BGR):", center_color)
    cv2.imwrite("screenshot.png", frame)
    wc.stop()

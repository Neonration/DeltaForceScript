"""Regression tests for windowed mode, multi-resolution scaling, multi-monitor, and Chinese user paths."""
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
import paddleocr  # noqa: F401

import launcher
import page_flow
from region_selector import RegionSelector
from window_capture import GameWindowInfo, WindowCapture, _match_game_window_priority

with patch('logging.FileHandler', return_value=logging.NullHandler()):
    import main_gui
    from main_gui import ScriptThread


class ViewportAndCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.repo_root = Path(__file__).resolve().parents[1]
        self.regions_path = self.repo_root / 'regions_2k.json'

    def test_window_priority_matches_game_and_rejects_self_or_browser(self):
        self.assertEqual(_match_game_window_priority('Delta Force 脚本监控', 'Qt670QWindowIcon', 'python.exe'), 0)
        self.assertEqual(_match_game_window_priority('Delta Force 小窗', 'Qt670QWindowToolSaveBits', 'python.exe'), 0)
        self.assertEqual(_match_game_window_priority('区域预览', 'Qt670QWindowIcon', 'python.exe'), 0)
        self.assertEqual(_match_game_window_priority('Delta Force', 'Chrome_WidgetWin_1', 'chrome.exe'), 0)
        self.assertEqual(_match_game_window_priority('三角洲行动', 'CabinetWClass', 'explorer.exe'), 0)
        self.assertEqual(
            _match_game_window_priority('三角洲行动  ', 'UnrealWindow', 'DeltaForceClient-Win64-Shipping.exe'), 3
        )
        self.assertEqual(_match_game_window_priority('三角洲行动  ', 'UnrealWindow', ''), 2)
        self.assertEqual(_match_game_window_priority('Delta Force', 'CustomHost', ''), 1)

    def test_1080p_window_on_2k_desktop_maps_regions_and_confirms_purchase(self):
        vx, vy = 320, 180
        before_desktop = np.zeros((1440, 2560, 3), dtype=np.uint8)
        popup_1080 = cv2.imread(str(Path(__file__).parent / 'fixtures' / 'purchase_confirm_2400.png'))
        popup_desktop = np.zeros((1440, 2560, 3), dtype=np.uint8)
        popup_desktop[vy:vy + 1080, vx:vx + 1920] = popup_1080
        frames = iter([before_desktop, popup_desktop])

        game_win = GameWindowInfo(
            hwnd=0x1234,
            title='三角洲行动',
            class_name='UnrealWindow',
            exe_name='DeltaForceClient-Win64-Shipping.exe',
            client_rect=(vx, vy, vx + 1920, vy + 1080),
        )

        with patch('window_capture.dxcam.create', return_value=SimpleNamespace(grab=lambda region=None: next(frames, None))), \
                patch('window_capture._query_dxgi_output_rects', return_value={(0, 0): (0, 0, 2560, 1440)}), \
                patch('window_capture.find_game_window', return_value=game_win):
            capture = WindowCapture(auto_detect_window=True)
            capture.capture()
            selector = RegionSelector(detect_display=False)
            selector.load_regions_from_file(str(self.regions_path))
            selector.set_viewport_provider(capture.get_game_viewport)

            self.assertEqual(capture.get_game_viewport(), (vx, vy, 1920, 1080))
            self.assertEqual(selector.get_region('buy'), (vx + 1486, vy + 907, vx + 1775, vy + 956))
            self.assertEqual(selector.get_region('verify'), (vx + 1082, vy + 679, vx + 1360, vy + 724))

            worker = ScriptThread(selector, capture, None, lambda: {})
            cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                       buy_to_verify_delay=0.1, verify_clicks=20, verify_interval=0)

            def read(named_regions, frame):
                rmap = dict(named_regions)
                tl, tt, tr, tb = rmap['purchase_title']
                if np.array_equal(frame[tt:tb, tl:tr], popup_1080[270:318, 495:740]):
                    return {
                        'purchase_title': [('外观购买', 0, 0, 1, 1)],
                        'purchase_remaining': [('剩余：23小时26分', 0, 0, 1, 1)],
                        'verify': [('2,400', 0, 0, 1, 1)],
                    }
                return {}

            def click(*args, **kwargs):
                if clicks.call_count == 2:
                    worker.stop()

            with patch.object(worker, 'ocr_regions_batch', side_effect=read), \
                    patch('main_gui.fast_click', side_effect=click) as clicks, \
                    patch('main_gui.precise_sleep'), patch('main_gui.press_esc') as esc:
                worker._buy_and_check(
                    cfg,
                    selector.get_region('buy'),
                    selector.get_region('verify'),
                    selector.get_region('money'),
                    '8422',
                    base_frame=before_desktop,
                )

        self.assertEqual(clicks.call_count, 2)
        self.assertEqual(clicks.call_args_list[0].args, (vx + 1630, vy + 931))
        self.assertEqual(clicks.call_args_list[1].args, (vx + 1221, vy + 701))
        esc.assert_not_called()

    def test_2k_and_4k_fullscreen_auto_scales_from_1080p_regions_and_default_regions(self):
        selector = RegionSelector(detect_display=False)
        selector.load_regions_from_file(str(self.regions_path))

        selector.set_viewport_provider(lambda: (0, 0, 2560, 1440))
        self.assertEqual(selector.get_region('browse_anchor'), (2260, 245, 2400, 375))
        self.assertEqual(selector.get_region('dialog_confirm'), (1200, 960, 1360, 1045))

        selector.set_viewport_provider(lambda: (0, 0, 3840, 2160))
        self.assertEqual(selector.get_region('time'), (3092, 1740, 3500, 1802))

        empty_selector = RegionSelector(detect_display=False)
        empty_selector.set_viewport_provider(lambda: (100, 50, 1920, 1080))
        self.assertEqual(page_flow.get_region(empty_selector, 'browse_anchor'), (100 + 1695, 50 + 184, 100 + 1800, 50 + 281))

    def test_upscaled_2k_and_4k_countdown_lock_icon_is_stripped(self):
        source = cv2.imread(str(Path(__file__).parent / 'fixtures' / 'countdown_13m13s.png'))
        for scale in (4 / 3, 2.0):
            with self.subTest(scale=scale):
                scaled = cv2.resize(
                    source,
                    (int(round(source.shape[1] * scale)), int(round(source.shape[0] * scale))),
                    interpolation=cv2.INTER_CUBIC,
                )
                padded = cv2.copyMakeBorder(scaled, 10, 10, 10, 10, cv2.BORDER_REPLICATE)
                cropped = ScriptThread._countdown_text_roi(padded)
                self.assertLess(cropped.shape[1], padded.shape[1] - int(10 * scale))

    def test_multi_monitor_switches_output_and_uses_virtual_desktop_mouse_coords(self):
        outputs = {
            (0, 0): (0, 0, 1920, 1080),
            (0, 1): (1920, 0, 4480, 1440),
        }
        game_win = GameWindowInfo(
            hwnd=0x2222,
            title='三角洲行动',
            class_name='UnrealWindow',
            exe_name='DeltaForceClient-Win64-Shipping.exe',
            client_rect=(1920 + 320, 180, 1920 + 2240, 1260),
        )
        created_outputs = []

        class _FakeCam:
            is_capturing = False
            def grab(self, region=None):
                return np.zeros((1440, 2560, 3), dtype=np.uint8)

        def fake_create(device_idx=0, output_idx=0, **kwargs):
            created_outputs.append((device_idx, output_idx))
            return _FakeCam()

        with patch('window_capture.dxcam.create', side_effect=fake_create), \
                patch('window_capture._query_dxgi_output_rects', return_value=outputs), \
                patch('window_capture.find_game_window', return_value=game_win):
            capture = WindowCapture(auto_detect_window=True)
            vp = capture.get_game_viewport(force_refresh=True)
            self.assertEqual(capture.output_idx, 1)
            self.assertEqual(capture.get_output_origin(), (1920, 0))
            self.assertEqual(vp, (320, 180, 1920, 1080))
            self.assertIn((0, 1), created_outputs)

        metrics = {0: 1920, 1: 1080, 76: 0, 77: 0, 78: 4480, 79: 1440}
        user32 = SimpleNamespace(GetSystemMetrics=lambda idx: metrics[idx])
        main_gui.set_input_origin(1920, 0)
        try:
            with patch.object(main_gui.ctypes, 'windll', SimpleNamespace(user32=user32)), \
                    patch('main_gui._send_mouse_event', return_value=1) as send_evt:
                main_gui.fast_move(500, 400)
            flags, nx, ny = send_evt.call_args.args
            self.assertTrue(flags & main_gui.MOUSEEVENTF_VIRTUALDESK)
            self.assertEqual(nx, int(round(2420 * 65535 / 4479)))
            self.assertEqual(ny, int(round(400 * 65535 / 1439)))
        finally:
            main_gui.set_input_origin(0, 0)

    def test_chinese_userprofile_allocates_ascii_paddlex_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            public_ascii = Path(tmp) / 'public_ascii'
            chinese_app = Path(tmp) / '桌面_三角洲脚本'
            chinese_env = {
                'USERPROFILE': r'C:\Users\王小明',
                'PUBLIC': str(public_ascii),
                'SystemDrive': 'C:',
            }
            resolved = launcher.resolve_ascii_paddlex_cache(chinese_app, chinese_env)
            self.assertIsNotNone(resolved)
            self.assertTrue(resolved.isascii())
            self.assertTrue(Path(resolved).is_dir())

            ascii_env = {'USERPROFILE': r'C:\Users\Administrator'}
            self.assertIsNone(launcher.resolve_ascii_paddlex_cache(Path(tmp), ascii_env))

            with patch.dict(os.environ, chinese_env, clear=True):
                picked = main_gui._ensure_ascii_paddlex_cache(str(chinese_app))
                self.assertEqual(picked, resolved)
                self.assertEqual(os.environ.get('PADDLE_PDX_CACHE_HOME'), resolved)


if __name__ == '__main__':
    unittest.main()

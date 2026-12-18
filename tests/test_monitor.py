"""Offscreen Qt tests; native hotkey registration and dispatch never reach Windows."""
import ctypes
import os
import unittest
from ctypes import wintypes
from pathlib import Path
from unittest.mock import Mock, patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PyQt6.QtCore import QByteArray, QPoint, QPointF, Qt
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QFont, QFontDatabase

import gui_monitor


class MonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != 'offscreen':
            raise unittest.SkipTest('GUI tests must run with the offscreen Qt platform')
        # Windows' offscreen plugin starts without a system font database.
        if not QFontDatabase.families():
            fonts = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
            for name in ('msyh.ttc', 'msyhbd.ttc'):
                if (fonts / name).is_file():
                    QFontDatabase.addApplicationFont(str(fonts / name))
            cls.app.setFont(QFont('Microsoft YaHei', 9))
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.api = Mock()
        self.api.RegisterHotKey.return_value = True
        self.api.UnregisterHotKey.return_value = True
        self.patch = patch.object(gui_monitor, '_hotkey_api', return_value=self.api)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.window = gui_monitor.MonitorWindow()
        self.addCleanup(self.window.close)

    def test_registers_no_repeat_hotkey_and_reports_success(self):
        self.api.RegisterHotKey.assert_called_once_with(
            int(self.window.winId()), gui_monitor.STOP_HOTKEY_ID,
            gui_monitor.MOD_NOREPEAT, gui_monitor.VK_F8)
        self.assertTrue(self.window._hotkey_registered)
        self.assertIn('已启用', self.window.hotkey_label.text())
        self.assertEqual(self.window.hotkey_label.text(), self.window.compact_window.hotkey_label.text())

    def test_compact_toggle_keeps_same_controller_state_and_restores_geometry(self):
        window = self.window
        start = Mock()
        window.controller.start_requested.connect(start)
        window.show()
        self.app.processEvents()
        window.on_start_clicked()
        window.update_status('监控中，等待解锁')
        window.update_timer('0', '4')
        controller = window.controller
        saved = window.saveGeometry()
        window.show_compact()
        self.app.processEvents()
        small = window.compact_window
        self.assertFalse(window.isVisible())
        self.assertTrue(small.isVisible())
        self.assertEqual(small.status_label.text(), window.status)
        self.assertEqual(small.timer_label.text(), '0分4秒')
        self.assertTrue(small.stop_btn.isEnabled())
        self.assertEqual(window._expanded_geometry, saved)
        small.move(18, 28)
        with patch.object(window, 'restoreGeometry', wraps=window.restoreGeometry) as restore:
            small.expand_btn.click()
        restore.assert_called_once_with(saved)
        self.assertTrue(window.isVisible())
        self.assertFalse(small.isVisible())
        window.show_compact()
        self.assertEqual(small.pos(), QPoint(18, 28))
        self.assertIs(window.controller, controller)
        self.assertTrue(window.is_running)
        start.assert_called_once()

    def test_compact_is_nonactivating_topmost_and_readable_offscreen(self):
        small = self.window.compact_window
        flags = small.windowFlags()
        self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(small.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.window.show_compact()
        self.app.processEvents()
        image = small.grab().toImage()  # Renders only this offscreen widget, not the desktop.
        self.assertEqual((image.width(), image.height()), (280, 146))
        self.assertGreater(image.pixelColor(1, 1).lightness(), 220)
        self.assertIn('#202124', small.styleSheet())
        self.assertTrue(small.rect().contains(small.stop_btn.geometry()))

    def test_compact_stop_and_main_stop_share_one_idempotent_signal(self):
        stop = Mock()
        self.window.controller.stop_requested.connect(stop)
        self.window.on_start_clicked()
        self.window.show_compact()
        self.window.compact_window.stop_btn.click()
        self.window.on_stop_clicked()
        stop.assert_called_once()
        self.assertFalse(self.window.is_running)
        self.assertFalse(self.window.compact_window.stop_btn.isEnabled())
        self.assertEqual(self.window.compact_window.status_label.text(), '已停止')

    def test_hotkey_dispatch_stops_hidden_monitor_once_without_windows_messages(self):
        stop = Mock()
        self.window.controller.stop_requested.connect(stop)
        self.window.on_start_clicked()
        self.window.show_compact()
        message = wintypes.MSG()
        message.message = gui_monitor.WM_HOTKEY
        message.wParam = gui_monitor.STOP_HOTKEY_ID
        # Direct Python callback using local memory: no SendInput, PostMessage or actual F8.
        for _ in range(2):
            result = self.window.nativeEvent(QByteArray(b'windows_generic_MSG'), ctypes.addressof(message))
            self.assertEqual(result, (True, 0))
        stop.assert_called_once()
        self.assertFalse(self.window.isVisible())
        self.assertTrue(self.window.compact_window.isVisible())
        self.api.UnregisterHotKey.assert_not_called()

    def test_registration_failure_is_visible_in_both_windows(self):
        self.window.close()
        self.api.RegisterHotKey.return_value = False
        window = gui_monitor.MonitorWindow()
        self.addCleanup(window.close)
        self.assertFalse(window._hotkey_registered)
        for label in (window.hotkey_label, window.compact_window.hotkey_label):
            self.assertIn('F8 不可用', label.text())
            self.assertNotIn('已启用', label.text())
        self.assertIn('注册失败', window.log_text.toPlainText())

    def test_unrelated_native_events_are_left_to_qt_without_stopping(self):
        stop = Mock()
        self.window.controller.stop_requested.connect(stop)
        self.window.on_start_clicked()
        message = wintypes.MSG()
        for registered, kind, key in (
                (False, gui_monitor.WM_HOTKEY, gui_monitor.STOP_HOTKEY_ID),
                (True, 1, gui_monitor.STOP_HOTKEY_ID),
                (True, gui_monitor.WM_HOTKEY, gui_monitor.STOP_HOTKEY_ID + 1)):
            self.window._hotkey_registered = registered
            message.message, message.wParam = kind, key
            self.assertEqual(self.window.nativeEvent(
                QByteArray(b'windows_generic_MSG'), ctypes.addressof(message)), (False, 0))
        self.assertTrue(self.window.is_running)
        stop.assert_not_called()

    def test_close_stops_once_unregisters_once_and_cleans_compact(self):
        stop = Mock()
        self.window.controller.stop_requested.connect(stop)
        self.window.on_start_clicked()
        self.window.show_compact()
        small = self.window.compact_window
        self.window.close()
        self.window._cleanup_monitor()
        stop.assert_called_once()
        self.api.UnregisterHotKey.assert_called_once_with(
            self.window._hotkey_hwnd, gui_monitor.STOP_HOTKEY_ID)
        self.assertFalse(small.isVisible())
        self.assertIsNone(self.window.compact_window)
        self.assertFalse(self.window._hotkey_registered)

    def test_closing_compact_restores_main_without_stopping_or_unregistering(self):
        stop = Mock()
        self.window.controller.stop_requested.connect(stop)
        self.window.on_start_clicked()
        self.window.show_compact()
        self.window.compact_window.close()
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window.compact_window.isVisible())
        self.assertTrue(self.window.is_running)
        stop.assert_not_called()
        self.api.UnregisterHotKey.assert_not_called()

    def test_minimizing_main_enters_compact_and_expand_restores_normal_window(self):
        self.window.show()
        self.window.showMinimized()
        self.app.processEvents()
        self.assertFalse(self.window.isVisible())
        self.assertTrue(self.window.compact_window.isVisible())
        self.window.expand_window()
        self.app.processEvents()
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window.isMinimized())
        self.assertFalse(self.window.compact_window.isVisible())

    def test_registration_falls_back_to_ctrl_f8_when_f8_is_occupied(self):
        self.window.close()
        self.api.RegisterHotKey.reset_mock()
        self.api.RegisterHotKey.side_effect = [False, True]
        window = gui_monitor.MonitorWindow()
        self.addCleanup(window.close)
        self.assertTrue(window._hotkey_registered)
        self.assertEqual(self.api.RegisterHotKey.call_count, 2)
        self.assertEqual(
            self.api.RegisterHotKey.call_args_list[1].args,
            (int(window.winId()), gui_monitor.STOP_HOTKEY_ID,
             gui_monitor.MOD_CONTROL | gui_monitor.MOD_NOREPEAT, gui_monitor.VK_F8),
        )
        for label in (window.hotkey_label, window.compact_window.hotkey_label):
            self.assertIn('Ctrl+F8', label.text())
            self.assertIn('已启用', label.text())

    def test_compact_default_position_avoids_ocr_regions_and_uses_window_margin(self):
        self.window.show_compact(game_viewport=(320, 180, 1920, 1080))
        self.assertEqual(self.window.compact_window.pos(), QPoint(16, 16))
        self.window.close()
        window2 = gui_monitor.MonitorWindow()
        self.addCleanup(window2.close)
        window2.show_compact(game_viewport=(0, 0, 1920, 1080))
        pos = window2.compact_window.pos()
        self.assertGreaterEqual(pos.x(), 400)
        self.assertEqual(pos.y(), 12)

    def test_drag_uses_widget_coordinates_without_moving_the_mouse(self):
        small = self.window.compact_window
        small.move(10, 20)
        press = Mock()
        press.button.return_value = Qt.MouseButton.LeftButton
        press.globalPosition.return_value = QPointF(30, 40)
        small.mousePressEvent(press)
        move = Mock()
        move.buttons.return_value = Qt.MouseButton.LeftButton
        move.globalPosition.return_value = QPointF(80, 100)
        small.mouseMoveEvent(move)
        self.assertEqual(small.pos(), QPoint(60, 80))
        move.accept.assert_called_once()


if __name__ == '__main__':
    unittest.main()

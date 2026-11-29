import logging
import unittest
from unittest.mock import Mock, patch

import paddleocr

with patch('logging.FileHandler', return_value=logging.NullHandler()):
    import main_gui


class StartupTests(unittest.TestCase):
    def test_stop_does_not_block_gui_and_restart_waits_for_worker_exit(self):
        app, window, worker = Mock(), Mock(), Mock()
        screen = app.primaryScreen.return_value.availableGeometry.return_value
        screen.x.return_value = screen.y.return_value = 0
        screen.width.return_value, screen.height.return_value = 1920, 1080
        frame = window.frameGeometry.return_value
        frame.width.return_value, frame.height.return_value = 350, 830
        window.get_config.return_value = {'buy_click_delay': 0}

        def event_loop():
            worker.isRunning.return_value = True
            window.controller.start_requested.connect.call_args.args[0]()
            window.is_running = False
            window.controller.stop_requested.connect.call_args.args[0]()
            worker.stop.assert_called_once_with()
            worker.wait.assert_not_called()
            window.start_btn.setEnabled.assert_called_with(False)
            worker.finished.connect.call_args.args[0]()
            window.start_btn.setEnabled.assert_called_with(True)
            return 0

        app.exec.side_effect = event_loop
        with patch('main_gui.QApplication', return_value=app), \
                patch('main_gui.RegionSelector'), patch('main_gui.WindowCapture'), \
                patch('main_gui.create_ocr'), patch('main_gui.MonitorWindow', return_value=window), \
                patch('main_gui.ScriptThread', return_value=worker):
            with self.assertRaises(SystemExit) as result:
                main_gui.main()
        self.assertEqual(result.exception.code, 0)

    def test_ocr_failure_closes_capture_and_exits_with_failure(self):
        capture = Mock()
        with patch('main_gui.QApplication'), patch('main_gui.RegionSelector'), \
                patch('main_gui.WindowCapture', return_value=capture), \
                patch('main_gui.create_ocr', side_effect=RuntimeError('model unavailable')), \
                patch('main_gui.MonitorWindow') as window, patch('main_gui.logger'):
            with self.assertRaises(SystemExit) as result:
                main_gui.main()
        self.assertEqual(result.exception.code, 1)
        capture.stop.assert_called_once_with()
        window.assert_not_called()


if __name__ == '__main__':
    unittest.main()

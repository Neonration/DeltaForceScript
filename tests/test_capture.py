import unittest
import weakref
from unittest.mock import Mock, call, patch

import numpy as np

from window_capture import WindowCapture


class FakeCamera:
    def __init__(self):
        self.frame = None
        self.broken = False

    def grab(self, region=None):
        if self.broken:
            raise RuntimeError("capture failed")
        return self.frame


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.instances = weakref.WeakValueDictionary()
        self.created = 0
        self.create_fails = False
        backend = Mock()
        backend.create.side_effect = self.create_camera
        mock_backend = patch('window_capture.dxcam', backend)
        mock_backend.start()
        self.addCleanup(mock_backend.stop)
        self.capture = WindowCapture()
        self.frame = np.zeros((4, 4, 3), dtype=np.uint8)
        self.capture.camera.frame = self.frame
        self.assertIs(self.capture.capture(), self.frame)

    def create_camera(self, device_idx, output_idx, **kwargs):
        if self.create_fails:
            raise RuntimeError("output unavailable")
        key = (device_idx, output_idx)
        if key not in self.instances:
            camera = FakeCamera()
            self.instances[key] = camera
            self.created += 1
        return self.instances[key]

    def assert_reconnected(self, old):
        self.assertIsNone(old())
        self.assertEqual(self.created, 2)
        self.assertIs(self.capture.camera, self.instances[(0, 0)])
        self.assertEqual(self.capture.last_frame_age(), float('inf'))
        self.assertIsNone(self.capture.capture())
        self.assertEqual(self.capture.grab_region((0, 0, 2, 2), allow_cached=True),
                         (None, False))
        fresh = np.ones_like(self.frame)
        self.capture.camera.frame = fresh
        self.assertIs(self.capture.capture(), fresh)

    def test_reconnect_replaces_camera_and_clears_frame(self):
        old = weakref.ref(self.capture.camera)
        rebuilt = self.capture.reconnect()
        self.assert_reconnected(old)
        self.assertTrue(rebuilt)

    def test_grab_error_releases_traceback_before_reconnect(self):
        old = weakref.ref(self.capture.camera)
        self.capture.camera.broken = True
        with self.assertLogs('window_capture', level='WARNING'):
            self.assertEqual(self.capture.capture_fresh(), (None, False))
        self.assert_reconnected(old)

    def test_other_owner_can_keep_using_camera_while_reconnect_is_deferred(self):
        other = WindowCapture()
        self.assertIs(other.camera, self.capture.camera)
        self.assertFalse(self.capture.reconnect())
        frame, fresh = self.capture.capture_fresh()
        self.assertIsNone(frame)
        self.assertFalse(fresh)
        self.assertIs(other.capture(), self.frame)
        self.assertEqual(self.created, 1)
        del other
        self.assertEqual(self.capture.grab_region((0, 0, 2, 2), allow_cached=True),
                         (None, False))
        self.assertEqual(self.created, 2)

    def test_failed_recreation_retries_without_returning_stale_image(self):
        old = weakref.ref(self.capture.camera)
        self.create_fails = True
        with self.assertLogs('window_capture', level='WARNING'):
            self.assertFalse(self.capture.reconnect())
            self.assertIsNone(self.capture.capture())
        self.assertIsNone(old())
        self.create_fails = False
        self.assertEqual(self.capture.capture_fresh(), (None, False))
        self.assert_reconnected(old)

    def test_region_capture_preserves_the_only_new_full_frame_for_static_page(self):
        purchase = np.full_like(self.frame, 20)
        pending = [purchase, None, None]

        def grab(region=None):
            frame = pending.pop(0)
            if frame is not None and region is not None:
                left, top, right, bottom = region
                return frame[top:bottom, left:right].copy()
            return frame

        with patch.object(self.capture.camera, 'grab', side_effect=grab) as camera, \
                patch('window_capture.time.perf_counter', return_value=100.0):
            roi, fresh = self.capture.grab_region((1, 1, 3, 3))
            self.assertTrue(fresh)
            np.testing.assert_array_equal(roi, purchase[1:3, 1:3])
            cached, fresh = self.capture.capture_fresh()
            self.assertFalse(fresh)
            np.testing.assert_array_equal(cached, purchase)
            np.testing.assert_array_equal(self.capture.capture(max_cache_age=0.5), purchase)
        self.assertEqual(camera.call_args_list, [call()] * 3)
        # 原来的关注页对象不应被局部新图改成混合画面。
        np.testing.assert_array_equal(self.frame, np.zeros_like(self.frame))

    def test_static_region_cache_requires_permission_and_does_not_refresh_frame_age(self):
        with patch('window_capture.time.perf_counter', return_value=100.0):
            self.capture.capture_fresh()
        self.capture.camera.frame = None
        with patch('window_capture.time.perf_counter', return_value=100.1):
            self.assertEqual(self.capture.grab_region((1, 1, 3, 3)), (None, False))
            roi, fresh = self.capture.grab_region((1, 1, 3, 3), allow_cached=True)
            self.assertFalse(fresh)
            np.testing.assert_array_equal(roi, self.frame[1:3, 1:3])
            self.assertAlmostEqual(self.capture.last_frame_age(), 0.1)
        with patch('window_capture.time.perf_counter', return_value=100.6):
            self.assertEqual(self.capture.grab_region((1, 1, 3, 3), allow_cached=True,
                                                      max_cache_age=0.5), (None, False))
            self.assertIsNone(self.capture.capture(max_cache_age=0.5))

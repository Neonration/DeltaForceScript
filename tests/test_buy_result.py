import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np
import cv2
import paddleocr

with patch('logging.FileHandler', return_value=logging.NullHandler()):
    from main_gui import ScriptThread
from window_capture import WindowCapture


class BuyResultTests(unittest.TestCase):
    def test_single_popup_frame_can_be_reused_for_confirmation(self):
        regions = {'verify': (1082, 679, 1360, 724), 'follow_count': (86, 929, 254, 966),
                   'skip': (1575, 855, 1920, 990)}
        before = np.zeros((1080, 1920, 3), dtype=np.uint8)
        popup = cv2.imread(str(Path(__file__).parent / 'fixtures' / 'purchase_confirm_2400.png'))
        frames = iter([before, popup])

        def grab(region=None):
            frame = next(frames, None)
            if frame is None or region is None:
                return frame
            l, t, r, b = region
            return frame[t:b, l:r]

        with patch('window_capture.dxcam.create', return_value=SimpleNamespace(grab=grab)):
            capture = WindowCapture()
        capture.capture()
        worker = ScriptThread(SimpleNamespace(get_region=regions.get), capture, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0.1, verify_clicks=20, verify_interval=0)

        def read(_regions, frame):
            if np.array_equal(frame[270:318, 495:740], popup[270:318, 495:740]):
                return {'purchase_title': [('外观购买', 0, 0, 1, 1)],
                        'purchase_remaining': [('剩余：23小时26分', 0, 0, 1, 1)],
                        'verify': [('2,400', 0, 0, 1, 1)]}
            return {}

        def click(*args, **kwargs):
            if clicks.call_count == 2:
                worker.stop()

        with patch.object(worker, 'ocr_regions_batch', side_effect=read), \
                patch('main_gui.fast_click', side_effect=click) as clicks, \
                patch('main_gui.precise_sleep'), patch('main_gui.press_esc') as esc:
            worker._buy_and_check(cfg, (1486, 907, 1775, 956), regions['verify'],
                                  (1720, 39, 1774, 67), '8422', base_frame=before)
        self.assertEqual(clicks.call_count, 2)
        self.assertEqual(clicks.call_args_list[-1].args, (1221, 701))
        esc.assert_not_called()

    def test_purchase_state_requires_same_frame_unlock_text_and_price(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        cases = [
            ('外观购买', '0分0秒后解锁购买', '7,500', '', '', 'open'),
            ('外观购买', '剩余：23小时26分', '7，500', '我的关注: 1/150', '', 'open'),
            ('外观购买', '', '7,500', '', '', 'pending'),
            ('外观购买', '0分0秒', '7,500', '', '', 'pending'),
            ('外观购买', '分0秒后解锁购买', '7,500', '', '', 'pending'),
            ('外观购买', '', '', '我的关注: 1/150', '跳过', 'pending'),
            ('外观购买', '0分0秒后解锁购买', '0', '', '', 'pending'),
            ('外观购买', '0分0秒后解锁购买', '余额不足', '', '', 'pending'),
            ('', '', '7,500', '', '', 'unknown'),
            ('', '', '', '我的关注: 1/150', '', 'closed'),
            ('', '', '', '', '跳过', 'closed'),
            ('', '', '', '', '', 'unknown'),
        ]
        for title, remaining, price, follow, skip, expected in cases:
            with self.subTest(title=title, remaining=remaining, price=price, follow=follow, skip=skip):
                batch = {name: [(text, 0, 0, 1, 1)] for name, text in
                         [('purchase_title', title), ('purchase_remaining', remaining), ('verify', price),
                          ('follow_count', follow), ('skip', skip)]}
                with patch.object(worker, 'ocr_regions_batch', return_value=batch) as read, \
                        patch.object(worker, 'capture') as capture:
                    self.assertEqual(worker._purchase_page_state(frame), expected)
                self.assertIs(read.call_args.args[1], frame)
                self.assertEqual(dict(read.call_args.args[0])['purchase_title'], (495, 270, 740, 318))
                capture.assert_not_called()

    def test_obscured_title_requires_purchase_remaining_text_and_price(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        for remaining, price, expected in [('剩余: 11小时52分', '3,900', 'open'),
                                           ('剩余：2天23小时', '3,390', 'open'),
                                           ('剩余:11小时52分', '', 'pending'),
                                           ('3分45秒后解锁购买', '3,900', 'locked'),
                                           ('剩余', '3,900', 'unknown')]:
            batch = {'purchase_remaining': [(remaining, 0, 0, 1, 1)],
                     'verify': [(price, 0, 0, 1, 1)]}
            with self.subTest(remaining=remaining, price=price), \
                    patch.object(worker, 'ocr_regions_batch', return_value=batch):
                self.assertEqual(worker._purchase_page_state(frame), expected)

        for remaining in ('0分1秒后解锁购买', '10分0秒后解锁购买'):
            batch = {'purchase_title': [('外观购买', 0, 0, 1, 1)],
                     'purchase_remaining': [(remaining, 0, 0, 1, 1)],
                     'verify': [('6,000', 0, 0, 1, 1)]}
            with self.subTest(visible_title=True, remaining=remaining), \
                    patch.object(worker, 'ocr_regions_batch', return_value=batch):
                self.assertEqual(worker._purchase_page_state(frame), 'locked')

    def test_recorded_zero_second_page_reaches_confirmation_with_title_obscured(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        region = (1082, 679, 1360, 724)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        cfg = dict(buy_click_delay=0.08, buy_clicks=24, buy_interval=0.05,
                   buy_to_verify_delay=0.1, verify_clicks=20, verify_interval=0.03)
        observation = {'purchase_title': 'orce自动购请避开左下角关注数量和右侧倒计',
                       'purchase_remaining': '0分0秒后解锁购买', 'verify': '6,000',
                       'follow_count': '', 'skip': ''}
        batch = {name: [(text, 0, 0, 1, 1)] for name, text in observation.items()}

        def clicked(*args, **kwargs):
            if clicks.call_count == 2:
                worker.stop()

        with patch.object(worker, 'capture', return_value=frame), \
                patch.object(worker, 'ocr_regions_batch', return_value=batch), \
                patch('main_gui.fast_click', side_effect=clicked) as clicks, \
                patch('main_gui.precise_sleep'), patch('main_gui.press_esc') as esc:
            worker._buy_and_check(cfg, (1486, 907, 1775, 956), region,
                                  (1720, 39, 1774, 67), '8422', base_frame=frame)
        self.assertEqual(clicks.call_count, 2)
        self.assertEqual(clicks.call_args_list[-1].args, (1221, 701))
        esc.assert_not_called()

    def test_obscured_title_on_just_unlocked_purchase_uses_zero_second_text(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 24, 16)),
                              None, None, lambda: {})
        for remaining, price, expected in [
            ('0分0秒后解锁购买', '6,000', 'open'),
            ('0 分 0 秒 后解锁购买', '6,000', 'open'),
            ('0分1秒后解锁购买', '6,000', 'locked'),
            ('1分0秒后解锁购买', '6,000', 'locked'),
            ('10分0秒后解锁购买', '6,000', 'locked'),
            ('0分0秒后解锁购买', '', 'pending'),
            ('0分0秒后解锁购买', '0', 'pending'),
            ('0分0秒后解锁购买', '已售出', 'pending'),
            ('0分0秒', '6,000', 'unknown'),
            ('', '6,000', 'unknown'),
        ]:
            batch = {'purchase_title': [('orce自动购请避开左下角关注数量和右侧倒计', 0, 0, 1, 1)],
                     'purchase_remaining': [(remaining, 0, 0, 1, 1)],
                     'verify': [(price, 0, 0, 1, 1)]}
            with self.subTest(remaining=remaining, price=price), \
                    patch.object(worker, 'ocr_regions_batch', return_value=batch):
                self.assertEqual(worker._purchase_page_state(frame), expected)

    def test_real_hover_collision_does_not_mark_purchase_page_closed(self):
        folder = Path(__file__).parent / 'fixtures'
        frame = cv2.imread(str(folder / 'purchase_hover.png'))
        follow = cv2.imread(str(folder / 'verify_follow_hover_collision.png'))
        verify = (1082, 679, 1360, 724)
        roi = frame[verify[1]:verify[3], verify[0]:verify[2]]
        def thumb(image):
            return cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (96, 24),
                              interpolation=cv2.INTER_AREA)
        old_diff = float(np.mean(cv2.absdiff(thumb(roi), thumb(follow)) > 20))
        self.assertGreater(old_diff, 0)
        self.assertLess(old_diff, 0.08)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: verify), None, None, lambda: {})
        batch = {'purchase_title': [('外观购买', 0, 0, 1, 1)],
                 'purchase_remaining': [('剩余：11小时52分', 0, 0, 1, 1)],
                 'verify': [('3,500', 0, 0, 1, 1)]}
        with patch.object(worker, 'ocr_regions_batch', return_value=batch):
            self.assertEqual(worker._purchase_page_state(frame), 'open')

    def test_missing_follow_text_or_frame_does_not_press_escape(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=1, verify_interval=0)
        for post_frame in (frame, None):
            with self.subTest(frame_available=post_frame is not None):
                worker = ScriptThread(SimpleNamespace(get_region=lambda name: region),
                                      None, None, lambda: {})
                with patch.object(worker, 'capture_fresh', return_value=(frame, True)), \
                        patch.object(worker, '_purchase_page_state', side_effect=['open', 'open', 'unknown']), \
                        patch.object(worker, 'capture', side_effect=[frame, frame] + [post_frame] * 8), \
                        patch.object(worker, 'ocr_regions_batch', return_value={}), \
                        patch.object(worker, 'ocr_region', return_value=''), \
                        patch.object(worker, '_try_skip_result_page'), \
                        patch('main_gui.fast_click'), patch('main_gui.precise_sleep'), \
                        patch('main_gui.press_esc') as esc:
                    result = worker._buy_and_check(cfg, region, region, region, '8422',
                                                   base_frame=frame)
                esc.assert_not_called()
                self.assertEqual(result, (None, ''))

    def test_closed_popup_stops_confirmation_without_an_extra_click(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region),
                              None, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
        with patch.object(worker, 'capture_fresh', return_value=(frame, True)), \
                patch.object(worker, '_purchase_page_state', side_effect=['open', 'open', 'open', 'closed', 'closed']), \
                patch.object(worker, 'capture', return_value=frame), \
                patch.object(worker, 'ocr_regions_batch', return_value={}), \
                patch.object(worker, 'ocr_region', return_value='8422'), \
                patch('main_gui.fast_click') as clicks, patch('main_gui.precise_sleep'), \
                patch('main_gui.press_esc') as esc:
            worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
        self.assertEqual(clicks.call_count, 3)  # 一次购买、两次确认，闭合后不再点击。
        esc.assert_not_called()

    def test_missing_starting_balance_cannot_be_reported_as_failure(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region),
                              None, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=1, verify_interval=0)
        with patch.object(worker, 'capture_fresh', return_value=(frame, True)), \
                patch.object(worker, '_purchase_page_state', side_effect=['open', 'open', 'closed']), \
                patch.object(worker, 'capture', return_value=frame), \
                patch.object(worker, 'ocr_regions_batch', return_value={}), \
                patch.object(worker, 'ocr_region', return_value='8000'), \
                patch('main_gui.fast_click'), patch('main_gui.precise_sleep'), \
                patch('main_gui.press_esc') as esc:
            result = worker._buy_and_check(cfg, region, region, region, '', base_frame=frame)
        self.assertEqual(result, (None, '8000'))
        esc.assert_not_called()

    def test_confirmation_rechecks_after_delay_before_its_first_click(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0.3, verify_clicks=20, verify_interval=0)
        clock = [100.0]
        sample_times = []

        def fresh(**kwargs):
            sample_times.append(clock[0])
            return frame

        with patch('main_gui.time.perf_counter', side_effect=lambda: clock[0]), \
                patch('main_gui.precise_sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                patch.object(worker, 'capture_fresh', return_value=(frame, True)), \
                patch.object(worker, '_purchase_page_state', side_effect=['open', 'closed', 'closed']), \
                patch.object(worker, 'capture', side_effect=fresh), \
                patch.object(worker, 'ocr_regions_batch', return_value={}), \
                patch.object(worker, 'ocr_region', return_value='8422'), \
                patch('main_gui.fast_click') as click, patch('main_gui.press_esc') as esc:
            worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
        self.assertEqual(sample_times[0], 100.0)  # 先识别开页，再等待用户配置的确认延迟。
        self.assertGreaterEqual(sample_times[1], 100.3)
        click.assert_called_once()  # 延迟期间已离开购买页，不能再发第一次确认。
        esc.assert_not_called()

    def test_unknown_or_missing_confirmation_frame_times_out_without_input_or_escape(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
        for available in (False, True):
            worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
            messages = []
            worker.status_updated.connect(messages.append)
            samples = [frame]

            def take_frame(**kwargs):
                return samples.pop() if samples else frame if available else None

            def read_state(_frame):
                return 'open' if state.call_count == 1 else 'unknown'

            with self.subTest(available=available), \
                    patch('main_gui.time.perf_counter', return_value=100.0), \
                    patch('main_gui.precise_sleep'), \
                    patch.object(worker, '_purchase_page_state', side_effect=read_state) as state, \
                    patch.object(worker, 'capture', side_effect=take_frame) as capture, \
                    patch('main_gui.fast_click') as click, patch('main_gui.press_esc') as esc:
                result = worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
            self.assertEqual(result, (None, ''))
            click.assert_called_once()
            esc.assert_not_called()
            self.assertLessEqual(capture.call_count, 253)
            self.assertEqual(state.call_count, capture.call_count)
            self.assertTrue(any('保留画面' in message for message in messages))

    def test_unknown_confirmation_can_recover_without_spending_click_limit(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=2, verify_interval=0)
        with patch.object(worker, 'capture_fresh', return_value=(frame, True)), \
                patch.object(worker, '_purchase_page_state', side_effect=['open', 'unknown', 'open', 'open', 'closed']), \
                patch.object(worker, 'capture', return_value=frame), \
                patch.object(worker, 'ocr_regions_batch', return_value={}), \
                patch.object(worker, 'ocr_region', return_value='8422'), \
                patch('main_gui.precise_sleep'), patch('main_gui.fast_click') as click, \
                patch('main_gui.press_esc') as esc:
            worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
        self.assertEqual(click.call_count, 3)
        esc.assert_not_called()

    def test_pending_purchase_page_stops_entry_clicks_without_confirmation(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=24, buy_interval=0.05,
                   buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
        clock = [100.0]
        with patch('main_gui.time.perf_counter', side_effect=lambda: clock[0]), \
                patch('main_gui.precise_sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                patch.object(worker, '_purchase_page_state', return_value='pending'), \
                patch.object(worker, 'capture', return_value=frame), \
                patch.object(worker, 'capture_fresh') as fresh, \
                patch('main_gui.fast_click') as clicks, patch('main_gui.press_esc') as esc:
            result = worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
        self.assertEqual(result, (None, ''))
        clicks.assert_called_once()  # 标题已经说明购买页打开，缺解锁字样不能再点入口或付款。
        fresh.assert_not_called()
        esc.assert_not_called()
        self.assertGreaterEqual(clock[0], 108.0)
        self.assertLessEqual(clock[0], 108.01)

    def test_locked_page_tolerates_unknown_for_more_than_one_second_before_unlock(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=24, buy_interval=0.05,
                   buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
        clock = [100.0]
        clicked_at = []

        def read_state(_frame):
            if state.call_count == 1:
                worker._purchase_seconds = 5
                return 'locked'
            return 'unknown' if clock[0] < 102.0 else 'open'

        def clicked(*args, **kwargs):
            clicked_at.append(clock[0])
            if len(clicked_at) == 2:
                worker.stop()

        with patch('main_gui.time.perf_counter', side_effect=lambda: clock[0]), \
                patch('main_gui.precise_sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                patch.object(worker, '_purchase_page_state', side_effect=read_state) as state, \
                patch.object(worker, 'capture', return_value=frame), \
                patch.object(worker, 'capture_fresh') as fresh, \
                patch('main_gui.fast_click', side_effect=clicked), patch('main_gui.press_esc') as esc:
            worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
        self.assertEqual(len(clicked_at), 2)
        self.assertGreaterEqual(clicked_at[1], 102.0)
        self.assertLess(clicked_at[1], 108.0)
        fresh.assert_not_called()
        esc.assert_not_called()

    def test_locked_page_unknown_wait_cannot_extend_the_unlock_deadline(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=24, buy_interval=0.05,
                   buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
        clock = [100.0]

        def read_state(_frame):
            if state.call_count == 1:
                worker._purchase_seconds = 5
                return 'locked'
            return 'unknown'

        with patch('main_gui.time.perf_counter', side_effect=lambda: clock[0]), \
                patch('main_gui.precise_sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                patch.object(worker, '_purchase_page_state', side_effect=read_state) as state, \
                patch.object(worker, 'capture', return_value=frame), \
                patch('main_gui.fast_click') as clicks, patch('main_gui.press_esc') as esc:
            result = worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
        self.assertEqual(result, (None, ''))
        clicks.assert_called_once()
        esc.assert_not_called()
        self.assertGreaterEqual(clock[0], 108.0)
        self.assertLessEqual(clock[0], 108.01)

    def test_confirmation_retry_uses_short_cache_window_and_waits_for_frame(self):
        region = (0, 0, 24, 16)
        frame, fresh_frame = [np.full((16, 24, 3), value, dtype=np.uint8) for value in range(2)]
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
        clock = [100.0]
        clicked_at = []

        def read_state(sample):
            return 'open' if sample is not None else 'unknown'

        def take_frame(**kwargs):
            if len(clicked_at) < 2:
                self.assertEqual(kwargs, {})
                return frame
            self.assertEqual(kwargs, {'max_cache_age': 0.15})
            return fresh_frame if clock[0] >= 100.2 else None

        def clicked(*args, **kwargs):
            clicked_at.append(clock[0])
            if len(clicked_at) == 3:
                worker.stop()

        with patch('main_gui.time.perf_counter', side_effect=lambda: clock[0]), \
                patch('main_gui.precise_sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                patch.object(worker, '_purchase_page_state', side_effect=read_state), \
                patch.object(worker, 'capture', side_effect=take_frame) as capture, \
                patch.object(worker, 'capture_fresh') as fresh, \
                patch('main_gui.fast_click', side_effect=clicked), patch('main_gui.press_esc') as esc:
            worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
        self.assertEqual(len(clicked_at), 3)
        self.assertEqual(clicked_at[:2], [100.0, 100.0])
        self.assertGreaterEqual(clicked_at[2], 100.2)
        self.assertGreater(capture.call_count, 3)
        fresh.assert_not_called()
        esc.assert_not_called()

    def test_no_new_frame_after_confirmation_does_not_repeat_cached_click(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
        clock = [100.0]

        def read_state(sample):
            return 'open' if sample is not None else 'unknown'

        def take_frame(**kwargs):
            if clicks.call_count < 2:
                self.assertEqual(kwargs, {})
                return frame
            self.assertEqual(kwargs, {'max_cache_age': 0.15})
            return None

        with patch('main_gui.time.perf_counter', side_effect=lambda: clock[0]), \
                patch('main_gui.precise_sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                patch.object(worker, '_purchase_page_state', side_effect=read_state), \
                patch.object(worker, 'capture', side_effect=take_frame) as capture, \
                patch.object(worker, 'capture_fresh') as fresh, \
                patch('main_gui.fast_click') as clicks, patch('main_gui.press_esc') as esc:
            result = worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
        self.assertEqual(result, (None, ''))
        self.assertEqual(clicks.call_count, 2)  # 一次入口、一次确认；之后旧画面不能再消费点击额度。
        self.assertGreater(capture.call_count, 2)
        fresh.assert_not_called()
        self.assertLessEqual(clock[0], 101.01)
        esc.assert_not_called()

    def test_stop_or_pause_during_confirmation_page_ocr_suppresses_click(self):
        region = (0, 0, 24, 16)
        frame = np.zeros((16, 24, 3), dtype=np.uint8)
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
        for action in ('stop', 'pause'):
            worker = ScriptThread(SimpleNamespace(get_region=lambda name: region), None, None, lambda: {})

            def read_state(_frame):
                if state.call_count == 1:
                    return 'open'
                getattr(worker, action)()
                return 'open'

            with self.subTest(action=action), \
                    patch.object(worker, 'capture_fresh', return_value=(frame, True)), \
                    patch.object(worker, '_purchase_page_state', side_effect=read_state) as state, \
                    patch.object(worker, 'capture', return_value=frame) as capture, \
                    patch('main_gui.fast_click') as click, patch('main_gui.press_esc') as esc:
                result = worker._buy_and_check(cfg, region, region, region, '8422', base_frame=frame)
            self.assertEqual(result, (False, '8422'))
            click.assert_called_once()
            self.assertEqual(capture.call_count, 2)
            esc.assert_not_called()

    def test_no_confirmation_clicks_without_a_recognized_popup(self):
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: None), None, None, lambda: {})
        region = (0, 0, 24, 16)
        cfg = dict(buy_click_delay=0, buy_clicks=3, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
        clock = [100.0]
        with patch.object(worker, '_purchase_page_state', return_value='unknown'), \
                patch('main_gui.time.perf_counter', side_effect=lambda: clock[0]), \
                patch('main_gui.precise_sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                patch('main_gui.fast_click') as clicks, \
                patch.object(worker, 'capture', return_value=np.zeros((16, 24, 3), dtype=np.uint8)) as capture:
            result = worker._buy_and_check(cfg, region, region, region, '8422',
                                           base_frame=np.zeros((16, 24, 3), dtype=np.uint8))
        self.assertEqual(clicks.call_count, 3)
        self.assertGreaterEqual(capture.call_count, 3)
        self.assertEqual(result, (False, '8422'))

    def test_single_buy_waits_for_delayed_popup_before_confirmation(self):
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: None), None, None, lambda: {})
        region = (0, 0, 24, 16)
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=1, verify_interval=0)
        clock = [100.0]
        clicks_at = []

        def clicked(*args, **kwargs):
            clicks_at.append(clock[0])
            if len(clicks_at) == 2:
                worker.stop()

        def wait(seconds):
            clock[0] += seconds

        with patch('main_gui.time.perf_counter', side_effect=lambda: clock[0]), \
                patch('main_gui.precise_sleep', side_effect=wait), \
                patch('main_gui.fast_click', side_effect=clicked), \
                patch.object(worker, '_purchase_page_state',
                             side_effect=lambda *args: 'open' if clock[0] >= 100.137 else 'unknown'), \
                patch.object(worker, 'capture', return_value=np.zeros((16, 24, 3), dtype=np.uint8)) as capture:
            worker._buy_and_check(cfg, region, region, region, '8422',
                                   base_frame=np.zeros((16, 24, 3), dtype=np.uint8))
        self.assertEqual(len(clicks_at), 2)
        self.assertGreaterEqual(clicks_at[1] - clicks_at[0], 0.137)
        self.assertGreaterEqual(capture.call_count, 2)

    def check_settlement(self, after_esc_missed, settlement_missed, final_balance):
        regions = {'skip': (0, 0, 8, 8), 'follow_count': (8, 0, 16, 8),
                   'money': (16, 0, 24, 8)}
        shape = (16, 24, 3)
        before, after_burst, after_esc, initial_money, settlement = [
            np.full(shape, value, dtype=np.uint8) for value in range(5)]
        capture_results = [before, before, after_burst]
        capture_calls = [call(), call(), call(max_cache_age=0.02), call(max_cache_age=0.05)]
        if after_esc_missed:
            capture_results.append(None)
            capture_calls.append(call())
        capture_results.extend([after_esc, initial_money])
        capture_calls.extend([call(), call(max_cache_age=0.02)])
        if settlement_missed:
            capture_results.append(None)
            capture_calls.append(call())
        capture_results.append(settlement)

        # 弹窗仍开着，ESC 后出现结果页。第一次读余额未扣款，随后再复核。
        win_cap = Mock()
        ocr = Mock()
        ocr.predict.side_effect = [
            [{'rec_texts': [], 'rec_polys': []}],
            [{'rec_texts': ['跳过'], 'rec_polys': [[(10, 10), (16, 10), (16, 16), (10, 16)]]}],
            [{'rec_texts': ['8422']}], [{'rec_texts': [final_balance]}],
        ]
        worker = ScriptThread(SimpleNamespace(get_region=regions.get), win_cap, ocr, lambda: {})
        cfg = dict(buy_click_delay=0, buy_clicks=1, buy_interval=0,
                   buy_to_verify_delay=0, verify_clicks=1, verify_interval=0)

        with patch.object(worker, 'capture', side_effect=capture_results) as capture, \
                patch.object(worker, 'capture_fresh', return_value=(before, True)), \
                patch.object(worker, '_purchase_page_state', return_value='open'), \
                patch('main_gui.fast_click') as click, patch('main_gui.press_esc') as esc, \
                patch('main_gui.click_point') as skip, patch('main_gui.precise_sleep'), \
                patch('main_gui.time.sleep'), patch('main_gui.logger'):
            result = worker._buy_and_check(cfg, (0, 8, 8, 16), (8, 8, 16, 16),
                                           regions['money'], '8422', base_frame=before)

        self.assertEqual(result, (int(final_balance) < 8422, final_balance))
        self.assertEqual(capture.call_args_list, capture_calls)
        self.assertEqual(click.call_count, 2)
        esc.assert_called_once_with(wait=0.30)
        skip.assert_called_once_with((3, 3))
        self.assertEqual([int(args.args[0][0, 0, 0]) for args in ocr.predict.call_args_list],
                         [1, 2, 3, 4])

    def test_after_esc_and_settlement_use_first_valid_frames(self):
        self.check_settlement(False, False, '8000')

    def test_after_esc_falls_back_then_settlement_accepts_first_frame(self):
        self.check_settlement(True, False, '8000')

    def test_missing_frames_fall_back_without_reporting_an_unpaid_purchase(self):
        self.check_settlement(True, True, '8422')

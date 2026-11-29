import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import cv2
import paddleocr

with patch('logging.FileHandler', return_value=logging.NullHandler()):
    from main_gui import (CountdownWatcher, ScriptThread, PAGE_FOLLOW, PHASE_SNIPE,
                          FOLLOW_SORT_TRY_LIMIT)


class CountdownTests(unittest.TestCase):
    @staticmethod
    def sample(watcher, stamp, frame, read):
        with patch('main_gui.time.time', return_value=stamp), \
                patch('main_gui.time.perf_counter', return_value=stamp):
            return watcher.update(frame, (0, 0, 128, 48), read)

    @staticmethod
    def changed_frame(number):
        frame = np.zeros((48, 128, 3), dtype=np.uint8)
        frame[:, number % 40:number % 40 + 4] = 255
        return frame

    def test_two_second_samples_do_not_accumulate_37_seconds_of_drift(self):
        watcher = CountdownWatcher()
        read = Mock()
        for elapsed in range(0, 75, 2):
            remaining = 485 - elapsed
            read.return_value = f'{remaining // 60}分{remaining % 60}秒后解锁购买'
            result = self.sample(watcher, 100 + elapsed,
                                 self.changed_frame(elapsed), read)
            self.assertEqual(result, ('value', remaining))
        self.assertEqual(result, ('value', 411))

    def test_ocr_deadline_applies_to_continuously_changing_frames(self):
        watcher = CountdownWatcher()
        read = Mock(return_value='8分5秒')
        self.sample(watcher, 100, self.changed_frame(0), read)
        for elapsed in range(1, 5):
            read.return_value = f'8分{5-elapsed}秒'
            self.sample(watcher, 100 + elapsed, self.changed_frame(elapsed), read)
        self.assertGreater(read.call_count, 1)

    def test_final_seconds_follow_fresh_samples(self):
        watcher = CountdownWatcher()
        read = Mock()
        for elapsed in range(7):
            read.return_value = f'0分{7-elapsed}秒'
            self.assertEqual(self.sample(watcher, 100 + elapsed,
                                        self.changed_frame(elapsed), read),
                             ('value', 7-elapsed))
        self.assertIsNotNone(watcher.tick_age())

    def test_ocr_text_missing_minutes_cannot_trigger_a_purchase(self):
        watcher = CountdownWatcher()
        self.sample(watcher, 100, self.changed_frame(0), lambda: '13分19秒后解锁购买')
        self.assertEqual(self.sample(watcher, 104, self.changed_frame(1),
                                     lambda: '1秒后解锁购买'), ('unknown', None))

    def test_countdown_ocr_does_not_join_lock_icon_to_minutes(self):
        region = (0, 0, 128, 48)
        selector = SimpleNamespace(get_region=lambda name: region if name == 'time' else None)
        ocr = Mock()
        worker = ScriptThread(selector, None, ocr, lambda: {})
        for texts, expected in [(['1', '6分22秒后解锁购买'], '6分22秒后解锁购买'),
                                (['0', '16分22秒后解锁购买'], '16分22秒后解锁购买'),
                                (['1', '秒后解锁购买'], ''),
                                (['0分1秒后解锁购买', '1小时'], '1小时'),
                                (['1小时', '0分1秒后解锁购买'], '1小时'),
                                (['1天2小时后解锁购买'], '1天2小时后解锁购买')]:
            with self.subTest(texts=texts):
                ocr.predict.return_value = [{'rec_texts': texts}]
                self.assertEqual(worker.ocr_region(region, self.changed_frame(0)), expected)

    def test_calibrated_lock_crop_preserves_one_and_two_digit_minutes(self):
        fixtures = Path(__file__).parent / 'fixtures'
        for sample in ('13m13s', '3m35s'):
            with self.subTest(sample=sample):
                source = cv2.imread(str(fixtures / f'countdown_{sample}.png'))
                expected = cv2.imread(str(fixtures / f'countdown_{sample}_text.png'))
                padded = cv2.copyMakeBorder(source, 10, 10, 10, 10, cv2.BORDER_REPLICATE)
                np.testing.assert_array_equal(ScriptThread._countdown_text_roi(padded), expected)
                np.testing.assert_array_equal(ScriptThread._countdown_text_roi(expected), expected)

    def test_refresh_does_not_reuse_old_one_second_countdown(self):
        watcher = CountdownWatcher()
        read = Mock(return_value='0分1秒')
        self.sample(watcher, 100, self.changed_frame(0), read)
        with patch('main_gui.time.perf_counter', return_value=100):
            watcher.mark_refreshed(0.22)
        self.assertEqual(self.sample(watcher, 100.1, self.changed_frame(0), read),
                         ('waiting', None))
        read.assert_called_once()
        read.return_value = '6分51秒'
        self.assertEqual(self.sample(watcher, 100.3, self.changed_frame(2), read),
                         ('value', 411))
        self.assertIsNone(watcher.tick_age())

    def test_missing_text_after_sampling_gap_is_not_zero(self):
        watcher = CountdownWatcher()
        read = Mock(return_value='0分1秒')
        self.sample(watcher, 100, self.changed_frame(0), read)
        read.return_value = ''
        self.assertEqual(self.sample(watcher, 104, np.full((48, 128, 3), 255,
                                                        dtype=np.uint8), read),
                         ('unknown', None))

    def test_recovery_invalidates_time_and_price_but_preserves_purchase_guard(self):
        selector = SimpleNamespace(get_region=lambda name: (0, 0, 128, 48))
        worker = ScriptThread(selector, None, None, lambda: {})
        self.sample(worker.countdown, 100, self.changed_frame(0), lambda: '7分28秒')
        worker.buy_done = True
        worker.last_total = 448
        worker.prechecked_price = (True, 3500)
        worker.buy_hovered = True
        updates = []
        worker.timer_updated.connect(lambda m, s: updates.append((m, s)))
        with patch('main_gui.click_region_center') as click, \
                patch('main_gui.time.sleep'), \
                patch.object(worker, '_try_skip_result_page', return_value=False):
            worker._recover_ui(PAGE_FOLLOW, self.changed_frame(0))
        click.assert_called_once()
        self.assertIsNone(worker.countdown.value())
        self.assertIsNone(worker.prechecked_price)
        self.assertFalse(worker.buy_hovered)
        self.assertTrue(worker.buy_done)
        self.assertEqual(worker.last_total, 448)
        self.assertEqual(updates, [('--', '--')])

    def test_refresh_wait_does_not_enter_purchase_or_unknown_page_actions(self):
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 128, 48)),
                              None, None, lambda: {})
        worker.countdown = SimpleNamespace(update=lambda *args: ('waiting', None))
        with patch.object(worker, '_buy_and_check') as buy, \
                patch.object(worker, '_try_skip_result_page') as skip, \
                patch('main_gui.read_follow_count') as follow, \
                patch('main_gui.click_region_center') as click, \
                patch('main_gui.precise_sleep'):
            self.assertEqual(worker._snipe_step(None, {'follow_only': True}), 'continue')
        for action in (buy, skip, follow, click):
            action.assert_not_called()

    def test_buy_button_requires_action_label_or_positive_price(self):
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: None), None, None, lambda: {})
        for label in ('购买', '立即购买', '3,390', '8，422', '3 390', '3.390', '7'):
            with self.subTest(label=label), patch.object(worker, 'ocr_region', return_value=label):
                self.assertTrue(worker._buy_button_ready(None, None, 1))
        for label in ('', '已售出', '剩余1秒', '1秒后解锁购买', '余额不足',
                      '不可购买', '已购买', '0', '0.00', '价格未知', '1/150'):
            with self.subTest(label=label), patch.object(worker, 'ocr_region', return_value=label):
                self.assertFalse(worker._buy_button_ready(None, None, 1))

    def test_publicity_button_only_enters_with_known_final_five_seconds(self):
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: None), None, None, lambda: {})
        with patch.object(worker, 'ocr_region', return_value='公示中'):
            for seconds in (0, 1, 4, 5):
                self.assertTrue(worker._buy_button_ready(None, None, seconds))
            for seconds in (None, -1, 6, 65):
                self.assertFalse(worker._buy_button_ready(None, None, seconds))

    def test_one_second_waits_for_button_and_buys_once_even_if_timer_disappears(self):
        cfg = dict(follow_only=True, click_refresh_enabled=False, ocr_interval=0.5)
        for next_timer in [('value', 1), ('unknown', None)]:
            with self.subTest(next_timer=next_timer):
                worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 16, 12)),
                                      None, None, lambda: cfg)
                reads = [('value', 1), next_timer, ('value', 1)]
                with patch.object(worker.countdown, 'update', side_effect=reads), \
                        patch.object(worker, 'ocr_region', side_effect=['', '3,390', '8,422']) as read, \
                        patch.object(worker, '_buy_and_check', return_value=(True, '5032')) as buy, \
                        patch('main_gui.click_region_center') as click, patch('main_gui.precise_sleep'):
                    worker._snipe_step(self.changed_frame(0), cfg)
                    buy.assert_not_called()
                    self.assertFalse(worker.buy_done)
                    worker._snipe_step(self.changed_frame(1), cfg)
                    worker._snipe_step(self.changed_frame(2), cfg)
                self.assertEqual(read.call_count, 3)
                buy.assert_called_once()
                self.assertEqual(buy.call_args.args[4], '8422')
                click.assert_not_called()
                self.assertTrue(worker.buy_done)

    def test_missing_timer_requires_recent_final_seconds_and_ready_button(self):
        cfg = dict(follow_only=True, click_refresh_enabled=True, ocr_interval=0.5)
        for previous, label in [(1, ''), (5, '已售出'), (5, '公示中'), (0, '解锁购买'), (6, '3,390'), (None, '购买')]:
            with self.subTest(previous=previous, label=label):
                worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 16, 12)),
                                      None, None, lambda: cfg)
                worker.last_total = previous
                with patch.object(worker.countdown, 'update', return_value=('unknown', None)), \
                        patch.object(worker, 'ocr_region', return_value=label), \
                        patch('main_gui.read_follow_count', return_value=(1, 150)), \
                        patch.object(worker, '_try_skip_result_page', return_value=False), \
                        patch.object(worker, '_buy_and_check') as buy, \
                        patch('main_gui.click_region_center') as click, patch('main_gui.precise_sleep'):
                    worker._snipe_step(self.changed_frame(0), cfg)
                buy.assert_not_called()
                click.assert_not_called()
                self.assertFalse(worker.buy_done)

    def test_stop_or_pause_in_button_ocr_prevents_purchase(self):
        cfg = dict(follow_only=True, click_refresh_enabled=False)
        for action in ('stop', 'pause'):
            with self.subTest(action=action):
                worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 16, 12)),
                                      None, None, lambda: cfg)

                def read(*args):
                    getattr(worker, action)()
                    return '购买'

                with patch.object(worker.countdown, 'update', return_value=('value', 1)), \
                        patch.object(worker, 'ocr_region', side_effect=read), \
                        patch.object(worker, '_price_within_limit') as price, \
                        patch.object(worker, '_buy_and_check') as buy:
                    worker._snipe_step(self.changed_frame(0), cfg)
                price.assert_not_called()
                buy.assert_not_called()
                self.assertFalse(worker.buy_done)

    def test_unreadable_balance_does_not_count_as_a_failed_purchase(self):
        cfg = dict(follow_only=True, click_refresh_enabled=False)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 16, 12)),
                              None, None, lambda: cfg)
        worker.last_money_check = '8422'
        worker.consecutive_fail_count = 2
        messages = []
        worker.status_updated.connect(messages.append)
        with patch.object(worker.countdown, 'update', return_value=('value', 1)), \
                patch.object(worker, '_buy_button_ready', return_value=True), \
                patch.object(worker, 'ocr_region', return_value='8,422'), \
                patch.object(worker, '_buy_and_check', return_value=(None, '')):
            worker._snipe_step(self.changed_frame(0), cfg)
        self.assertEqual(worker.consecutive_fail_count, 2)
        self.assertEqual(worker.last_money_check, '8422')
        self.assertEqual(worker.bought_count, 0)
        self.assertTrue(any('结果未确认' in text for text in messages))
        self.assertFalse(any('未中签' in text for text in messages))

    def test_old_capture_is_not_reused_for_ocr_resync(self):
        capture = Mock()
        capture.capture_fresh.return_value = (self.changed_frame(0), False)
        capture.last_frame_age.return_value = 2.0
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: None),
                              capture, None, lambda: {})
        self.sample(worker.countdown, 100, self.changed_frame(0), lambda: '7分28秒')
        self.assertEqual(worker.capture_fresh(), (None, False))
        self.assertIsNone(worker.countdown.value())

    def test_main_loop_reaches_trigger_once_using_mocked_purchase(self):
        cfg = dict(follow_only=True, click_refresh_enabled=False, ocr_interval=0.5,
                   market_close_time='05:00', market_open_time='08:00', stop_after_count=1)
        selector = SimpleNamespace(get_region=lambda name: (0, 0, 128, 48))
        worker = ScriptThread(selector, None, None, lambda: cfg)
        worker.phase = PHASE_SNIPE
        worker.last_page = PAGE_FOLLOW
        worker.snipe_live = True
        worker.follow_sort_tries = FOLLOW_SORT_TRY_LIMIT
        worker.last_progress_time = 100
        updates = []
        worker.timer_updated.connect(lambda m, s: updates.append((m, s)))
        step = -1

        def fresh():
            nonlocal step
            step += 1
            self.assertLess(step, 3, 'main loop did not enter at the five-second trigger')
            wall.return_value = perf.return_value = 100 + step
            return self.changed_frame(step), True

        with patch('main_gui.time.time', return_value=100) as wall, \
                patch('main_gui.time.perf_counter', return_value=100) as perf, \
                patch('main_gui.precise_sleep'), \
                patch('main_gui._market_closed', return_value=False), \
                patch('main_gui.click_region_center', side_effect=AssertionError('unexpected click')), \
                patch.object(worker, 'capture_fresh', side_effect=fresh), \
                patch.object(worker, 'ocr_region', side_effect=lambda *args: f'0分{7-step}秒后解锁购买'), \
                patch.object(worker, '_buy_button_ready', return_value=True), \
                patch.object(worker, '_prehover_buy_button'), \
                patch.object(worker, '_price_within_limit', return_value=True), \
                patch.object(worker, '_buy_and_check', return_value=(True, '8000')) as buy:
            worker._run_loop()
        self.assertEqual(updates, [('0', str(value)) for value in range(7, 4, -1)])
        buy.assert_called_once()
        self.assertFalse(worker.is_running)
        self.assertEqual(worker.bought_count, 1)

    def test_main_loop_ignores_cached_one_second_frame_after_refresh(self):
        cfg = dict(follow_only=True, click_refresh_enabled=True, ocr_interval=0.5,
                   market_close_time='05:00', market_open_time='08:00', stop_after_count=1)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 128, 48)),
                              None, None, lambda: cfg)
        worker.phase = PHASE_SNIPE
        worker.last_page = PAGE_FOLLOW
        worker.snipe_live = True
        worker.follow_sort_tries = FOLLOW_SORT_TRY_LIMIT
        worker.last_progress_time = 100
        updates = []

        def on_timer(minutes, seconds):
            updates.append((minutes, seconds))
            if (minutes, seconds) == ('0', '30'):
                worker.stop()

        worker.timer_updated.connect(on_timer)
        frames = iter([(100, 1, True), (100.23, 1, False), (100.35, 30, True)])
        remaining = 1

        def fresh():
            nonlocal remaining
            stamp, remaining, is_new = next(frames)
            wall.return_value = perf.return_value = stamp
            return self.changed_frame(remaining), is_new

        with patch('main_gui.time.time', return_value=100) as wall, \
                patch('main_gui.time.perf_counter', return_value=100) as perf, \
                patch('main_gui.precise_sleep'), \
                patch('main_gui._market_closed', return_value=False), \
                patch('main_gui.click_region_center') as click, \
                patch.object(worker, 'capture_fresh', side_effect=fresh), \
                patch.object(worker, 'ocr_region', side_effect=lambda *args: f'0分{remaining}秒'), \
                patch.object(worker, '_prehover_buy_button'), \
                patch.object(worker, '_price_within_limit', return_value=True), \
                patch.object(worker, '_buy_and_check', return_value=(True, '8000')) as buy:
            worker._run_loop()
        buy.assert_not_called()
        click.assert_called_once()
        self.assertEqual(updates[-1], ('0', '30'))

    def test_stop_or_pause_during_ocr_prevents_purchase(self):
        for action in ('stop', 'pause'):
            with self.subTest(action=action):
                worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 128, 48)),
                                      None, None, lambda: {})

                def read(*args):
                    getattr(worker, action)()
                    return ('value', 1)

                worker.countdown = SimpleNamespace(update=read, reset=lambda: None)
                with patch.object(worker, '_price_within_limit', return_value=True), \
                        patch.object(worker, '_buy_and_check', return_value=(False, '')) as buy, \
                        patch('main_gui.precise_sleep'):
                    worker._snipe_step(None, {'follow_only': True, 'click_refresh_enabled': False})
                buy.assert_not_called()

    def test_stop_during_price_check_prevents_purchase(self):
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 128, 48)),
                              None, None, lambda: {})
        worker.countdown = SimpleNamespace(update=lambda *args: ('value', 1), reset=lambda: None)

        def check(*args, **kwargs):
            worker.stop()
            return True

        with patch.object(worker, '_buy_button_ready', return_value=True), \
                patch.object(worker, '_price_within_limit', side_effect=check), \
                patch.object(worker, '_buy_and_check', return_value=(False, '')) as buy, \
                patch('main_gui.precise_sleep'):
            worker._snipe_step(None, {'follow_only': True, 'click_refresh_enabled': False})
        buy.assert_not_called()
        self.assertFalse(worker.buy_done)

    def test_stop_or_pause_from_countdown_signal_blocks_refresh_and_hover(self):
        for action in ('stop', 'pause'):
            with self.subTest(action=action):
                worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 128, 48)),
                                      None, None, lambda: {})
                worker.timer_updated.connect(lambda *_: getattr(worker, action)())
                with patch.object(worker.countdown, 'update', return_value=('value', 5)), \
                        patch('main_gui.click_region_center') as click, \
                        patch('main_gui.fast_move') as move, \
                        patch.object(worker, '_buy_and_check') as buy:
                    worker._snipe_step(self.changed_frame(0),
                                       {'follow_only': True, 'click_refresh_enabled': True})
                    worker._prehover_buy_button((0, 0, 128, 48))
                for input_call in (click, move, buy):
                    input_call.assert_not_called()

    def test_cancel_while_reading_empty_follow_list_does_not_request_exit(self):
        for action in ('stop', 'pause'):
            with self.subTest(action=action):
                worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 128, 48)),
                                      None, None, lambda: {})

                def read(*args):
                    getattr(worker, action)()
                    return 0, 150

                with patch.object(worker.countdown, 'update', return_value=('unknown', None)), \
                        patch('main_gui.read_follow_count', side_effect=read), \
                        patch('main_gui.press_esc') as esc:
                    result = worker._snipe_step(self.changed_frame(0), {'follow_only': False})
                    worker._leave_follow_page()
                self.assertEqual(result, 'continue')
                esc.assert_not_called()

    def test_cancel_during_follow_exit_wait_prevents_a_second_escape(self):
        for action in ('stop', 'pause'):
            with self.subTest(action=action):
                worker = ScriptThread(SimpleNamespace(get_region=lambda name: None),
                                      None, None, lambda: {})
                with patch('main_gui.press_esc') as esc, \
                        patch('main_gui.time.sleep', side_effect=lambda *_: getattr(worker, action)()), \
                        patch.object(worker, '_still_on_follow_page', return_value=True):
                    worker._leave_follow_page()
                esc.assert_called_once()

    def test_stop_or_pause_during_buy_burst_prevents_confirmation(self):
        for action, stop_after in [('stop', 1), ('pause', 1), ('stop', 2), ('pause', 2)]:
            with self.subTest(action=action, stop_after=stop_after):
                region = (0, 0, 128, 48)
                worker = ScriptThread(SimpleNamespace(get_region=lambda name: region),
                                      None, None, lambda: {})
                cfg = dict(buy_click_delay=0, buy_clicks=24, buy_interval=0,
                           buy_to_verify_delay=0, verify_clicks=20, verify_interval=0)
                clicks = 0

                def clicked(*args, **kwargs):
                    nonlocal clicks
                    clicks += 1
                    if clicks == stop_after:
                        getattr(worker, action)()

                with patch('main_gui.fast_click', side_effect=clicked) as click, \
                        patch.object(worker, 'capture_fresh', return_value=(self.changed_frame(0), True)), \
                        patch.object(worker, '_purchase_page_state', return_value='open'), \
                        patch('main_gui.precise_sleep'), \
                        patch('main_gui.press_esc') as esc, \
                        patch.object(worker, 'capture', return_value=None):
                    result = worker._buy_and_check(cfg, region, region, region, '8422',
                                                   base_frame=self.changed_frame(0))
                self.assertEqual(click.call_count, stop_after)
                esc.assert_not_called()
                self.assertEqual(result, (False, '8422'))

    def test_stopping_while_paused_does_not_start_another_iteration(self):
        config = Mock(return_value={'follow_only': True})
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 128, 48)),
                              None, None, config)
        worker.is_paused = True
        with patch('main_gui.time.sleep', side_effect=lambda *args: worker.stop()), \
                patch.object(worker, 'reset_snipe_context') as reset, \
                patch.object(worker, 'capture') as capture:
            worker._run_loop()
        config.assert_called_once()
        reset.assert_not_called()
        capture.assert_not_called()

    def test_stop_during_sort_ocr_does_not_click_the_menu(self):
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 128, 48)),
                              None, None, lambda: {})

        def read(*args):
            worker.stop()
            return [('默认排序', 10, 10, 90, 30)]

        with patch.object(worker, 'ocr_region_items', side_effect=read), \
                patch.object(worker, 'capture', return_value=None), \
                patch('page_flow.time.sleep'), \
                patch('main_gui.click_point') as click:
            worker.flow.ensure_follow_sort(self.changed_frame(0))
        click.assert_not_called()

    def test_slow_successful_sort_does_not_trigger_stall_recovery(self):
        cfg = dict(follow_only=True, market_close_time='05:00', market_open_time='08:00',
                   ocr_interval=0.5)
        worker = ScriptThread(SimpleNamespace(get_region=lambda name: (0, 0, 128, 48)),
                              None, None, lambda: cfg)
        worker.phase = PHASE_SNIPE
        worker.last_page = PAGE_FOLLOW
        worker.snipe_live = True
        worker.snipe_checked_once = True
        worker.last_progress_time = 100
        self.sample(worker.countdown, 100, self.changed_frame(0), lambda: '23分10秒')
        captures = 0

        def fresh():
            nonlocal captures
            captures += 1
            if captures == 2:
                worker.stop()
                return None, False
            return self.changed_frame(0), True

        def sort(*args):
            wall.return_value = perf.return_value = 110
            return True

        with patch('main_gui.time.time', return_value=100) as wall, \
                patch('main_gui.time.perf_counter', return_value=100) as perf, \
                patch('main_gui._market_closed', return_value=False), \
                patch('main_gui.precise_sleep'), \
                patch.object(worker.flow, 'ensure_follow_sort', side_effect=sort), \
                patch.object(worker, 'capture_fresh', side_effect=fresh), \
                patch.object(worker, 'capture', return_value=self.changed_frame(0)), \
                patch('main_gui.detect_page', return_value=PAGE_FOLLOW), \
                patch.object(worker, '_recover_ui', side_effect=lambda *args: worker.stop()) as recover:
            worker._run_loop()
        recover.assert_not_called()
        self.assertEqual(captures, 2)

    def test_long_countdown_rechecks_small_or_missing_pixel_changes(self):
        watcher = CountdownWatcher()
        frame = np.zeros((48, 128, 3), dtype=np.uint8)
        region = (0, 0, 128, 48)
        read = Mock(side_effect=["3分2秒后解锁购买", "2分58秒后解锁购买"])

        with patch("main_gui.time.time", return_value=100), patch('main_gui.time.perf_counter', return_value=100):
            self.assertEqual(watcher.update(frame, region, read), ("value", 182))
        with patch("main_gui.time.time", return_value=101), patch('main_gui.time.perf_counter', return_value=101):
            self.assertFalse(watcher.resync_due())
            self.assertEqual(watcher.update(frame, region, read), ("value", 182))
        with patch("main_gui.time.time", return_value=104), patch('main_gui.time.perf_counter', return_value=104):
            self.assertTrue(watcher.resync_due())
            self.assertEqual(watcher.update(frame, region, read), ("value", 178))
        self.assertEqual(read.call_count, 2)

    def test_unknown_countdown_clears_previous_display(self):
        selector = SimpleNamespace(get_region=lambda name: (0, 0, 128, 48))
        worker = ScriptThread(selector, None, None, lambda: {})
        worker.countdown = SimpleNamespace(update=lambda *args: ("unknown", None))
        updates = []
        worker.timer_updated.connect(lambda minutes, seconds: updates.append((minutes, seconds)))

        with patch("main_gui.read_follow_count", return_value=(0, 150)):
            result = worker._snipe_step(None, {"follow_only": True})
        self.assertEqual(result, "empty")
        self.assertEqual(updates, [("--", "--")])


if __name__ == "__main__":
    unittest.main()

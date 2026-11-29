"""Offline purchase flow simulation: every input and camera boundary is replaced."""
import json
import logging
import math
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import paddleocr

with patch('logging.FileHandler', return_value=logging.NullHandler()):
    from main_gui import ScriptThread
from window_capture import WindowCapture


class SimulatedMarket:
    def __init__(self, *, refresh=True, frozen=False, unknown=False,
                 missing_for=0.0, stop_action=None, stop_after=0,
                 unknown_windows=(), purchase_succeeds=True, missing_initial_balance=False,
                 ignore_confirmations=0):
        self.now = 100.0
        self.unlock_at = 105.0
        self.phase = 'list'
        self.item = 1
        self.balance = 18000
        self.entered_at = None
        self.frozen = frozen
        self.unknown = unknown
        self.missing_for = missing_for
        self.unknown_windows = unknown_windows
        self.purchase_succeeds = purchase_succeeds
        self.missing_initial_balance = missing_initial_balance
        self.ignore_confirmations = ignore_confirmations
        self.money_frame_ids = []
        self.buy_frame_ids = []
        self.stop_action = stop_action
        self.cancelled_at = None
        self.events = []
        self.frames = {}
        self.metadata = {}
        self.last_camera_key = None
        self.cached_polls = 0
        self.observed_purchase_seconds = []
        self.messages = []
        self.regions = json.loads((Path(__file__).resolve().parents[1] / 'regions_2k.json')
                                  .read_text(encoding='utf-8-sig'))
        self.cfg = dict(follow_only=True, click_refresh_enabled=refresh, ocr_interval=0.5,
                        buy_click_delay=0, buy_clicks=24, buy_interval=0.05,
                        buy_to_verify_delay=0.1, verify_clicks=20, verify_interval=0.03,
                        stop_after_count=stop_after, price_limit=18000)

    def advance(self, seconds):
        self.now += max(0.0, seconds)
        if self.now > 160:
            raise AssertionError('simulation exceeded its 60-second bound')
        if (self.stop_action and self.entered_at is not None and self.cancelled_at is None
                and self.now >= self.entered_at + 1.0):
            self.cancelled_at = self.now
            getattr(self.worker, self.stop_action)()

    def remaining(self):
        return 5 if self.frozen else max(0, int(math.ceil(self.unlock_at - self.now)))

    def grab(self, region=None):
        self.advance(0.002)
        if (self.phase == 'purchase' and self.entered_at is not None
                and self.entered_at + 1.25 <= self.now < self.entered_at + 1.25 + self.missing_for):
            return None
        elapsed = self.now - self.entered_at if self.entered_at is not None else 0
        unknown = self.unknown or any(start <= elapsed < end for start, end in self.unknown_windows)
        # A frozen countdown can still sit over an animated game background.
        animation = int(self.now * 10) if self.frozen else 0
        key = (self.phase, self.item, self.remaining(), self.balance, unknown, animation)
        if key == self.last_camera_key:
            self.cached_polls += 1
            return None
        self.last_camera_key = key
        if key not in self.frames:
            frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            if self.phase == 'purchase':
                left, top, right, bottom = self.regions['verify']
                frame[top:bottom, left:right] = (30, 180, 40)
            left, top, right, bottom = self.regions['time']
            stripe = left + (self.remaining() % 20) * 5
            frame[top:bottom, stripe:stripe + 4] = 255
            self.frames[key] = frame
            self.metadata[id(frame)] = dict(phase=self.phase, seconds=self.remaining(),
                                            item=self.item, balance=self.balance, unknown=unknown)
        frame = self.frames[key]
        if region is None:
            return frame
        left, top, right, bottom = region
        return frame[top:bottom, left:right]

    def texts(self, frame):
        if frame is None:
            return {}
        data = self.metadata[id(frame)]
        if data['phase'] == 'purchase':
            if data['unknown']:
                return {}
            # Actual observed layout: the monitor can pollute the left title ROI.
            return {'purchase_title': 'Delta Force 自动购买脚本 运行状态',
                    'purchase_remaining': f"0分{data['seconds']}秒后解锁购买",
                    'verify': '公示中' if data['seconds'] else '6,000'}
        if data['phase'] == 'result':
            return {'skip': '跳过'}
        money = ('' if self.missing_initial_balance and not self.actions('confirm')
                 else str(data['balance']))
        return {'follow_count': '我的关注: 2/150', 'money': money,
                'time': f"0分{data['seconds']}秒后解锁购买",
                'buy': '公示中' if data['seconds'] else '6,000'}

    def batch(self, named_regions, frame=None):
        if frame is None:
            frame = self.worker.capture()
        texts = self.texts(frame)
        if frame is not None and self.metadata[id(frame)]['phase'] == 'purchase':
            self.observed_purchase_seconds.append(self.metadata[id(frame)]['seconds'])
        self.advance(0.026)
        result = {}
        for name, region in named_regions:
            text = texts.get(name)
            if text:
                left, top, right, bottom = region
                result[name] = [(text, left, top, right, bottom)]
            else:
                result[name] = []
        return result

    def ocr_region(self, region, frame=None):
        if frame is None:
            frame = self.worker.capture()
        name = next((name for name, rect in self.regions.items()
                     if tuple(rect) == tuple(region)), '')
        if name == 'buy':
            self.buy_frame_ids.append(id(frame))
        elif name == 'money':
            self.money_frame_ids.append(id(frame))
        text = self.texts(frame).get(name, '')
        self.advance(0.026)
        return text

    def ocr_items(self, region, frame=None):
        text = self.ocr_region(region, frame)
        return [(text, *region)] if text else []

    def fast_click(self, x, y, **kwargs):
        buy = self.regions['buy']
        verify = self.regions['verify']
        buy_center = ((buy[0] + buy[2]) // 2, (buy[1] + buy[3]) // 2)
        verify_center = ((verify[0] + verify[2]) // 2, (verify[1] + verify[3]) // 2)
        if (x, y) == buy_center:
            self.events.append(('enter', self.now, self.remaining(), self.item))
            if self.phase == 'list':
                self.phase = 'purchase'
                self.entered_at = self.now
        elif (x, y) == verify_center:
            self.events.append(('confirm', self.now, self.remaining(), self.item))
            if self.phase != 'purchase' or self.remaining() > 0:
                raise AssertionError('confirmation was sent outside an unlocked purchase page')
            if len(self.actions('confirm')) <= self.ignore_confirmations:
                self.advance(kwargs.get('hold', 0))
                return
            if self.purchase_succeeds:
                self.balance -= 6000
                self.phase = 'result'
            else:
                self.phase = 'list'
        else:
            raise AssertionError(f'unexpected input point {(x, y)}')
        self.advance(kwargs.get('hold', 0))

    def point(self, _point):
        if self.phase != 'result':
            raise AssertionError('skip was sent outside the result page')
        self.events.append(('skip', self.now, 0, self.item))
        self.phase = 'list'

    def refresh(self, region):
        if tuple(region) != tuple(self.regions['refresh']):
            raise AssertionError(f'unexpected region click {region}')
        self.events.append(('refresh', self.now, self.remaining(), self.item))

    def __enter__(self):
        self.stack = ExitStack()
        p = self.stack.enter_context
        p(patch('main_gui.time.perf_counter', side_effect=lambda: self.now))
        p(patch('main_gui.time.time', side_effect=lambda: self.now))
        p(patch('main_gui.precise_sleep', side_effect=self.advance))
        p(patch('main_gui.time.sleep', side_effect=self.advance))
        p(patch('main_gui.fast_click', side_effect=self.fast_click))
        p(patch('main_gui.fast_move', side_effect=lambda *args: self.events.append(('hover', self.now, self.remaining(), self.item))))
        p(patch('main_gui.click_region_center', side_effect=self.refresh))
        p(patch('main_gui.click_point', side_effect=self.point))
        p(patch('main_gui.press_esc', side_effect=lambda **kwargs: self.events.append(('esc', self.now, self.remaining(), self.item))))
        p(patch('main_gui._send_mouse_event', side_effect=AssertionError('real input boundary reached')))
        p(patch('window_capture.dxcam.create', return_value=SimpleNamespace(grab=self.grab)))
        p(patch('window_capture.dxcam.device_info', return_value='fake'))
        p(patch('window_capture.dxcam.output_info', return_value='fake'))
        self.capture = WindowCapture()
        self.worker = ScriptThread(SimpleNamespace(get_region=self.regions.get), self.capture, None,
                                   lambda: self.cfg)
        self.worker.last_money_check = str(self.balance)
        self.worker.status_updated.connect(self.messages.append)
        p(patch.object(self.worker, 'ocr_region', side_effect=self.ocr_region))
        p(patch.object(self.worker, 'ocr_regions_batch', side_effect=self.batch))
        p(patch.object(self.worker, 'ocr_region_items', side_effect=self.ocr_items))
        return self

    def __exit__(self, *args):
        return self.stack.__exit__(*args)

    def step(self):
        frame = self.worker.capture()
        if frame is not None:
            self.worker._snipe_step(frame, self.cfg)

    def run_attempt(self):
        for _ in range(30):
            self.step()
            if (self.worker.buy_done or not self.worker.is_running or self.worker.is_paused):
                return
            self.advance(0.05)
        raise AssertionError('did not enter an attempt within the final five seconds')

    def actions(self, name):
        return [event for event in self.events if event[0] == name]


class PurchaseFlowTests(unittest.TestCase):
    def test_final_five_seconds_enter_wait_unlock_pay_and_stop(self):
        with SimulatedMarket(stop_after=1) as game:
            game.run_attempt()
        self.assertEqual(len(game.actions('refresh')), 1)
        self.assertEqual(len(game.actions('enter')), 1)
        self.assertGreater(game.actions('enter')[0][2], 1)
        self.assertEqual(len(game.actions('confirm')), 1)
        self.assertEqual(game.actions('confirm')[0][2], 0)
        self.assertGreaterEqual(game.actions('confirm')[0][1], game.unlock_at)
        self.assertGreater(game.cached_polls, 0)
        self.assertTrue(set(range(6)).issubset(game.observed_purchase_seconds))
        self.assertEqual(game.worker.bought_count, 1)
        self.assertEqual(game.worker.last_money_check, '12000')
        self.assertFalse(game.worker.is_running)
        self.assertFalse(game.actions('esc'))

    def test_refresh_disabled_still_enters_while_locked_and_tolerates_missing_frames(self):
        with SimulatedMarket(refresh=False, missing_for=0.3, stop_after=1) as game:
            game.run_attempt()
        self.assertFalse(game.actions('refresh'))
        self.assertGreater(game.actions('enter')[0][2], 1)
        self.assertEqual(len(game.actions('confirm')), 1)
        self.assertEqual(game.worker.bought_count, 1)
        self.assertFalse(game.actions('esc'))

    def test_same_zero_second_item_is_not_rebought_but_next_four_second_item_is(self):
        with SimulatedMarket(stop_after=2) as game:
            game.run_attempt()
            self.assertEqual(game.worker.bought_count, 1)
            game.step()
            self.assertEqual(len(game.actions('confirm')), 1)
            game.item = 2
            game.unlock_at = game.now + 4
            game.entered_at = None
            game.run_attempt()
        self.assertEqual([event[3] for event in game.actions('confirm')], [1, 2])
        self.assertTrue(all(event[2] == 0 for event in game.actions('confirm')))
        self.assertEqual(game.worker.bought_count, 2)
        self.assertEqual(game.worker.last_money_check, '6000')
        self.assertFalse(game.worker.is_running)
        self.assertFalse(game.actions('esc'))

    def test_stop_or_pause_during_locked_wait_never_confirms(self):
        for action in ('stop', 'pause'):
            with self.subTest(action=action), SimulatedMarket(stop_action=action) as game:
                game.run_attempt()
            self.assertIsNotNone(game.cancelled_at)
            self.assertFalse(game.actions('confirm'))
            self.assertFalse(game.actions('esc'))
            self.assertEqual(game.worker.bought_count, 0)
            self.assertFalse(any(event[0] in ('enter', 'confirm', 'refresh', 'skip', 'esc')
                                 and event[1] > game.cancelled_at for event in game.events))

    def test_frozen_positive_countdown_is_bounded_without_confirmation_or_escape(self):
        with SimulatedMarket(frozen=True) as game:
            game.run_attempt()
        self.assertTrue(game.actions('enter'))
        self.assertFalse(game.actions('confirm'))
        self.assertFalse(game.actions('esc'))
        self.assertGreaterEqual(game.now - game.entered_at, 8)
        self.assertLess(game.now, 115)
        self.assertEqual(game.worker.consecutive_fail_count, 0)
        self.assertTrue(any('未确认' in message for message in game.messages))

    def test_unknown_purchase_page_is_bounded_without_confirmation_or_escape(self):
        with SimulatedMarket(unknown=True) as game:
            game.run_attempt()
        self.assertTrue(game.actions('enter'))
        self.assertFalse(game.actions('confirm'))
        self.assertFalse(game.actions('esc'))
        self.assertLess(game.now, 110)
        self.assertEqual(game.worker.bought_count, 0)

    def test_failed_attempt_uses_current_list_frame_balance_not_old_manual_purchase_balance(self):
        with SimulatedMarket(purchase_succeeds=False, stop_after=1) as game:
            game.balance = 12000  # A manual purchase changed the old 18000 baseline.
            game.run_attempt()
        self.assertEqual(len(game.actions('confirm')), 1)
        self.assertEqual(game.money_frame_ids[0], game.buy_frame_ids[-1])
        self.assertEqual(game.worker.last_money_check, '12000')
        self.assertEqual(game.worker.bought_count, 0)
        self.assertEqual(game.worker.consecutive_fail_count, 1)
        self.assertTrue(game.worker.is_running)
        self.assertFalse(any('抢购成功' in message for message in game.messages))

    def test_unreadable_current_baseline_does_not_fall_back_to_stale_balance(self):
        with SimulatedMarket(purchase_succeeds=False, missing_initial_balance=True) as game:
            game.balance = 12000
            game.run_attempt()
        self.assertEqual(len(game.actions('confirm')), 1)
        self.assertEqual(game.worker.bought_count, 0)
        self.assertEqual(game.worker.consecutive_fail_count, 0)
        self.assertEqual(game.worker.last_money_check, '')
        self.assertTrue(any('未确认' in message for message in game.messages))

    def test_short_unknown_gaps_do_not_spend_the_whole_locked_countdown_budget(self):
        windows = ((0.6, 0.8), (1.8, 2.0), (3.0, 3.2))
        with SimulatedMarket(unknown_windows=windows, stop_after=1) as game:
            game.run_attempt()
        self.assertEqual(len(game.actions('confirm')), 1)
        self.assertEqual(game.actions('confirm')[0][2], 0)
        self.assertEqual(game.worker.bought_count, 1)
        self.assertFalse(game.actions('esc'))

    def test_multiple_unknown_gaps_over_one_second_still_recover_before_unlock_deadline(self):
        windows = ((0.5, 1.1), (2.0, 2.6), (3.3, 3.5))
        with SimulatedMarket(unknown_windows=windows) as game:
            game.run_attempt()
        self.assertEqual(len(game.actions('confirm')), 1)
        self.assertEqual(game.actions('confirm')[0][2], 0)
        self.assertEqual(game.worker.bought_count, 1)
        self.assertFalse(game.actions('esc'))

    def test_continuous_unknown_after_locked_entry_respects_absolute_unlock_deadline(self):
        with SimulatedMarket(unknown_windows=((0.5, 20.0),)) as game:
            game.run_attempt()
        self.assertFalse(game.actions('confirm'))
        self.assertFalse(game.actions('esc'))
        self.assertEqual(game.worker.consecutive_fail_count, 0)
        self.assertGreaterEqual(game.now - game.entered_at, 8)
        self.assertLess(game.now - game.entered_at, 10)
        self.assertTrue(any('保留画面' in message for message in game.messages))

    def test_first_confirmation_can_be_missed_then_static_page_retry_succeeds(self):
        with SimulatedMarket(ignore_confirmations=1, stop_after=1) as game:
            game.run_attempt()
        confirmations = game.actions('confirm')
        self.assertEqual(len(confirmations), 2)
        self.assertTrue(all(event[2] == 0 for event in confirmations))
        self.assertLessEqual(confirmations[-1][1] - confirmations[0][1], 0.15)
        self.assertEqual(game.worker.bought_count, 1)
        self.assertEqual(game.worker.last_money_check, '12000')
        self.assertFalse(game.worker.is_running)
        self.assertFalse(game.actions('esc'))

    def test_ignored_confirmations_on_static_page_stop_after_short_cache_window(self):
        with SimulatedMarket(ignore_confirmations=999) as game:
            game.run_attempt()
        confirmations = game.actions('confirm')
        self.assertGreaterEqual(len(confirmations), 2)
        self.assertLess(len(confirmations), game.cfg['verify_clicks'])
        self.assertLessEqual(confirmations[-1][1] - confirmations[0][1], 0.15)
        self.assertTrue(all(event[2] == 0 for event in confirmations))
        self.assertEqual(game.worker.bought_count, 0)
        self.assertEqual(game.worker.consecutive_fail_count, 0)
        self.assertEqual(game.balance, 18000)
        self.assertLess(game.now, game.unlock_at + 2)
        self.assertFalse(game.actions('esc'))
        self.assertTrue(any('未确认' in message for message in game.messages))


if __name__ == '__main__':
    unittest.main()

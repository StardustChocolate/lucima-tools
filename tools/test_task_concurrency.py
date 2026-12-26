"""Offline interleaving tests for the same account. No game requests."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from backend import appcore, config, equipment_sale
from backend.task_state import TaskState, account_task, task_step
from tools.test_activity_progress import client_fixture


class StageLockTests(unittest.TestCase):
    def setUp(self):
        self.client = client_fixture()
        self.email = 'interleave@example.invalid'
        self.acc = SimpleNamespace(email=self.email, client=self.client, lock=threading.Lock(),
                                   task_state=TaskState(), push_log=Mock(), state_revision=1,
                                   state_synced_at=0, state_sync_error=None, toggles={}, params={},
                                   logs_since=lambda _: [], guild_snapshot=lambda: {})
        self.enterContext(patch.object(appcore, '_require', return_value=self.acc))
        self.enterContext(patch.object(appcore.accounts, 'get', return_value=self.acc))
        self.enterContext(patch.object(appcore, '_status_snapshot', return_value={}))
        self.enterContext(patch.object(appcore, '_inventory_meta', return_value={}))
        self.delay = self.enterContext(patch.object(config, 'request_delay_seconds', return_value=0))
        self.sent = []
        self.client.call = Mock(side_effect=self.finish)

    def finish(self, route, payload):
        self.assertTrue(self.acc.lock.locked())
        self.assertEqual(route, 'SceneHandler.FinishScene')
        sid = payload['BattleEndData']['StartBattleInfo']['SceneData']['StaticID']
        self.sent.append(sid)
        return {'SceneData': {'StaticID': sid, 'Stars': [1, 0, 0], 'PassCount': 1}}

    def test_interleaved_stories_keep_separate_sessions_and_drop_batches(self):
        main_in_gap = threading.Event()
        activity_in_gap = threading.Event()
        unpause = threading.Event()
        drops = {}

        def new_batch(rule):
            key = rule['tag']
            batch = SimpleNamespace(ids=set())
            def done(acc):
                self.assertTrue(acc.lock.locked())
                drops[key] = batch.ids.copy()
            batch.finish = done
            return batch

        def record(entry, prefix):
            equipment_sale.record_drops([{'Equipment': {'_id': self.sent[-1]}}])
            self.assertIn(self.acc.task_state.snapshot()['name'], ('主线自动推关', '活动自动推关'))
            if self.sent[-1] == '1_1_2':
                appcore.main_story_cancel(self.email)

        def between():
            if threading.current_thread().name.startswith('story-main'):
                main_in_gap.set()
                if not activity_in_gap.wait(4):
                    raise AssertionError('activity did not get a turn')
            else:
                activity_in_gap.set()
                if not unpause.wait(4):
                    raise AssertionError('activity did not resume')
            return 0

        self.delay.side_effect = between
        self.acc.push_log.side_effect = record
        with patch.object(equipment_sale, 'DropBatch', side_effect=new_batch), \
             ThreadPoolExecutor(1, thread_name_prefix='story-main') as main, \
             ThreadPoolExecutor(1, thread_name_prefix='story-activity') as activity:
            m = main.submit(appcore.main_story_run, self.email, 'T', sale_rule={'tag': 'main'})
            try:
                self.assertTrue(main_in_gap.wait(3))
                self.assertFalse(self.acc.lock.locked())
                with self.assertRaises(appcore.ApiError):
                    appcore.main_story_run(self.email, 'T')
                a = activity.submit(appcore.activity_progress_run, self.email, 'BH610', 'T', sale_rule={'tag': 'activity'})
                self.assertTrue(activity_in_gap.wait(3))
                result = m.result(3)
                self.assertFalse(self.acc.lock.locked())
                self.assertTrue(appcore.activity_progress_snapshot(self.email)['running'])
                with self.assertRaises(appcore.ApiError):
                    appcore.activity_progress_run(self.email, 'BH610', 'T')
                appcore.activity_progress_cancel(self.email)
            finally:
                unpause.set()
            self.assertEqual(a.result(3)['completedScenes'], ['BH610_1_1'])
        self.assertEqual(result['completedScenes'], ['1_1_1', '1_1_2'])
        self.assertEqual(self.sent, ['1_1_1', 'BH610_1_1', '1_1_2'])
        self.assertEqual(drops, {'main': {'1_1_1','1_1_2'}, 'activity': {'BH610_1_1'}})
        self.assertIsNone(self.acc.task_state.snapshot())

    def test_activity_in_progress_is_not_misreported_as_a_failed_settlement(self):
        def in_progress(route, payload):
            self.assertTrue(self.acc.lock.locked())
            self.assertIsNotNone(self.client._activity_pending)
            options = appcore.main_story_options(self.email)
            self.assertFalse(options["pending"])
            self.assertIsNotNone(options["stage"])
            return {}  # No settlement. After the activity exits we must block the next attempt.

        self.client.call.side_effect = in_progress
        with patch.object(appcore, "_saved_support_favorites", return_value=[]):
            result = appcore.activity_progress_run(self.email, 'BH610', 'T')
            self.assertFalse(result["ok"])
            self.assertIn("未确认", result["detail"])
            self.assertTrue(appcore.main_story_options(self.email)["pending"])
            self.assertFalse(appcore.main_story_run(self.email, 'T')["ok"])
            self.client.call.assert_called_once()

    def test_activity_will_not_overwrite_an_unconfirmed_main_story_result(self):
        def gap():
            self.assertFalse(self.acc.lock.locked())
            self.client._activity_pending = (self.client.account_state, '1_1_1')
            return 0
        self.delay.side_effect = gap
        result = appcore.activity_progress_run(self.email, 'BH610', 'T')
        self.assertFalse(result['ok'])
        self.assertIn('未确认', result['detail'])
        self.assertEqual(result['completedScenes'], ['BH610_1_1'])
        self.assertEqual(self.client._activity_pending[1], '1_1_1')
        self.client.call.assert_called_once()

    def test_new_login_between_stages_stops_old_run_and_keeps_its_count(self):
        def gap():
            self.assertFalse(self.acc.lock.locked())
            self.acc.state_revision += 1
            return 0
        self.delay.side_effect = gap
        result = appcore.main_story_run(self.email, 'T')
        self.assertEqual(result['completedScenes'], ['1_1_1'])
        self.assertIn('重新登录', result['detail'])
        self.client.call.assert_called_once()

    def test_relogin_and_logout_wake_long_between_stage_delays(self):
        ready = threading.Event()
        self.delay.side_effect = lambda: ready.set() or 60
        with patch.object(config, "load_accounts", return_value={}), ThreadPoolExecutor(1) as pool:
            for action in ("note_state_refreshed", "stop_scheduler"):
                with self.subTest(action=action):
                    self.client = client_fixture()
                    self.client.call = Mock(side_effect=self.finish)
                    self.acc = appcore.accounts.Account(self.email, self.client, None)
                    ready.clear()
                    with patch.object(appcore, "_require", return_value=self.acc):
                        job = pool.submit(appcore.main_story_run, self.email, "T")
                        try:
                            self.assertTrue(ready.wait(3))
                            self.assertFalse(self.acc.lock.locked())
                            getattr(self.acc, action)()
                            result = job.result(2)
                            self.assertEqual(result["completedScenes"], ["1_1_1"])
                            self.assertFalse(appcore._main_story_snapshot(self.email)["running"])
                            self.assertIsNone(self.acc.task_state.snapshot())
                        finally:
                            appcore.main_story_cancel(self.email)
                            self.acc.stop_scheduler()

    def test_task_status_does_not_wait_on_account_or_enter_log_history(self):
        with patch.object(appcore, '_resource_gauges', return_value={}), \
             patch.object(appcore.gacha_jobs, 'status', return_value={}), \
             patch.object(appcore.summon_history.service, 'revision', return_value=0):
            with account_task(self.acc, '深渊重复战斗', '第 3 场'):
                task_step('下半场')
                result = appcore.auto_logs(self.email, 12)
                self.assertEqual((result['logSeq'], result['entries']), (12, []))
                self.assertEqual(result['taskStatus']['name'], '深渊重复战斗')
                self.assertEqual(result['taskStatus']['step'], '下半场')
                self.assertEqual(result['taskStatus']['stage'], '第 3 场')
                self.assertEqual(result['taskStatus']['waiting'], 0)
            self.assertIsNone(appcore.auto_logs(self.email, 12)['taskStatus'])

    def test_waiting_story_can_be_stopped_while_another_task_keeps_running(self):
        waiting = threading.Event()
        lock = threading.Lock()

        class NotifyingLock:
            def acquire(self, **kwargs):
                waiting.set()
                return lock.acquire(**kwargs)
            def release(self):
                lock.release()

        self.acc.lock = NotifyingLock()
        with ThreadPoolExecutor(1) as pool, lock:
            job = pool.submit(appcore.main_story_run, self.email, 'T')
            self.assertTrue(waiting.wait(2))
            appcore.main_story_cancel(self.email)
            self.assertIn('停止', job.result(2)['detail'])
            self.assertTrue(lock.locked())
            self.assertIsNone(self.acc.task_state.snapshot())
            self.client.call.assert_not_called()

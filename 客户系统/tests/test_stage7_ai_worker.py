"""阶段 7 生产调度接线：独立 AI 任务 worker 与定时跟进调度测试（假 Dify，不联网）。"""

import datetime
import os
import secrets
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

from ai_task_worker import (
    _prepare_worker,
    start_worker_schedulers,
    stop_worker_schedulers,
)


class FakeDifyClient:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def run_workflow(self, inputs, user):
        self.calls.append({'inputs': inputs, 'user': user})
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def ok_result(outputs=None):
    outputs = outputs or {'summary': '分析完成'}
    return {
        'workflow_run_id': 'dify-run-stage7-worker',
        'task_id': 'dify-task-stage7-worker',
        'status': 'succeeded',
        'outputs': outputs,
        'error': None,
        'raw': {'data': {'status': 'succeeded', 'outputs': outputs}},
    }


class Stage7AiWorkerTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config

        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-worker-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_RETRY_BACKOFF_SECONDS', 'AI_TASK_MAX_RETRIES',
            'AI_TASK_SCHEDULER_ENABLED', 'FOLLOWUP_SCHEDULER_ENABLED',
            'AI_TASK_POLL_INTERVAL_SECONDS',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        test_db = os.path.join(cls._tempdir.name, 'stage7_worker.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{test_db}'
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'Stage7-' + secrets.token_urlsafe(18)
        Config.AI_TASK_RETRY_BACKOFF_SECONDS = 0
        Config.AI_TASK_MAX_RETRIES = 2
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.FOLLOWUP_SCHEDULER_ENABLED = False
        Config.AI_TASK_POLL_INTERVAL_SECONDS = 0.25

        from web.app import create_app
        from web.extensions import db
        from web.models import Project, User

        cls.app = create_app()
        cls.app.config.update(
            TESTING=True,
            AI_TASK_SCHEDULER_ENABLED=False,
            FOLLOWUP_SCHEDULER_ENABLED=False,
            AI_TASK_POLL_INTERVAL_SECONDS=0.25,
            FOLLOWUP_SCHEDULER_INTERVAL_SECONDS=2.0,
        )
        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            owner = User(username='stage7_worker_owner', role='engineer',
                         last_active_time=now)
            owner.set_password('Stage7-' + secrets.token_urlsafe(18))
            db.session.add(owner)
            db.session.flush()
            project = Project(name='阶段7独立 worker 测试项目', user_id=owner.id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.owner_id = owner.id
            cls.project_id = project.id

    @classmethod
    def tearDownClass(cls):
        from web.config import Config
        from web.extensions import db

        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    def setUp(self):
        from web.ai_models import AiTask, AiTaskFile, AiTaskLog, AiTaskStep, WorkflowRun
        from web.extensions import db
        from web.followup_models import ReportFollowup
        from web.notification_models import Notification

        self.app.config.update(
            AI_TASK_SCHEDULER_ENABLED=False,
            FOLLOWUP_SCHEDULER_ENABLED=False,
            AI_TASK_POLL_INTERVAL_SECONDS=0.25,
            FOLLOWUP_SCHEDULER_INTERVAL_SECONDS=2.0,
        )
        with self.app.app_context():
            for model in (AiTaskLog, WorkflowRun, AiTaskStep, AiTaskFile, AiTask,
                          ReportFollowup, Notification):
                model.query.delete()
            db.session.commit()

    def _create_task(self, task_name):
        from web.services.ai_task_service import create_task

        with self.app.app_context():
            return create_task(
                project_id=self.project_id,
                initiator_user_id=self.owner_id,
                task_type='资料分析',
                task_name=task_name,
                input_payload={'query': 'worker 调度测试'},
            ).id

    def _wait_for_task(self, task_id, timeout=10.0):
        from web.ai_models import AiTask
        from web.extensions import db

        deadline = time.monotonic() + timeout
        status = None
        while time.monotonic() < deadline:
            with self.app.app_context():
                task = db.session.get(AiTask, task_id)
                status = task.status if task is not None else None
            if status in ('已完成', '失败', '已取消'):
                return status
            time.sleep(0.05)
        return status

    def _wait_for_followup(self, followup_id, timeout=10.0):
        from web.extensions import db
        from web.followup_models import ReportFollowup

        deadline = time.monotonic() + timeout
        status = None
        while time.monotonic() < deadline:
            with self.app.app_context():
                followup = db.session.get(ReportFollowup, followup_id)
                status = followup.status if followup is not None else None
            if status in ('已跟进', '已取消'):
                return status
            time.sleep(0.05)
        return status

    def _new_report(self, label):
        from web.services import report_service

        with self.app.app_context():
            report, _ = report_service.create_report(
                self.project_id,
                {'report_name': f'{label}-{uuid.uuid4().hex[:8]}'},
                created_by=self.owner_id,
            )
            return report.id

    # ---------- worker 调度线程 ----------

    def test_worker_scheduler_executes_pending_task_once(self):
        from web.ai_models import AiTask, AiTaskLog, AiTaskStep, WorkflowRun
        from web.extensions import db

        task_id = self._create_task('独立 worker 排队任务')
        fake = FakeDifyClient([ok_result({'summary': 'worker 线程执行完成'})])
        status = None
        with patch('web.services.dify_client.DifyClient.from_config', return_value=fake):
            ai_scheduler, followup_scheduler = start_worker_schedulers(self.app)
            try:
                self.assertTrue(ai_scheduler.is_alive())
                self.assertTrue(followup_scheduler.is_alive())
                self.assertIs(self.app.extensions['ai_task_scheduler'], ai_scheduler)
                self.assertIs(self.app.extensions['followup_scheduler'], followup_scheduler)
                status = self._wait_for_task(task_id)
            finally:
                stop_worker_schedulers((ai_scheduler, followup_scheduler), timeout=5)

        self.assertEqual(status, '已完成')
        self.assertFalse(ai_scheduler.is_alive())
        self.assertFalse(followup_scheduler.is_alive())
        self.assertEqual(len(fake.calls), 1)
        with self.app.app_context():
            task = db.session.get(AiTask, task_id)
            self.assertEqual(task.status, '已完成')
            self.assertIn('worker 线程执行完成', task.result_summary)
            self.assertEqual(WorkflowRun.query.filter_by(task_id=task_id).count(), 1)
            self.assertEqual(
                AiTaskStep.query.filter_by(task_id=task_id).first().status, '已完成'
            )
            events = [
                row.event_type for row in AiTaskLog.query.filter_by(task_id=task_id).all()
            ]
            self.assertIn('started', events)
            self.assertIn('completed', events)
            self.assertNotIn('interrupted_recovered', events)

    def test_worker_scheduler_recovers_interrupted_task_and_reruns(self):
        from web.ai_models import AiTask, AiTaskLog, WorkflowRun
        from web.extensions import db
        from web.services.ai_task_service import claim_next_task

        task_id = self._create_task('独立 worker 中断恢复任务')
        with self.app.app_context():
            claimed = claim_next_task()
            self.assertIsNotNone(claimed)
            self.assertEqual(claimed.id, task_id)
            self.assertEqual(claimed.status, '执行中')

        fake = FakeDifyClient([ok_result({'summary': '恢复后执行完成'})])
        status = None
        with patch('web.services.dify_client.DifyClient.from_config', return_value=fake):
            ai_scheduler, followup_scheduler = start_worker_schedulers(self.app)
            try:
                status = self._wait_for_task(task_id)
            finally:
                stop_worker_schedulers((ai_scheduler, followup_scheduler), timeout=5)

        self.assertEqual(status, '已完成')
        self.assertEqual(len(fake.calls), 1)
        with self.app.app_context():
            task = db.session.get(AiTask, task_id)
            self.assertEqual(task.status, '已完成')
            self.assertEqual(WorkflowRun.query.filter_by(task_id=task_id).count(), 1)
            events = [
                row.event_type for row in AiTaskLog.query.filter_by(task_id=task_id).all()
            ]
            self.assertEqual(events.count('interrupted_recovered'), 1)
            self.assertIn('started', events)
            self.assertIn('completed', events)

    def test_recover_only_resets_running_tasks(self):
        from web.ai_models import AiTask, AiTaskLog, AiTaskStep
        from web.extensions import db
        from web.services.ai_task_service import recover_interrupted_tasks

        running_id = self._create_task('恢复目标：执行中任务')
        other_statuses = ['待执行', '排队中', '等待人工', '已完成', '失败', '已取消']
        other_ids = {
            status: self._create_task(f'不应被恢复：{status}') for status in other_statuses
        }
        now = datetime.datetime.utcnow()
        with self.app.app_context():
            running = db.session.get(AiTask, running_id)
            running.status = '执行中'
            running.started_at = now
            step = AiTaskStep.query.filter_by(task_id=running_id).first()
            step.status = '执行中'
            for status, task_id in other_ids.items():
                task = db.session.get(AiTask, task_id)
                task.status = status
                if status == '排队中':
                    task.next_attempt_at = now + datetime.timedelta(hours=1)
                elif status == '等待人工':
                    task.result_summary = '等待人工确认'
                elif status == '已完成':
                    task.completed_at = now
                    task.result_summary = '已完成的结果'
                elif status == '失败':
                    task.completed_at = now
                    task.error_message = '失败原因保持不变'
                elif status == '已取消':
                    task.completed_at = now
            db.session.commit()
            before = {}
            for task_id in other_ids.values():
                task = db.session.get(AiTask, task_id)
                before[task_id] = (
                    task.status, task.result_summary, task.error_message,
                    task.next_attempt_at, task.completed_at, task.started_at,
                    task.retry_count,
                )

            recovered = recover_interrupted_tasks()
            db.session.expire_all()

            self.assertEqual(recovered, 1)
            running = db.session.get(AiTask, running_id)
            self.assertEqual(running.status, '排队中')
            self.assertIsNotNone(running.next_attempt_at)
            self.assertEqual(
                AiTaskStep.query.filter_by(task_id=running_id).first().status, '排队中'
            )
            running_events = [
                row.event_type for row in AiTaskLog.query.filter_by(task_id=running_id).all()
            ]
            self.assertEqual(running_events.count('interrupted_recovered'), 1)

            for status, task_id in other_ids.items():
                task = db.session.get(AiTask, task_id)
                after = (
                    task.status, task.result_summary, task.error_message,
                    task.next_attempt_at, task.completed_at, task.started_at,
                    task.retry_count,
                )
                self.assertEqual(after, before[task_id],
                                 f'{status} 任务不应被恢复逻辑修改')
                self.assertEqual(task.status, status)
                events = [
                    row.event_type for row in AiTaskLog.query.filter_by(task_id=task_id).all()
                ]
                self.assertNotIn('interrupted_recovered', events)

    # ---------- worker 辅助：双线程启动、清理与配置读取 ----------

    def test_start_worker_schedulers_starts_both_threads_and_stops_cleanly(self):
        from web.services.ai_task_scheduler import AiTaskScheduler
        from web.services.followup_scheduler import FollowupScheduler

        ai_scheduler, followup_scheduler = start_worker_schedulers(self.app)
        try:
            self.assertIsInstance(ai_scheduler, AiTaskScheduler)
            self.assertIsInstance(followup_scheduler, FollowupScheduler)
            self.assertTrue(ai_scheduler.is_alive())
            self.assertTrue(followup_scheduler.is_alive())
            self.assertEqual(ai_scheduler.name, 'ai-task-scheduler')
            self.assertEqual(followup_scheduler.name, 'followup-scheduler')
            # 两个开关均为 False，worker 仍显式启动；interval 取各自配置
            self.assertEqual(ai_scheduler.interval, 0.25)
            self.assertEqual(followup_scheduler.interval, 2.0)
            self.assertIs(self.app.extensions['ai_task_scheduler'], ai_scheduler)
            self.assertIs(self.app.extensions['followup_scheduler'], followup_scheduler)
            again = start_worker_schedulers(self.app)
            self.assertIs(again[0], ai_scheduler)
            self.assertIs(again[1], followup_scheduler)
        finally:
            stop_worker_schedulers((ai_scheduler, followup_scheduler), timeout=5)
        self.assertFalse(ai_scheduler.is_alive())
        self.assertFalse(followup_scheduler.is_alive())

    # ---------- 定时跟进线程与通知链接 ----------

    def test_followup_scheduler_thread_executes_due_once(self):
        from web.extensions import db
        from web.followup_models import ReportFollowup
        from web.notification_models import Notification
        from web.services.followup_service import schedule_followup_for_report

        report_id = self._new_report('worker 到期跟进')
        with self.app.app_context():
            followup, created = schedule_followup_for_report(report_id)
            self.assertTrue(created)
            followup.scheduled_at = datetime.datetime.utcnow() - datetime.timedelta(minutes=1)
            db.session.commit()
            followup_id = followup.id

        ai_scheduler, followup_scheduler = start_worker_schedulers(self.app)
        try:
            status = self._wait_for_followup(followup_id)
        finally:
            stop_worker_schedulers((ai_scheduler, followup_scheduler), timeout=5)

        self.assertEqual(status, '已跟进')
        with self.app.app_context():
            followup = db.session.get(ReportFollowup, followup_id)
            executed_at = followup.executed_at
            self.assertIsNotNone(executed_at)
            self.assertTrue(followup.checks)
            self.assertEqual(ReportFollowup.query.filter_by(report_id=report_id).count(), 1)
            self.assertEqual(
                Notification.query.filter(Notification.title.like('%跟进完成%')).count(), 1
            )
            # 再扫描一次不应重复执行
            self.assertEqual(followup_scheduler.run_pending_followups(), [])
            db.session.expire_all()
            followup = db.session.get(ReportFollowup, followup_id)
            self.assertEqual(followup.executed_at, executed_at)
            self.assertEqual(
                Notification.query.filter(Notification.title.like('%跟进完成%')).count(), 1
            )

    def test_followup_notifications_use_report_workspace_deliverables_link(self):
        from web.extensions import db
        from web.notification_models import Notification
        from web.services.followup_service import (
            execute_followup,
            schedule_followup_for_report,
        )

        report_id = self._new_report('通知链接修复验证')
        expected = '/project/%d/report/%d#deliverables' % (self.project_id, report_id)
        with self.app.app_context():
            followup, created = schedule_followup_for_report(report_id)
            self.assertTrue(created)
            execute_followup(followup.id)
            notifications = Notification.query.filter_by(
                project_id=self.project_id, user_id=self.owner_id
            ).order_by(Notification.id.asc()).all()
            self.assertEqual(len(notifications), 2)
            self.assertIn('已完成', notifications[0].title)
            self.assertIn('跟进完成', notifications[1].title)
            self.assertEqual([n.link_ref for n in notifications], [expected, expected])
            self.assertNotIn('/projects/%d#report' % self.project_id,
                             [n.link_ref for n in notifications])
            self.assertNotIn('/project/detail/', ' '.join(n.link_ref or '' for n in notifications))

    # ---------- 入口顺序 ----------

    def test_prepare_worker_checks_license_then_forces_flag_before_create_app(self):
        events = []
        sentinel = object()
        original = os.environ.get('AI_TASK_SCHEDULER_ENABLED')

        def fake_license_check():
            events.append(('license', os.environ.get('AI_TASK_SCHEDULER_ENABLED')))

        def fake_create_app():
            events.append(('create_app', os.environ.get('AI_TASK_SCHEDULER_ENABLED')))
            return sentinel

        try:
            os.environ['AI_TASK_SCHEDULER_ENABLED'] = '1'
            with patch('license_manager.check_license_or_exit',
                       side_effect=fake_license_check) as license_check, \
                    patch('web.app.create_app', side_effect=fake_create_app):
                result = _prepare_worker()
            self.assertIs(result, sentinel)
            self.assertEqual(events, [('license', '1'), ('create_app', '0')])
            self.assertEqual(os.environ.get('AI_TASK_SCHEDULER_ENABLED'), '0')
            license_check.assert_called_once_with()
        finally:
            if original is None:
                os.environ.pop('AI_TASK_SCHEDULER_ENABLED', None)
            else:
                os.environ['AI_TASK_SCHEDULER_ENABLED'] = original


if __name__ == '__main__':
    unittest.main()

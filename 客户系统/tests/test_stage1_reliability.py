"""阶段 1 收口：服务级鉴权、状态转移矩阵、429/超时重试、幂等、真实调度线程端到端。"""

import datetime
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch

from web.ai_models import AiTask, AiTaskFile, AiTaskLog, AiTaskStep, WorkflowRun
from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import Attachment, Project, User
from web.services.ai_task_scheduler import AiTaskScheduler
from web.services.ai_task_service import (
    cancel_task,
    claim_next_task,
    create_task,
    execute_task,
    process_next_task,
    resume_task,
    retry_task,
)
from web.services.dify_client import DifyClient, DifyError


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
        'workflow_run_id': 'dify-run-rely',
        'task_id': 'dify-task-rely',
        'status': 'succeeded',
        'outputs': outputs,
        'error': None,
        'raw': {'data': {'status': 'succeeded', 'outputs': outputs}},
    }


class Stage1ReliabilityTest(unittest.TestCase):
    TOKEN = 'svc-secret-token-test'
    PASSWORD = 'Stage1Pass123!'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage1-rely-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_RETRY_BACKOFF_SECONDS', 'AI_TASK_MAX_RETRIES',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        test_db = os.path.join(cls._tempdir.name, 'rely.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{test_db}'
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'rely-test-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'rely-sbhv-jfwzv-ywnm'
        Config.AI_TASK_RETRY_BACKOFF_SECONDS = 0
        Config.AI_TASK_MAX_RETRIES = 2
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = cls.TOKEN
        Config.AI_SERVICE_ID = 'test-ai-service'

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            owner = User(username='rely_owner', role='engineer', last_active_time=now)
            owner.set_password(cls.PASSWORD)
            other = User(username='rely_other', role='engineer', last_active_time=now)
            other.set_password(cls.PASSWORD)
            visitor = User(username='rely_visitor', role='visitor', last_active_time=now)
            visitor.set_password(cls.PASSWORD)
            db.session.add_all([owner, other, visitor])
            db.session.flush()
            p1 = Project(name='授权项目一', user_id=owner.id, is_valid=1)
            p2 = Project(name='其他项目二', user_id=owner.id, is_valid=1)
            db.session.add_all([p1, p2])
            db.session.flush()
            visitor.visitor_projects_rel = [p1]
            a1 = Attachment(project_id=p1.id, filename='本项目资料.docx', save_name='a1.docx')
            a2 = Attachment(project_id=p2.id, filename='他项目资料.docx', save_name='a2.docx')
            db.session.add_all([a1, a2])
            db.session.commit()
            cls.owner_id = owner.id
            cls.project_id = p1.id
            cls.other_project_id = p2.id
            cls.attach1_id = a1.id
            cls.attach2_id = a2.id

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    def setUp(self):
        self.client = self.app.test_client()
        with self.app.app_context():
            from web.document_models import ProjectFact

            for model in (AiTaskLog, WorkflowRun, AiTaskStep, AiTaskFile, AiTask, ProjectFact):
                model.query.delete()
            db.session.commit()

    def _create_task(self, **overrides):
        params = {
            'project_id': self.project_id,
            'initiator_user_id': self.owner_id,
            'task_type': '资料分析',
            'task_name': '收口测试任务',
            'input_payload': {'query': '分析'},
        }
        params.update(overrides)
        with self.app.app_context():
            return create_task(**params).id

    def _bearer(self, token):
        return {'Authorization': f'Bearer {token}'}

    # ---------- 服务级鉴权 ----------

    def test_service_context_requires_bearer_and_hides_token(self):
        task_id = self._create_task()
        resp = self.client.get(f'/api/service/tasks/{task_id}/context')
        self.assertEqual(resp.status_code, 403)
        self.assertNotIn(self.TOKEN, resp.get_data(as_text=True))

    def test_service_context_rejects_bad_token(self):
        task_id = self._create_task()
        resp = self.client.get(
            f'/api/service/tasks/{task_id}/context', headers=self._bearer('wrong-token')
        )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(resp.get_json()['success'])

    def test_service_context_denied_when_token_not_configured(self):
        task_id = self._create_task()
        original = self.app.config['AI_SERVICE_TOKEN']
        self.app.config['AI_SERVICE_TOKEN'] = None
        try:
            resp = self.client.get(
                f'/api/service/tasks/{task_id}/context', headers=self._bearer(self.TOKEN)
            )
            self.assertEqual(resp.status_code, 503)
        finally:
            self.app.config['AI_SERVICE_TOKEN'] = original

    def test_service_context_success_returns_authorized_scope(self):
        task_id = self._create_task()
        resp = self.client.get(
            f'/api/service/tasks/{task_id}/context', headers=self._bearer(self.TOKEN)
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body['success'])
        self.assertEqual(body['service_id'], 'test-ai-service')
        data = body['data']
        for field in (
            'task_id', 'project_id', 'initiator_user_id', 'task_type',
            'authorized_scope', 'allowed_actions', 'requires_human_confirmation',
        ):
            self.assertIn(field, data)
        self.assertEqual(data['task_id'], task_id)
        self.assertEqual(data['authorized_scope']['project_ids'], [self.project_id])
        self.assertEqual(data['authorized_scope']['files'], [])

    def test_service_context_filters_cross_project_files(self):
        task_id = self._create_task()
        with self.app.app_context():
            db.session.add_all([
                AiTaskFile(task_id=task_id, file_id=self.attach1_id),
                AiTaskFile(task_id=task_id, file_id=self.attach2_id),
            ])
            db.session.commit()
        resp = self.client.get(
            f'/api/service/tasks/{task_id}/context', headers=self._bearer(self.TOKEN)
        )
        self.assertEqual(resp.status_code, 200)
        files = resp.get_json()['data']['authorized_scope']['files']
        ids = [item['file_id'] for item in files]
        self.assertIn(self.attach1_id, ids)
        self.assertNotIn(self.attach2_id, ids)

    def test_service_context_includes_project_and_facts_confirmed_first(self):
        from web.document_models import ProjectFact

        task_id = self._create_task()
        with self.app.app_context():
            db.session.add_all([
                # 本项目：一条待确认在前，一条已确认在后（返回时应已确认优先）
                ProjectFact(
                    project_id=self.project_id, fact_name='新增床位',
                    fact_value='36', unit='张', source_location='第3段',
                    verification_status='待确认'),
                ProjectFact(
                    project_id=self.project_id, fact_name='总投资',
                    fact_value='3600.83', unit='万元', source_location='表格2第19行',
                    verification_status='已确认'),
                # 其他项目事实：不得出现在本任务上下文
                ProjectFact(
                    project_id=self.other_project_id, fact_name='他项目面积',
                    fact_value='999', unit='㎡', source_location='第1段',
                    verification_status='已确认'),
            ])
            db.session.commit()
        resp = self.client.get(
            f'/api/service/tasks/{task_id}/context', headers=self._bearer(self.TOKEN)
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['project']['project_id'], self.project_id)
        self.assertEqual(data['project']['project_name'], '授权项目一')
        facts = data['project_facts']
        self.assertEqual(len(facts), 2)
        self.assertEqual(facts[0]['fact_name'], '总投资')
        self.assertEqual(facts[0]['verification_status'], '已确认')
        self.assertEqual(facts[0]['source_location'], '表格2第19行')
        self.assertEqual(facts[1]['fact_name'], '新增床位')
        self.assertEqual(facts[1]['verification_status'], '待确认')
        names = {item['fact_name'] for item in facts}
        self.assertNotIn('他项目面积', names)

    def test_service_context_fact_cap(self):
        from web.document_models import ProjectFact

        task_id = self._create_task()
        with self.app.app_context():
            db.session.add_all([
                ProjectFact(
                    project_id=self.project_id, fact_name=f'指标{i:03d}',
                    fact_value=str(i), source_location='第1段',
                    verification_status='待确认')
                for i in range(201)
            ])
            db.session.commit()
        resp = self.client.get(
            f'/api/service/tasks/{task_id}/context', headers=self._bearer(self.TOKEN)
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.get_json()['data']['project_facts']), 200)

    def test_service_context_not_found(self):
        resp = self.client.get(
            '/api/service/tasks/999999/context', headers=self._bearer(self.TOKEN)
        )
        self.assertEqual(resp.status_code, 404)

    def test_service_endpoint_ignores_personal_session(self):
        # 以项目负责人会话登录但不带 Bearer：端点只认服务身份，不借用个人账号
        task_id = self._create_task()
        self.client.post(
            '/auth/login',
            data={'username': 'rely_owner', 'password': self.PASSWORD},
            follow_redirects=False,
        )
        resp = self.client.get(f'/api/service/tasks/{task_id}/context')
        self.assertEqual(resp.status_code, 403)

    # ---------- Dify 错误分类：429 / 超时 ----------

    def test_429_is_retryable(self):
        error = urllib.error.HTTPError(
            'http://dify.local', 429, 'Too Many Requests', {}, io.BytesIO(b'busy')
        )
        with patch('urllib.request.urlopen', side_effect=error):
            with self.assertRaises(DifyError) as ctx:
                DifyClient('http://dify.local', 'key').run_workflow({}, 'u')
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.status_code, 429)

    def test_timeout_is_retryable(self):
        with patch('urllib.request.urlopen', side_effect=socket.timeout('timed out')):
            with self.assertRaises(DifyError) as ctx:
                DifyClient('http://dify.local', 'key', timeout=1).run_workflow({}, 'u')
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.code, 'DIFY_NETWORK_ERROR')

    # ---------- 状态转移矩阵 ----------

    def test_state_transition_matrix(self):
        # 待执行 -> 取消 -> 已取消
        tid_cancel = self._create_task()
        with self.app.app_context():
            self.assertEqual(cancel_task(tid_cancel).status, '已取消')
            with self.assertRaises(ValueError):
                cancel_task(tid_cancel)  # 终态不可再取消

        # 待执行 -> 执行成功 -> 已完成
        tid_done = self._create_task()
        with self.app.app_context():
            done = process_next_task(client=FakeDifyClient([ok_result()]))
            self.assertEqual(done.status, '已完成')
            with self.assertRaises(ValueError):
                resume_task(tid_done)  # 非等待人工不可恢复

        # 等待人工 -> 恢复 -> 排队 -> 完成
        tid_wait = self._create_task()
        with self.app.app_context():
            waiting = process_next_task(
                client=FakeDifyClient([ok_result({'requires_human': True, 'summary': '待确认'})])
            )
            self.assertEqual(waiting.status, '等待人工')
            self.assertEqual(resume_task(tid_wait).status, '排队中')
            self.assertEqual(process_next_task(client=FakeDifyClient([ok_result()])).status, '已完成')

        # 失败 -> retry -> 新任务
        tid_fail = self._create_task()
        with self.app.app_context():
            failed = process_next_task(
                client=FakeDifyClient([DifyError('bad', retryable=False)])
            )
            self.assertEqual(failed.status, '失败')
            new_task = retry_task(tid_fail)
            self.assertNotEqual(new_task.id, tid_fail)
            with self.assertRaises(ValueError):
                retry_task(tid_done)  # 已完成任务不可 retry

    def test_cancel_requested_discards_result(self):
        tid = self._create_task()
        with self.app.app_context():
            # 模拟调度器已领取任务进入执行中，此时收到取消请求
            from web.services.ai_task_service import claim_next_task
            self.assertIsNotNone(claim_next_task())
            cancel_task(tid)  # RUNNING 任务只置 cancel_requested
        with self.app.app_context():
            # cancel_requested 的任务再次领取时被跳过，process 返回 None
            self.assertIsNone(process_next_task(client=FakeDifyClient([ok_result()])))
            # 若工作流已返回，execute_task 应丢弃结果并转为已取消
            task = AiTask.query.get(tid)
            task.status = '执行中'
            db.session.commit()
            result = execute_task(tid, client=FakeDifyClient([ok_result()]))
            self.assertEqual(result.status, '已取消')
            self.assertIsNone(result.next_attempt_at)

    # ---------- 429 重试 + 重复执行幂等 ----------

    def test_429_error_queues_retry_then_success(self):
        tid = self._create_task(max_retries=1)
        fake = FakeDifyClient([
            DifyError('rate limited', retryable=True, status_code=429, code='DIFY_HTTP_ERROR'),
            ok_result({'summary': '重试后成功'}),
        ])
        with self.app.app_context():
            first = process_next_task(client=fake)
            self.assertEqual(first.status, '排队中')
            self.assertEqual(first.retry_count, 1)
            self.assertEqual(process_next_task(client=fake).status, '已完成')
        with self.app.app_context():
            self.assertEqual(WorkflowRun.query.filter_by(task_id=tid).count(), 2)

    def test_duplicate_process_does_not_reexecute(self):
        self._create_task()
        fake = FakeDifyClient([ok_result(), ok_result()])
        with self.app.app_context():
            first = process_next_task(client=fake)
            self.assertEqual(first.status, '已完成')
            second = process_next_task(client=fake)  # 无待执行任务
            self.assertIsNone(second)
            self.assertEqual(len(fake.calls), 1)
            self.assertEqual(WorkflowRun.query.count(), 1)

    # ---------- 真实调度线程端到端（假客户端，不访问外网） ----------

    def test_scheduler_thread_end_to_end(self):
        task_id = self._create_task(task_name='调度线程端到端')
        fake = FakeDifyClient([ok_result({'summary': '线程执行完成'})])
        with patch('web.services.dify_client.DifyClient.from_config', return_value=fake):
            scheduler = AiTaskScheduler(self.app, interval=0.05)
            scheduler.start()
            try:
                deadline = time.time() + 5
                status = None
                while time.time() < deadline:
                    with self.app.app_context():
                        status = AiTask.query.get(task_id).status
                    if status in ('已完成', '失败', '已取消'):
                        break
                    time.sleep(0.05)
            finally:
                scheduler.stop()
                scheduler.join(timeout=2)
        self.assertEqual(status, '已完成', f'调度线程未完成任务，当前状态={status}')
        self.assertEqual(len(fake.calls), 1)
        with self.app.app_context():
            task = AiTask.query.get(task_id)
            self.assertIn('线程执行完成', task.result_summary)
            self.assertEqual(WorkflowRun.query.filter_by(task_id=task_id).count(), 1)
            self.assertEqual(AiTaskStep.query.filter_by(task_id=task_id).first().status, '已完成')
            events = [row.event_type for row in AiTaskLog.query.filter_by(task_id=task_id).all()]
            self.assertIn('started', events)
            self.assertIn('completed', events)


    def test_service_context_includes_assigned_section(self):
        # 阶段7：任务上下文附上绑定章节的编号/标题，供章节体例 prompt 使用。
        from web.extensions import db
        from web.report_models import ReportSection
        from web.services import report_service

        task_id = self._create_task(task_name='章节体例上下文')
        with self.app.app_context():
            report, _ = report_service.create_report(
                self.project_id, {'report_name': '阶段7体例上下文报告'},
                created_by=self.owner_id)
            tree = report_service.section_tree(report.id)
            leaf_id = tree[0]['children'][0]['id']
            section = ReportSection.query.get(leaf_id)
            section.assigned_task_id = task_id
            db.session.commit()
            code, title = section.section_code, section.section_title
        data = self._service_context(task_id)
        self.assertEqual(data['section']['section_id'], leaf_id)
        self.assertEqual(data['section']['section_code'], code)
        self.assertEqual(data['section']['section_title'], title)

        # 未绑定章节的任务，section 应为 None
        plain_id = self._create_task(task_name='无章节任务')
        self.assertIsNone(self._service_context(plain_id)['section'])

    def _service_context(self, task_id):
        resp = self.client.get(
            f'/api/service/tasks/{task_id}/context',
            headers=self._bearer(self.TOKEN))
        self.assertEqual(resp.status_code, 200)
        return json.loads(resp.get_data(as_text=True))['data']

    def test_interrupted_tasks_recovered_on_scheduler_start(self):
        # 阶段 7 中断恢复：任务被领取为「执行中」后模拟进程重启，
        # 新调度线程启动时应把遗留任务重置回队列并重新执行至完成。
        task_id = self._create_task(task_name='中断恢复验证')
        with self.app.app_context():
            claimed = claim_next_task()
            self.assertEqual(claimed.status, '执行中')
            self.assertEqual(
                AiTaskStep.query.filter_by(task_id=task_id).first().status, '执行中'
            )
        fake = FakeDifyClient([ok_result({'summary': '恢复后执行完成'})])
        with patch('web.services.dify_client.DifyClient.from_config', return_value=fake):
            scheduler = AiTaskScheduler(self.app, interval=0.05)
            scheduler.start()
            try:
                deadline = time.time() + 5
                status = None
                while time.time() < deadline:
                    with self.app.app_context():
                        status = AiTask.query.get(task_id).status
                    if status in ('已完成', '失败', '已取消'):
                        break
                    time.sleep(0.05)
            finally:
                scheduler.stop()
                scheduler.join(timeout=2)
        self.assertEqual(status, '已完成', f'中断任务未被恢复执行，当前状态={status}')
        self.assertEqual(len(fake.calls), 1)
        with self.app.app_context():
            events = [row.event_type for row in AiTaskLog.query.filter_by(task_id=task_id).all()]
            self.assertIn('interrupted_recovered', events)
            self.assertIn('started', events)
            self.assertIn('completed', events)


if __name__ == '__main__':
    unittest.main()

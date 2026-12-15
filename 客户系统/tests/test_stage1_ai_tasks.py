"""阶段 1：AI 任务 API、状态机、重试与调度回归测试。"""

import datetime
import json
import os
import tempfile
import unittest

from web.ai_models import AiTask, AiTaskFile, AiTaskLog, AiTaskStep, WorkflowRun
from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import Project, User
from web.services.ai_task_service import (
    create_task,
    process_next_task,
    resume_task,
)
from web.services.dify_client import DifyError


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
        'workflow_run_id': 'dify-run-1',
        'task_id': 'dify-task-1',
        'status': 'succeeded',
        'outputs': outputs,
        'error': None,
        'raw': {'data': {'status': 'succeeded', 'outputs': outputs}},
    }


class Stage1AiTaskTest(unittest.TestCase):
    PASSWORD = 'Stage1Pass123!'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage1-')
        cls._config_backup = {
            'BASEDIR': Config.BASEDIR,
            'SQLALCHEMY_DATABASE_URI': Config.SQLALCHEMY_DATABASE_URI,
            'UPLOAD_FOLDER': Config.UPLOAD_FOLDER,
            'STANDARD_FILES_FOLDER': Config.STANDARD_FILES_FOLDER,
            'SECRET_KEY': Config.SECRET_KEY,
            'ADMIN_INITIAL_PASSWORD': Config.ADMIN_INITIAL_PASSWORD,
            'AI_TASK_RETRY_BACKOFF_SECONDS': Config.AI_TASK_RETRY_BACKOFF_SECONDS,
            'AI_TASK_MAX_RETRIES': Config.AI_TASK_MAX_RETRIES,
            'AI_TASK_SCHEDULER_ENABLED': Config.AI_TASK_SCHEDULER_ENABLED,
        }
        Config.BASEDIR = cls._tempdir.name
        test_db = os.path.join(cls._tempdir.name, 'stage1.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{test_db}'
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'stage1-test-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'stage1-init-admin-pass'
        Config.AI_TASK_RETRY_BACKOFF_SECONDS = 0
        Config.AI_TASK_MAX_RETRIES = 2
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            owner = User(username='ai_owner', role='engineer', last_active_time=now)
            owner.set_password(cls.PASSWORD)
            other = User(username='ai_other', role='engineer', last_active_time=now)
            other.set_password(cls.PASSWORD)
            visitor = User(username='ai_visitor', role='visitor', last_active_time=now)
            visitor.set_password(cls.PASSWORD)
            db.session.add_all([owner, other, visitor])
            db.session.flush()
            project = Project(name='阶段1 AI 测试项目', user_id=owner.id, is_valid=1)
            db.session.add(project)
            db.session.flush()
            visitor.visitor_projects_rel = [project]
            db.session.commit()
            cls.owner_id = owner.id
            cls.other_id = other.id
            cls.project_id = project.id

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
            for model in (AiTaskLog, WorkflowRun, AiTaskStep, AiTaskFile, AiTask):
                model.query.delete()
            db.session.commit()

    def _login(self, username):
        response = self.client.post(
            '/auth/login',
            data={'username': username, 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/home'), response.headers.get('Location'))

    def _create_direct(self, **overrides):
        params = {
            'project_id': self.project_id,
            'initiator_user_id': self.owner_id,
            'task_type': '资料分析',
            'task_name': '测试 AI 任务',
            'input_payload': {'query': '请分析项目资料'},
        }
        params.update(overrides)
        with self.app.app_context():
            task = create_task(**params)
            return task.id

    def test_api_create_task_and_idempotency(self):
        self._login('ai_owner')
        payload = {
            'project_id': self.project_id,
            'task_type': '资料分析',
            'task_name': 'API 创建任务',
            'input_payload': {'query': 'hello'},
            'idempotency_key': 'api-idem-1',
        }
        first = self.client.post('/api/ai/tasks', json=payload)
        self.assertEqual(first.status_code, 201)
        first_id = first.get_json()['data']['id']
        self.assertEqual(first.get_json()['data']['status'], '待执行')
        second = self.client.post('/api/ai/tasks', json=payload)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.get_json()['idempotent'])
        self.assertEqual(second.get_json()['data']['id'], first_id)

    def test_api_visitor_cannot_create_task(self):
        self._login('ai_visitor')
        response = self.client.post('/api/ai/tasks', json={
            'project_id': self.project_id,
            'task_type': '资料分析',
            'task_name': '访客任务',
        })
        self.assertEqual(response.status_code, 403)

    def test_api_list_detail_steps_and_manage_permissions(self):
        self._login('ai_owner')
        created = self.client.post('/api/ai/tasks', json={
            'project_id': self.project_id,
            'task_type': '资料分析',
            'task_name': '详情测试',
        })
        task_id = created.get_json()['data']['id']
        listing = self.client.get(f'/api/ai/tasks?project_id={self.project_id}')
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.get_json()['data'][0]['id'], task_id)
        detail = self.client.get(f'/api/ai/tasks/{task_id}')
        self.assertEqual(detail.status_code, 200)
        data = detail.get_json()['data']
        self.assertEqual(len(data['steps']), 1)
        self.assertEqual(data['steps'][0]['step_code'], 'run_workflow')
        self.assertGreaterEqual(len(data['logs']), 1)

        self._login('ai_other')
        visible = self.client.get(f'/api/ai/tasks/{task_id}')
        self.assertEqual(visible.status_code, 200)
        denied = self.client.post(f'/api/ai/tasks/{task_id}/cancel')
        self.assertEqual(denied.status_code, 403)

    def test_process_success_records_run_step_and_logs(self):
        task_id = self._create_direct(input_payload={'query': '分析资料'}, idempotency_key='success-1')
        fake = FakeDifyClient([ok_result()])
        with self.app.app_context():
            task = process_next_task(client=fake)
            self.assertEqual(task.id, task_id)
            self.assertEqual(task.status, '已完成')
            self.assertIn('分析完成', task.result_summary)
            self.assertEqual(task.retry_count, 0)
            self.assertEqual(len(fake.calls), 1)
            self.assertEqual(fake.calls[0]['inputs'], {'query': '分析资料'})
            self.assertEqual(fake.calls[0]['user'], f'xmglxtv5:{self.owner_id}')
            step = AiTaskStep.query.filter_by(task_id=task_id).first()
            self.assertEqual(step.status, '已完成')
            run = WorkflowRun.query.filter_by(task_id=task_id).first()
            self.assertEqual(run.status, 'succeeded')
            self.assertEqual(run.external_run_id, 'dify-run-1')
            events = [row.event_type for row in AiTaskLog.query.filter_by(task_id=task_id).all()]
            self.assertIn('started', events)
            self.assertIn('completed', events)

    def test_retry_then_success(self):
        task_id = self._create_direct(max_retries=1)
        fake = FakeDifyClient([
            DifyError('temporary timeout', retryable=True, code='TIMEOUT'),
            ok_result({'summary': '第二次成功'}),
        ])
        with self.app.app_context():
            first = process_next_task(client=fake)
            self.assertEqual(first.id, task_id)
            self.assertEqual(first.status, '排队中')
            self.assertEqual(first.retry_count, 1)
            self.assertIsNotNone(first.next_attempt_at)
            second = process_next_task(client=fake)
            self.assertEqual(second.id, task_id)
            self.assertEqual(second.status, '已完成')
            self.assertEqual(second.retry_count, 1)
        with self.app.app_context():
            self.assertEqual(WorkflowRun.query.filter_by(task_id=task_id).count(), 2)

    def test_non_retryable_error_fails(self):
        task_id = self._create_direct()
        fake = FakeDifyClient([DifyError('bad request', retryable=False, code='DIFY_HTTP_ERROR')])
        with self.app.app_context():
            task = process_next_task(client=fake)
            self.assertEqual(task.id, task_id)
            self.assertEqual(task.status, '失败')
            self.assertEqual(task.retry_count, 0)
            step = AiTaskStep.query.filter_by(task_id=task_id).first()
            self.assertEqual(step.status, '失败')

    def test_waiting_human_and_resume(self):
        task_id = self._create_direct()
        fake = FakeDifyClient([
            ok_result({'requires_human': True, 'summary': '需要人工确认'}),
            ok_result({'summary': '确认后完成'}),
        ])
        with self.app.app_context():
            waiting = process_next_task(client=fake)
            self.assertEqual(waiting.id, task_id)
            self.assertEqual(waiting.status, '等待人工')
            resumed = resume_task(task_id, self.owner_id)
            self.assertEqual(resumed.status, '排队中')
            done = process_next_task(client=fake)
            self.assertEqual(done.status, '已完成')

    def test_priority_claim_order(self):
        low = self._create_direct(task_name='low', priority='低')
        high = self._create_direct(task_name='high', priority='高')
        normal = self._create_direct(task_name='normal', priority='普通')
        fake = FakeDifyClient([ok_result(), ok_result(), ok_result()])
        with self.app.app_context():
            first = process_next_task(client=fake)
            self.assertEqual(first.id, high)
            second = process_next_task(client=fake)
            self.assertEqual(second.id, normal)
            third = process_next_task(client=fake)
            self.assertEqual(third.id, low)

    def test_cancel_queued_and_retry_creates_new_task(self):
        self._login('ai_owner')
        created = self.client.post('/api/ai/tasks', json={
            'project_id': self.project_id,
            'task_type': '资料分析',
            'task_name': '取消与重试',
        })
        task_id = created.get_json()['data']['id']
        canceled = self.client.post(f'/api/ai/tasks/{task_id}/cancel')
        self.assertEqual(canceled.status_code, 200)
        self.assertEqual(canceled.get_json()['data']['status'], '已取消')
        retried = self.client.post(f'/api/ai/tasks/{task_id}/retry')
        self.assertEqual(retried.status_code, 201)
        new_data = retried.get_json()['data']
        self.assertNotEqual(new_data['id'], task_id)
        self.assertEqual(new_data['retry_of_task_id'], task_id)
        self.assertEqual(new_data['status'], '待执行')

    def test_project_detail_shows_ai_task_panel_and_recent_task(self):
        task_id = self._create_direct(task_name='项目详情展示任务')
        self._login('ai_owner')
        response = self.client.get(f'/project/detail/{self.project_id}')
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('AI 任务', body)
        self.assertIn('项目详情展示任务', body)
        self.assertIn(f'#{task_id}', body)

    def test_step_dependency_and_resume_from_completed_step(self):
        task_id = self._create_direct(
            task_name='多步骤任务',
            steps=[
                {'step_code': 'step1', 'step_name': '第一步'},
                {'step_code': 'step2', 'step_name': '第二步', 'depends_on_step_code': 'step1'},
            ],
        )
        fake = FakeDifyClient([
            ok_result({'summary': '第一步完成'}),
            DifyError('temporary', retryable=True),
            ok_result({'summary': '第二步完成'}),
        ])
        with self.app.app_context():
            first = process_next_task(client=fake)
            self.assertEqual(first.status, '排队中')
            steps = AiTaskStep.query.filter_by(task_id=task_id).order_by(AiTaskStep.step_order.asc()).all()
            self.assertEqual([step.status for step in steps], ['已完成', '待执行'])
            self.assertEqual(len(fake.calls), 1)

            second = process_next_task(client=fake)
            self.assertEqual(second.status, '排队中')
            self.assertEqual(second.retry_count, 1)
            steps = AiTaskStep.query.filter_by(task_id=task_id).order_by(AiTaskStep.step_order.asc()).all()
            self.assertEqual([step.status for step in steps], ['已完成', '排队中'])
            self.assertEqual(len(fake.calls), 2)

            third = process_next_task(client=fake)
            self.assertEqual(third.status, '已完成')
            steps = AiTaskStep.query.filter_by(task_id=task_id).order_by(AiTaskStep.step_order.asc()).all()
            self.assertEqual([step.status for step in steps], ['已完成', '已完成'])
            self.assertEqual(len(fake.calls), 3)
            self.assertEqual(WorkflowRun.query.filter_by(task_id=task_id).count(), 3)

    def test_ai_task_dashboard_shows_counts_and_tasks(self):
        task_id = self._create_direct(task_name='AI看板测试任务')
        self._login('ai_owner')
        response = self.client.get('/ai/tasks')
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('AI 任务看板', body)
        self.assertIn('AI看板测试任务', body)
        self.assertIn(f'#{task_id}', body)
        self.assertIn('待执行', body)
        self._login('ai_visitor')
        self.assertEqual(self.client.get('/ai/tasks').status_code, 403)


if __name__ == '__main__':
    unittest.main()

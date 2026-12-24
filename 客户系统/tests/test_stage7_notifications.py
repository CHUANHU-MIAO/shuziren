"""阶段 7 / F4 C7+C8：审核退回/补充资料通知、AI 任务终态通知与通知批量写入测试。

覆盖：
1. 审核结果"退回修改 / 需要补充资料"通知报告负责人 + 版本创建者（去重、排除操作人、
   跳过不存在用户）；"通过"与章节保存不通知；标题/内容/深链/分类；通知失败不影响审核提交；
2. AI 任务到达 已完成/失败/等待人工 时仅通知发起人一次（幂等）；已取消与中间态不通知；
   重试中间态不通知、重试成功/耗尽只通知最终态；通知失败不影响任务状态/结果；
3. C8 影响通知批量写入：章节×收件人全部落库，单次批量提交（总 commit 由 1+N 降为 2）；
   create_notifications_bulk 清洗/跳过无效项/单 commit/异常回滚；单条 create_notification 兼容。

使用临时 SQLite、随机测试凭据与合成数据；假 Dify 客户端，不访问远程或生产库。
"""

import datetime
import os
import secrets
import tempfile
import unittest
import uuid
from unittest.mock import patch


def _make_test_credentials():
    return {
        'password': 'S7ntf-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
    }


CRED = _make_test_credentials()
USERNAMES = {
    'owner': 's7ntf-owner',
    'responsible': 's7ntf-responsible',
    'creator': 's7ntf-creator',
    'outsider': 's7ntf-outsider',
    'admin': 's7ntf-admin',
}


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
        'workflow_run_id': 'dify-run-stage7-notify',
        'task_id': 'dify-task-stage7-notify',
        'status': 'succeeded',
        'outputs': outputs,
        'error': None,
        'raw': {'data': {'status': 'succeeded', 'outputs': outputs}},
    }


class Stage7NotificationsTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config

        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-notify-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'FOLLOWUP_SCHEDULER_ENABLED',
            'AI_SERVICE_TOKEN', 'AI_TASK_RETRY_BACKOFF_SECONDS', 'AI_TASK_MAX_RETRIES',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        test_db = os.path.join(cls._tempdir.name, 'stage7_notifications.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + test_db
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = 'Admin-' + secrets.token_urlsafe(18)
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.FOLLOWUP_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = None
        Config.AI_TASK_RETRY_BACKOFF_SECONDS = 0
        Config.AI_TASK_MAX_RETRIES = 2

        from web.app import create_app
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

        from web.extensions import db
        from web.models import Project, User
        with cls.app.app_context():
            now = datetime.datetime.utcnow()
            users = {}
            for key in ('owner', 'responsible', 'creator', 'outsider'):
                user = User(username=USERNAMES[key], role='engineer', last_active_time=now)
                user.set_password(CRED['password'])
                users[key] = user
            admin = User(username=USERNAMES['admin'], role='admin', last_active_time=now)
            admin.set_password(CRED['password'])
            users['admin'] = admin
            db.session.add_all(list(users.values()))
            db.session.flush()
            project = Project(name='F4 C7/C8 通知测试合成项目', user_id=users['owner'].id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.ids = {key: user.id for key, user in users.items()}
            cls.project_id = project.id

    @classmethod
    def tearDownClass(cls):
        from web.config import Config
        from web.extensions import db
        with cls.app.app_context():
            db.session.remove()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    def setUp(self):
        from web.ai_models import AiTask, AiTaskFile, AiTaskLog, AiTaskStep, WorkflowRun
        from web.extensions import db
        from web.notification_models import Notification
        from web.report_models import (
            AiReviewRecord, Report, ReportSection, ReportSectionVersion, SectionDataDependency,
        )

        self.client.get('/auth/logout')
        with self.app.app_context():
            for model in (Notification, AiReviewRecord, SectionDataDependency):
                model.query.delete()
            db.session.query(ReportSection).update(
                {'current_version_id': None, 'assigned_task_id': None},
                synchronize_session=False)
            ReportSectionVersion.query.delete()
            ReportSection.query.delete()
            Report.query.delete()
            for model in (AiTaskLog, WorkflowRun, AiTaskStep, AiTaskFile, AiTask):
                model.query.delete()
            db.session.commit()

    # ---- 通用辅助 ----

    def _login(self, key):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={
            'username': USERNAMES[key], 'password': CRED['password']})
        self.assertEqual(resp.status_code, 302, resp.get_data(as_text=True))

    def _notifications(self, **filters):
        from web.notification_models import Notification
        with self.app.app_context():
            query = Notification.query
            if filters:
                query = query.filter_by(**filters)
            rows = query.order_by(Notification.id.asc()).all()
            return [{
                'id': row.id,
                'user_id': row.user_id,
                'project_id': row.project_id,
                'category': row.category,
                'title': row.title,
                'content': row.content,
                'link_ref': row.link_ref,
                'is_read': row.is_read,
            } for row in rows]

    def _make_section_ready(self, report_name, responsible_user_id, version_created_by):
        from web.services import report_service
        with self.app.app_context():
            report, _ = report_service.create_report(
                self.project_id,
                {'report_name': report_name, 'responsible_user_id': responsible_user_id},
                created_by=responsible_user_id or self.ids['owner'])
            tree = report_service.section_tree(report.id)
            leaf = tree[0]['children'][0]
            report_service.change_section_status(leaf['id'], '编制中')
            version = report_service.save_section_version(
                leaf['id'], {'content': '供人工审核的章节正文合成样例'},
                created_by=version_created_by)
            report_service.change_section_status(leaf['id'], '待人工审核')
            return {
                'report_id': report.id,
                'report_name': report_name,
                'section_id': leaf['id'],
                'section_code': leaf['section_code'],
                'section_title': leaf['section_title'],
                'version_id': version.id,
            }

    def _review_via_api(self, section_id, version_id, result, comment=None, as_key='owner'):
        self._login(as_key)
        payload = {'review_result': result}
        if comment is not None:
            payload['review_comment'] = comment
        return self.client.post(
            '/api/ai/sections/%d/versions/%d/review' % (section_id, version_id),
            json=payload)

    def _create_task(self, task_name, initiator_user_id=None, max_retries=2):
        from web.services.ai_task_service import create_task
        with self.app.app_context():
            task = create_task(
                project_id=self.project_id,
                initiator_user_id=initiator_user_id or self.ids['owner'],
                task_type='资料分析',
                task_name=task_name,
                input_payload={'query': '通知测试合成输入'},
                max_retries=max_retries,
            )
            return task.id

    # ---- C7：审核退回 / 需要补充资料通知 ----

    def test_review_return_notifies_responsible_and_creator_once_excluding_reviewer(self):
        import web.notification_models as notification_models

        info = self._make_section_ready(
            'C7审核退回通知报告-' + uuid.uuid4().hex[:8],
            responsible_user_id=self.ids['responsible'],
            version_created_by=self.ids['creator'])
        # 章节保存/送审阶段不产生通知
        self.assertEqual(self._notifications(), [])
        comment = '请补充投资估算依据，并核对建设规模与建设内容的一致性。'
        with patch.object(
                notification_models, 'create_notifications_bulk',
                wraps=notification_models.create_notifications_bulk) as bulk_spy:
            resp = self._review_via_api(
                info['section_id'], info['version_id'], '退回修改', comment)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '退回修改')
        # C7 多收件人复用批量 helper：一次调用写入全部收件人
        self.assertEqual(bulk_spy.call_count, 1)

        rows = self._notifications(category='审核退回')
        self.assertEqual(len(rows), 2)
        self.assertEqual({row['user_id'] for row in rows},
                         {self.ids['responsible'], self.ids['creator']})
        self.assertNotIn(self.ids['owner'], {row['user_id'] for row in rows})
        self.assertNotIn(self.ids['outsider'], {row['user_id'] for row in rows})
        expected_title = '章节审核退回：%s %s' % (
            info['section_code'], info['section_title'])
        expected_link = '/project/%d/report/%d#sec-%d' % (
            self.project_id, info['report_id'], info['section_id'])
        for row in rows:
            self.assertEqual(row['project_id'], self.project_id)
            self.assertEqual(row['category'], '审核退回')
            self.assertEqual(row['title'], expected_title)
            self.assertEqual(row['link_ref'], expected_link)
            self.assertFalse(row['is_read'])
            self.assertIn(info['report_name'], row['content'])
            self.assertIn(info['section_code'], row['content'])
            self.assertIn(info['section_title'], row['content'])
            self.assertIn('版本 V1', row['content'])
            self.assertIn('审核结果：退回修改', row['content'])
            self.assertIn(comment, row['content'])

    def test_review_need_more_material_notifies_remaining_recipient_when_reviewer_is_creator(self):
        info = self._make_section_ready(
            'C7需要补充资料通知报告-' + uuid.uuid4().hex[:8],
            responsible_user_id=self.ids['responsible'],
            version_created_by=self.ids['owner'])  # 操作人本人同时是版本创建者
        long_comment = '请补充节能评估与消防专篇依据。' * 40  # 640 字，验证摘要截断
        resp = self._review_via_api(
            info['section_id'], info['version_id'], '需要补充资料', long_comment)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '待资料')

        rows = self._notifications(category='审核退回')
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['user_id'], self.ids['responsible'])
        self.assertNotEqual(row['user_id'], self.ids['owner'])
        self.assertEqual(row['title'], '章节需补充资料：%s %s' % (
            info['section_code'], info['section_title']))
        self.assertIn('审核结果：需要补充资料', row['content'])
        self.assertIn(long_comment[:300] + '…', row['content'])
        self.assertNotIn(long_comment, row['content'])
        self.assertEqual(row['link_ref'], '/project/%d/report/%d#sec-%d' % (
            self.project_id, info['report_id'], info['section_id']))

        from web.report_models import AiReviewRecord, ReportSection, ReportSectionVersion
        with self.app.app_context():
            record = AiReviewRecord.query.filter_by(
                section_version_id=info['version_id']).one()
            self.assertEqual(record.review_result, '需要补充资料')
            self.assertEqual(record.review_comment, long_comment)
            from web.extensions import db
            section = db.session.get(ReportSection, info['section_id'])
            version = db.session.get(ReportSectionVersion, info['version_id'])
            self.assertEqual(section.section_status, '待资料')
            self.assertEqual(version.review_status, '需要补充资料')

    def test_review_excludes_reviewer_when_reviewer_is_both_responsible_and_creator(self):
        info = self._make_section_ready(
            'C7操作人双角色报告-' + uuid.uuid4().hex[:8],
            responsible_user_id=self.ids['owner'],
            version_created_by=self.ids['owner'])
        resp = self._review_via_api(
            info['section_id'], info['version_id'], '退回修改', '请修改后重新送审')
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '退回修改')
        # 收件人仅操作人本人 → 全部排除，不产生通知也不报错
        self.assertEqual(self._notifications(), [])

    def test_review_approve_and_section_saves_do_not_notify(self):
        info = self._make_section_ready(
            'C7审核通过不通知报告-' + uuid.uuid4().hex[:8],
            responsible_user_id=self.ids['responsible'],
            version_created_by=self.ids['creator'])
        resp = self._review_via_api(
            info['section_id'], info['version_id'], '通过', '内容完整，同意通过')
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '已审核')
        self.assertEqual(self._notifications(), [])

        # 已审核后再次保存新版本仍不通知
        self._login('owner')
        save = self.client.post('/api/ai/sections/%d/versions' % info['section_id'],
                                json={'content': '审核通过后的修订保存内容'})
        self.assertEqual(save.status_code, 201, save.get_data(as_text=True))
        self.assertEqual(self._notifications(), [])

    def test_review_notification_skips_missing_or_invalid_users(self):
        from web.extensions import db
        from web.report_models import Report

        # 场景一：报告负责人指向不存在的用户 → 只通知版本创建者
        info = self._make_section_ready(
            'C7负责人无效报告-' + uuid.uuid4().hex[:8],
            responsible_user_id=self.ids['responsible'],
            version_created_by=self.ids['creator'])
        with self.app.app_context():
            report = db.session.get(Report, info['report_id'])
            report.responsible_user_id = 987654321
            db.session.commit()
        resp = self._review_via_api(
            info['section_id'], info['version_id'], '退回修改', '负责人无效也应可读')
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        rows = self._notifications(category='审核退回')
        self.assertEqual([row['user_id'] for row in rows], [self.ids['creator']])

        # 场景二：版本创建者为 None → 只通知有效的报告负责人
        info2 = self._make_section_ready(
            'C7创建者缺失报告-' + uuid.uuid4().hex[:8],
            responsible_user_id=self.ids['responsible'],
            version_created_by=None)
        resp2 = self._review_via_api(
            info2['section_id'], info2['version_id'], '退回修改', '创建者缺失也正常')
        self.assertEqual(resp2.status_code, 200, resp2.get_data(as_text=True))
        rows2 = self._notifications(category='审核退回')
        self.assertEqual(len(rows2), 2)
        link2 = '/project/%d/report/%d#sec-%d' % (
            self.project_id, info2['report_id'], info2['section_id'])
        info2_rows = [row for row in rows2 if row['link_ref'] == link2]
        self.assertEqual([row['user_id'] for row in info2_rows], [self.ids['responsible']])

    def test_review_notification_failure_does_not_rollback_review(self):
        import web.notification_models as notification_models
        from web.extensions import db
        from web.report_models import AiReviewRecord, ReportSection, ReportSectionVersion

        info = self._make_section_ready(
            'C7通知失败隔离报告-' + uuid.uuid4().hex[:8],
            responsible_user_id=self.ids['responsible'],
            version_created_by=self.ids['creator'])
        with patch.object(notification_models, 'create_notifications_bulk',
                          side_effect=RuntimeError('notification storage down')):
            resp = self._review_via_api(
                info['section_id'], info['version_id'], '退回修改', '通知失败不影响审核')
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '退回修改')
        with self.app.app_context():
            db.session.expire_all()
            section = db.session.get(ReportSection, info['section_id'])
            version = db.session.get(ReportSectionVersion, info['version_id'])
            self.assertEqual(section.section_status, '退回修改')
            self.assertEqual(version.review_status, '退回修改')
            record = AiReviewRecord.query.filter_by(
                section_version_id=info['version_id']).one()
            self.assertEqual(record.review_result, '退回修改')
        self.assertEqual(self._notifications(), [])

    # ---- C7：AI 任务终态通知 ----

    def test_task_done_notifies_initiator_once_and_is_idempotent(self):
        from web.extensions import db
        from web.ai_models import AiTask, WorkflowRun
        from web.services.ai_task_service import process_next_task, _notify_task_terminal

        task_id = self._create_task('可研资料分析任务')
        fake = FakeDifyClient([ok_result({'summary': '资料分析完成：识别 3 项事实'})])
        with self.app.app_context():
            task = process_next_task(client=fake)
            self.assertEqual(task.id, task_id)
            self.assertEqual(task.status, '已完成')
            # 重复调度：无待执行任务，不重复通知
            self.assertIsNone(process_next_task(client=fake))
            self.assertEqual(WorkflowRun.query.filter_by(task_id=task_id, status='succeeded').count(), 1)
            # 防御性幂等：对已通知的终态再次调用 helper 不新增通知
            self.assertIsNone(_notify_task_terminal(db.session.get(AiTask, task_id)))

        rows = self._notifications(category='任务状态')
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['user_id'], self.ids['owner'])
        self.assertEqual(row['project_id'], self.project_id)
        self.assertEqual(row['category'], '任务状态')
        self.assertEqual(row['title'], 'AI 任务已完成：#%d 可研资料分析任务' % task_id)
        self.assertFalse(row['is_read'])
        self.assertIn('#%d' % task_id, row['content'])
        self.assertIn('可研资料分析任务', row['content'])
        self.assertIn('状态：已完成', row['content'])
        self.assertIn('资料分析完成', row['content'])
        self.assertEqual(row['link_ref'], '/project/detail/%d#tasks' % self.project_id)
        # 仅通知发起人
        self.assertEqual(self._notifications(user_id=self.ids['responsible']), [])
        self.assertEqual(self._notifications(user_id=self.ids['outsider']), [])
        # 已完成任务不可再次执行（状态机拒绝，通知数不变）
        with self.app.app_context():
            from web.services.ai_task_service import execute_task
            with self.assertRaises(ValueError):
                execute_task(task_id, client=fake)
        self.assertEqual(len(self._notifications(category='任务状态')), 1)

    def test_task_failed_notifies_error_once(self):
        from web.services.ai_task_service import process_next_task
        from web.services.dify_client import DifyError

        task_id = self._create_task('失败的资料分析任务')
        fake = FakeDifyClient([DifyError('模型服务不可用', retryable=False)])
        with self.app.app_context():
            task = process_next_task(client=fake)
            self.assertEqual(task.status, '失败')
            self.assertIsNone(process_next_task(client=fake))
        rows = self._notifications(category='任务状态')
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['user_id'], self.ids['owner'])
        self.assertEqual(row['title'], 'AI 任务失败：#%d 失败的资料分析任务' % task_id)
        self.assertIn('状态：失败', row['content'])
        self.assertIn('模型服务不可用', row['content'])
        self.assertEqual(row['link_ref'], '/project/detail/%d#tasks' % self.project_id)

    def test_task_retry_intermediate_status_not_notified_then_done_once(self):
        from web.services.ai_task_service import process_next_task
        from web.services.dify_client import DifyError

        task_id = self._create_task('先重试后成功的任务', max_retries=1)
        fake = FakeDifyClient([
            DifyError('temporary timeout', retryable=True),
            ok_result({'summary': '重试后成功完成'}),
        ])
        with self.app.app_context():
            first = process_next_task(client=fake)
            self.assertEqual(first.status, '排队中')
            self.assertEqual(first.retry_count, 1)
        self.assertEqual(self._notifications(category='任务状态'), [])
        with self.app.app_context():
            second = process_next_task(client=fake)
            self.assertEqual(second.status, '已完成')
        rows = self._notifications(category='任务状态')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['title'], 'AI 任务已完成：#%d 先重试后成功的任务' % task_id)
        self.assertIn('重试后成功完成', rows[0]['content'])

    def test_task_retry_exhausted_notifies_failure_once(self):
        from web.services.ai_task_service import process_next_task
        from web.services.dify_client import DifyError

        task_id = self._create_task('重试耗尽的任务', max_retries=1)
        fake = FakeDifyClient([
            DifyError('第一次超时', retryable=True),
            DifyError('第二次仍然超时', retryable=True),
        ])
        with self.app.app_context():
            first = process_next_task(client=fake)
            self.assertEqual(first.status, '排队中')
            second = process_next_task(client=fake)
            self.assertEqual(second.status, '失败')
        rows = self._notifications(category='任务状态')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['title'], 'AI 任务失败：#%d 重试耗尽的任务' % task_id)
        self.assertIn('第二次仍然超时', rows[0]['content'])

    def test_task_waiting_notifies_once_and_done_after_resume_notifies_again(self):
        from web.services.ai_task_service import process_next_task, resume_task

        task_id = self._create_task('等待人工确认的任务')
        fake = FakeDifyClient([
            ok_result({'requires_human': True, 'summary': '需要人工确认投资估算'}),
            ok_result({'summary': '确认后编制完成'}),
        ])
        with self.app.app_context():
            waiting = process_next_task(client=fake)
            self.assertEqual(waiting.status, '等待人工')
            # 等待人工不会被重复领取
            self.assertIsNone(process_next_task(client=fake))
        rows = self._notifications(category='任务状态')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['title'], 'AI 任务等待人工：#%d 等待人工确认的任务' % task_id)
        self.assertIn('状态：等待人工', rows[0]['content'])
        self.assertIn('需要人工确认投资估算', rows[0]['content'])
        self.assertEqual(rows[0]['link_ref'], '/project/detail/%d#tasks' % self.project_id)

        with self.app.app_context():
            resumed = resume_task(task_id, self.ids['owner'])
            self.assertEqual(resumed.status, '排队中')
        # 恢复为排队中属于中间态，不新增通知
        self.assertEqual(len(self._notifications(category='任务状态')), 1)
        with self.app.app_context():
            done = process_next_task(client=fake)
            self.assertEqual(done.id, task_id)
            self.assertEqual(done.status, '已完成')
        rows = self._notifications(category='任务状态')
        self.assertEqual(
            [row['title'] for row in rows],
            ['AI 任务等待人工：#%d 等待人工确认的任务' % task_id,
             'AI 任务已完成：#%d 等待人工确认的任务' % task_id])

    def test_task_canceled_and_non_terminal_states_not_notified(self):
        from web.services.ai_task_service import cancel_task, claim_next_task, execute_task

        pending_id = self._create_task('待执行后取消的任务')
        canceled_id = self._create_task('待执行直接取消的任务')
        # 待执行不通知
        self.assertEqual(self._notifications(category='任务状态'), [])
        with self.app.app_context():
            canceled = cancel_task(canceled_id, self.ids['owner'])
            self.assertEqual(canceled.status, '已取消')
        self.assertEqual(self._notifications(category='任务状态'), [])
        with self.app.app_context():
            claimed = claim_next_task()
            self.assertEqual(claimed.id, pending_id)
            self.assertEqual(claimed.status, '执行中')  # 运行中不通知
        self.assertEqual(self._notifications(category='任务状态'), [])
        with self.app.app_context():
            cancel_task(pending_id, self.ids['owner'])  # 执行中仅置取消请求
        self.assertEqual(self._notifications(category='任务状态'), [])
        with self.app.app_context():
            result = execute_task(pending_id, client=FakeDifyClient([ok_result()]))
            self.assertEqual(result.status, '已取消')  # 已取消不通知
        self.assertEqual(self._notifications(category='任务状态'), [])

    def test_task_with_missing_initiator_skips_notification(self):
        from web.services.ai_task_service import process_next_task

        task_id = self._create_task('发起人无效的任务', initiator_user_id=987654321)
        with self.app.app_context():
            done = process_next_task(client=FakeDifyClient([ok_result({'summary': '仍然完成'})]))
            self.assertEqual(done.id, task_id)
            self.assertEqual(done.status, '已完成')
            self.assertIn('仍然完成', done.result_summary)
        self.assertEqual(self._notifications(category='任务状态'), [])

    def test_task_notification_failure_does_not_affect_task_state_or_result(self):
        import web.notification_models as notification_models
        from web.extensions import db
        from web.ai_models import AiTask, AiTaskLog, AiTaskStep, WorkflowRun
        from web.services.ai_task_service import process_next_task
        from web.services.dify_client import DifyError

        done_id = self._create_task('通知失败仍完成的任务')
        failed_id = self._create_task('通知失败仍失败的任务')
        fake = FakeDifyClient([
            ok_result({'summary': '完成结果保留'}),
            DifyError('执行错误保留', retryable=False),
        ])
        with patch.object(notification_models, 'create_notifications_bulk',
                          side_effect=RuntimeError('notification storage down')):
            with self.app.app_context():
                done = process_next_task(client=fake)
                failed = process_next_task(client=fake)
                self.assertEqual(done.status, '已完成')
                self.assertIn('完成结果保留', done.result_summary)
                self.assertEqual(failed.status, '失败')
                self.assertIn('执行错误保留', failed.error_message)
                self.assertEqual(
                    AiTaskStep.query.filter_by(task_id=done_id).first().status, '已完成')
                self.assertEqual(
                    WorkflowRun.query.filter_by(task_id=done_id).first().status, 'succeeded')
                self.assertEqual(
                    AiTaskLog.query.filter_by(task_id=done_id, event_type='completed').count(), 1)
                self.assertEqual(
                    AiTaskLog.query.filter_by(task_id=failed_id, event_type='failed').count(), 1)
                db.session.expire_all()
                self.assertEqual(db.session.get(AiTask, done_id).status, '已完成')
                self.assertEqual(db.session.get(AiTask, failed_id).status, '失败')
        self.assertEqual(self._notifications(category='任务状态'), [])

    def test_task_notification_link_targets_existing_workbench_tasks_tab(self):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        workbench_js = os.path.join(base_dir, 'web', 'static', 'js', 'workbench.js')
        with open(workbench_js, 'r', encoding='utf-8') as handle:
            js = handle.read()
        # 工作台 JS 明确将 #tasks 映射到 AI 任务页签
        self.assertIn("'tasks': 'tasks'", js)
        self.assertIn("String(window.location.hash || '').replace(/^#/, '').toLowerCase()", js)
        self._login('owner')
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        html = resp.get_data(as_text=True)
        self.assertIn('id="tab-tasks"', html)
        self.assertIn('id="panel-tasks"', html)
        self.assertIn('data-tab="tasks"', html)

    # ---- C8：通知扇出批量写入 ----

    def _add_impact_fixture(self, report_name, responsible_user_id, refs):
        from web.services import report_review_service, report_service
        with self.app.app_context():
            report, _ = report_service.create_report(
                self.project_id,
                {'report_name': report_name, 'responsible_user_id': responsible_user_id},
                created_by=responsible_user_id or self.ids['owner'])
            tree = report_service.section_tree(report.id)
            sections = []
            for index, ref in enumerate(refs):
                node = tree[0]['children'][index]
                report_review_service.add_dependency(node['id'], {
                    'data_type': 'fact', 'data_ref_id': ref, 'dependency_type': 'direct'})
                sections.append({
                    'section_id': node['id'],
                    'section_code': node['section_code'],
                    'section_title': node['section_title'],
                    'report_id': report.id,
                    'ref': ref,
                })
            return sections

    def test_mark_impacted_bulk_writes_all_fanout_in_single_notification_commit(self):
        import web.notification_models as notification_models
        from web.extensions import db
        from web.report_models import SectionDataDependency
        from web.services import report_review_service

        fact_ref = 960001 + (uuid.uuid4().int % 10000)
        report1_sections = self._add_impact_fixture(
            'C8批量影响报告一-' + uuid.uuid4().hex[:8],
            self.ids['responsible'], [fact_ref, fact_ref])
        report2_sections = self._add_impact_fixture(
            'C8批量影响报告二-' + uuid.uuid4().hex[:8],
            self.ids['creator'], [fact_ref])
        # 第三份报告负责人与项目创建者重合，验证去重
        self._add_impact_fixture(
            'C8批量影响报告三-' + uuid.uuid4().hex[:8],
            self.ids['owner'], [fact_ref + 10000])
        sections = report1_sections + report2_sections
        self.assertEqual(len(sections), 3)
        # 收件人 = 项目创建者(owner) + 报告一负责人(responsible) + 报告二负责人(creator)，共 3 人
        expected_recipients = {self.ids['owner'], self.ids['responsible'], self.ids['creator']}
        expected_total = len(sections) * len(expected_recipients)

        with self.app.app_context():
            session = db.session()
            with patch.object(session, 'commit', wraps=session.commit) as commit_spy, \
                    patch.object(notification_models, 'create_notifications_bulk',
                                 wraps=notification_models.create_notifications_bulk) as bulk_spy:
                impacted = report_review_service.mark_impacted(
                    'fact', [fact_ref], note='C8 批量影响通知备注')
            self.assertEqual(sorted(impacted), sorted(s['section_id'] for s in sections))
            # 1 次依赖状态提交 + 1 次批量通知提交 = 2；原逐条实现为 1 + 3×3 = 10 次
            self.assertEqual(commit_spy.call_count, 2)
            self.assertEqual(bulk_spy.call_count, 1)
            deps = SectionDataDependency.query.filter(
                SectionDataDependency.section_id.in_([s['section_id'] for s in sections])
            ).all()
            self.assertEqual(len(deps), 3)
            for dep in deps:
                self.assertEqual(dep.impact_status, '可能受影响')
                self.assertEqual(dep.impact_note, 'C8 批量影响通知备注')

        rows = self._notifications(category='依赖影响')
        self.assertEqual(len(rows), expected_total)
        self.assertEqual(len(rows), 9)
        self.assertEqual({row['user_id'] for row in rows}, expected_recipients)
        self.assertNotIn(self.ids['outsider'], {row['user_id'] for row in rows})
        self.assertNotIn(self.ids['admin'], {row['user_id'] for row in rows})
        section_link_by_code = {
            (s['section_code'], s['section_title']): '/project/%d/report/%d#sec-%d' % (
                self.project_id, s['report_id'], s['section_id'])
            for s in sections
        }
        for section in sections:
            expected_title = '章节「%s %s」标记为可能受影响' % (
                section['section_code'], section['section_title'])
            expected_section_link = section_link_by_code[
                (section['section_code'], section['section_title'])]
            matched = [row for row in rows
                       if row['title'] == expected_title
                       and row['link_ref'] == expected_section_link]
            self.assertEqual(len(matched), 3)
            self.assertEqual({row['user_id'] for row in matched}, expected_recipients)
            for row in matched:
                self.assertEqual(row['project_id'], self.project_id)
                self.assertEqual(row['content'], 'C8 批量影响通知备注')
                self.assertEqual(row['link_ref'], expected_section_link)
                self.assertFalse(row['is_read'])

    def test_mark_impacted_notification_failure_keeps_impact_marks(self):
        import web.notification_models as notification_models
        from web.extensions import db
        from web.report_models import SectionDataDependency
        from web.services import report_review_service

        fact_ref = 970001 + (uuid.uuid4().int % 10000)
        sections = self._add_impact_fixture(
            'C8通知失败隔离报告-' + uuid.uuid4().hex[:8],
            self.ids['responsible'], [fact_ref, fact_ref + 1])
        with patch.object(notification_models, 'create_notifications_bulk',
                          side_effect=RuntimeError('bulk notification down')):
            with self.app.app_context():
                impacted = report_review_service.mark_impacted(
                    'fact', [fact_ref, fact_ref + 1], note='通知失败仍应标记')
                self.assertEqual(sorted(impacted), sorted(s['section_id'] for s in sections))
        self.assertEqual(self._notifications(), [])
        with self.app.app_context():
            db.session.expire_all()
            deps = SectionDataDependency.query.filter(
                SectionDataDependency.section_id.in_([s['section_id'] for s in sections])
            ).all()
            self.assertEqual(len(deps), 2)
            for dep in deps:
                self.assertEqual(dep.impact_status, '可能受影响')
                self.assertEqual(dep.impact_note, '通知失败仍应标记')

    # ---- create_notifications_bulk 单元与 create_notification 兼容 ----

    def test_create_notifications_bulk_cleans_rows_and_commits_once(self):
        import web.notification_models as notification_models
        from web.extensions import db
        from web.notification_models import Notification, create_notifications_bulk

        long_title = '标题' * 150  # 300 字，应截断到 200
        items = [
            {'user_id': self.ids['owner'], 'title': long_title,
             'project_id': self.project_id, 'category': '审核退回',
             'content': '正文一', 'link_ref': '/project/%d/report/1#sec-1' % self.project_id},
            {'user_id': None, 'title': '缺少收件人应跳过'},
            {'user_id': 'abc', 'title': '非法收件人应跳过'},
            {'user_id': self.ids['responsible'], 'title': '默认分类与空项目',
             'project_id': None, 'category': '不存在的分类'},
            'not-a-dict',
            {'title': '缺少 user_id 应跳过'},
        ]
        with self.app.app_context():
            session = db.session()
            with patch.object(session, 'commit', wraps=session.commit) as commit_spy:
                rows = create_notifications_bulk(items)
            self.assertEqual(commit_spy.call_count, 1)
            self.assertIsNotNone(rows)
            self.assertEqual(len(rows), 2)
            stored = Notification.query.order_by(Notification.id.asc()).all()
            self.assertEqual([row.user_id for row in stored],
                             [self.ids['owner'], self.ids['responsible']])
            first, second = stored
            self.assertEqual(len(first.title), 200)
            self.assertEqual(first.title, long_title[:200])
            self.assertEqual(first.project_id, self.project_id)
            self.assertEqual(first.category, '审核退回')
            self.assertEqual(first.content, '正文一')
            self.assertEqual(first.link_ref, '/project/%d/report/1#sec-1' % self.project_id)
            self.assertFalse(first.is_read)
            self.assertEqual(second.title, '默认分类与空项目')
            self.assertEqual(second.category, '依赖影响')
            self.assertIsNone(second.project_id)
            self.assertIsNone(second.content)
            self.assertIsNone(second.link_ref)
            self.assertFalse(second.is_read)

    def test_create_notifications_bulk_empty_and_commit_failure(self):
        from web.extensions import db
        from web.notification_models import Notification, create_notifications_bulk

        with self.app.app_context():
            session = db.session()
            with patch.object(session, 'commit', wraps=session.commit) as commit_spy:
                self.assertEqual(create_notifications_bulk([]), [])
                self.assertEqual(
                    create_notifications_bulk([
                        {'user_id': None, 'title': '全部无效'},
                        {'user_id': 'x', 'title': '全部无效'},
                    ]), [])
            self.assertEqual(commit_spy.call_count, 0)

            with patch.object(session, 'commit', side_effect=RuntimeError('db commit failed')):
                result = create_notifications_bulk([
                    {'user_id': self.ids['owner'], 'title': '批量提交失败应回滚',
                     'project_id': self.project_id},
                ])
            self.assertIsNone(result)
            db.session.expire_all()
            self.assertEqual(Notification.query.count(), 0)

    def test_create_notification_single_still_works(self):
        from web.notification_models import Notification, create_notification

        with self.app.app_context():
            row = create_notification(
                self.ids['owner'], '单条通知兼容', project_id=self.project_id,
                category='任务状态', content='单条正文',
                link_ref='/project/detail/%d#tasks' % self.project_id)
            self.assertIsNotNone(row)
            self.assertEqual(row.title, '单条通知兼容')
            self.assertEqual(row.category, '任务状态')
            self.assertEqual(row.project_id, self.project_id)
            self.assertEqual(row.content, '单条正文')
            self.assertFalse(row.is_read)
            self.assertIsNone(create_notification(None, '无效收件人'))
            self.assertEqual(Notification.query.count(), 1)
            fallback = create_notification(
                self.ids['responsible'], '分类回退', category='未知分类')
            self.assertEqual(fallback.category, '依赖影响')
            self.assertEqual(Notification.query.count(), 2)
if __name__ == '__main__':
    unittest.main()

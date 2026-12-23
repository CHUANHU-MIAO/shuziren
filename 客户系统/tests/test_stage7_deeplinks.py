"""阶段 7 / F4-1：通知深链与报告工作区 #deliverables 深链测试。

覆盖：
1. 影响标记通知直达 /project/<pid>/report/<rid>#sec-<sid>，收件人口径不变；
2. 跟进调度/完成通知直达 /project/<pid>/report/<rid>#deliverables；
3. 工作区 JS 识别 #deliverables、复用右栏 Tab 切换、监听 hashchange，
   不破坏 #sec-<id>，且不使用 HTML 字符串拼接；
4. 项目负责人可访问报告工作区页面，页面包含成果面板与工作区脚本。

使用临时 SQLite、随机测试凭据与合成数据，不读取密钥文件、不访问远程或生产库。
"""

import datetime
import os
import secrets
import tempfile
import unittest
import uuid


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE_JS = os.path.join(BASE_DIR, 'web', 'static', 'js', 'report_workspace.js')


def _make_test_credentials():
    return {
        'password': 'S7dl-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
    }


CRED = _make_test_credentials()
OWNER_USERNAME = 's7dl-owner'


class Stage7DeeplinksTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config

        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-deeplinks-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'FOLLOWUP_SCHEDULER_ENABLED',
            'AI_SERVICE_TOKEN',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        test_db = os.path.join(cls._tempdir.name, 's7_deeplinks.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + test_db
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = 'Admin-' + secrets.token_urlsafe(18)
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.FOLLOWUP_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = None

        from web.app import create_app
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

        from web.extensions import db
        from web.models import Project, User
        with cls.app.app_context():
            now = datetime.datetime.utcnow()
            owner = User(username=OWNER_USERNAME, role='engineer', last_active_time=now)
            owner.set_password(CRED['password'])
            reporter = User(username='s7dl-reporter', role='engineer', last_active_time=now)
            reporter.set_password(CRED['password'])
            outsider = User(username='s7dl-outsider', role='engineer', last_active_time=now)
            outsider.set_password(CRED['password'])
            db.session.add_all([owner, reporter, outsider])
            db.session.flush()
            project = Project(name='深链测试合成项目', user_id=owner.id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.owner_id = owner.id
            cls.reporter_id = reporter.id
            cls.outsider_id = outsider.id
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
        self.client.get('/auth/logout')

    def _new_report_and_leaf(self, responsible_user_id=None):
        from web.services import report_service
        name = '深链测试报告-' + uuid.uuid4().hex[:8]
        with self.app.app_context():
            report, _ = report_service.create_report(
                self.project_id, {'report_name': name},
                created_by=responsible_user_id or self.owner_id)
            tree = report_service.section_tree(report.id)
            leaf = tree[0]['children'][0]
            return {'report_id': report.id, 'leaf_id': leaf['id']}

    def _login_owner(self):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={
            'username': OWNER_USERNAME, 'password': CRED['password']})
        self.assertEqual(resp.status_code, 302, resp.get_data(as_text=True))
        self.assertNotIn('/change_password', resp.headers.get('Location', ''))

    # ---- 通知 link_ref ----

    def test_impact_notification_deeplinks_to_section(self):
        from web.extensions import db
        from web.notification_models import Notification
        from web.services import report_review_service

        info = self._new_report_and_leaf(responsible_user_id=self.reporter_id)
        fact_ref = 700000 + (uuid.uuid4().int % 100000)
        expected = '/project/%d/report/%d#sec-%d' % (
            self.project_id, info['report_id'], info['leaf_id'])
        with self.app.app_context():
            report_review_service.add_dependency(info['leaf_id'], {
                'data_type': 'fact', 'data_ref_id': fact_ref,
                'dependency_type': 'direct'})
            before_id = db.session.query(db.func.max(Notification.id)).scalar() or 0
            impacted = report_review_service.mark_impacted(
                'fact', [fact_ref], note='深链测试：影响标记')
            self.assertIn(info['leaf_id'], impacted)
            rows = Notification.query.filter(
                Notification.id > before_id,
                Notification.project_id == self.project_id).all()
            # 收件人口径保持：项目创建者 + 报告负责人（去重），不通知无关用户
            self.assertEqual(len(rows), 2)
            self.assertEqual({row.user_id for row in rows},
                             {self.owner_id, self.reporter_id})
            self.assertNotIn(self.outsider_id, {row.user_id for row in rows})
            for row in rows:
                self.assertEqual(row.link_ref, expected)
                self.assertNotIn('/project/detail/', row.link_ref or '')
                self.assertNotIn('/projects/', row.link_ref or '')

    def test_followup_notifications_deeplink_to_deliverables(self):
        from web.extensions import db
        from web.notification_models import Notification
        from web.services.followup_service import (
            execute_followup,
            schedule_followup_for_report,
        )

        info = self._new_report_and_leaf()
        expected = '/project/%d/report/%d#deliverables' % (
            self.project_id, info['report_id'])
        with self.app.app_context():
            before_id = db.session.query(db.func.max(Notification.id)).scalar() or 0
            followup, created = schedule_followup_for_report(info['report_id'])
            self.assertTrue(created)
            execute_followup(followup.id)
            rows = Notification.query.filter(
                Notification.id > before_id,
                Notification.project_id == self.project_id).order_by(
                Notification.id.asc()).all()
            self.assertEqual(len(rows), 2)
            self.assertEqual({row.user_id for row in rows}, {self.owner_id})
            self.assertIn('跟进完成', rows[1].title)
            for row in rows:
                self.assertEqual(row.link_ref, expected)
                self.assertNotIn('/project/detail/', row.link_ref or '')
                self.assertNotIn('/projects/', row.link_ref or '')

    def test_deeplink_helpers_fallback_when_report_id_missing(self):
        from types import SimpleNamespace
        from web.services.followup_service import _followup_notification_link
        from web.services.report_review_service import _impact_notification_link

        section = SimpleNamespace(project_id=12, report_id=None, id=34)
        self.assertEqual(_impact_notification_link(section),
                         '/project/detail/12#reportCard')
        section_with_report = SimpleNamespace(project_id=12, report_id=56, id=34)
        self.assertEqual(_impact_notification_link(section_with_report),
                         '/project/12/report/56#sec-34')

        followup = SimpleNamespace(project_id=12, report_id=None)
        self.assertEqual(_followup_notification_link(followup),
                         '/project/detail/12#reportCard')
        followup_with_report = SimpleNamespace(project_id=12, report_id=56)
        self.assertEqual(_followup_notification_link(followup_with_report),
                         '/project/12/report/56#deliverables')

    # ---- 前端静态契约 ----

    def test_workspace_js_handles_deliverables_hash_without_html_injection(self):
        with open(WORKSPACE_JS, 'r', encoding='utf-8') as handle:
            js = handle.read()
        for token in (
            'function hashMode()',
            "hash === '#deliverables'",
            "^#sec-(\\d+)$",
            "'#sec-' + sectionId",
            'function syncUrl(reportId, sectionId, opts)',
            'function ensureOutputLoaded()',
            'rwTabOutput',
            'rwPanelOutput',
            "setActiveTab('output', false)",
            "window.addEventListener('hashchange'",
        ):
            self.assertIn(token, js, '工作区 JS 缺少深链契约：%s' % token)
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write'):
            self.assertNotIn(forbidden, js, '禁止使用 HTML 字符串拼接：%s' % forbidden)

    # ---- 页面路由可到达性 ----

    def test_owner_can_open_report_workspace_for_deliverables_deeplink(self):
        info = self._new_report_and_leaf()
        self._login_owner()
        resp = self.client.get('/project/%d/report/%d' % (
            self.project_id, info['report_id']))
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        html = resp.get_data(as_text=True)
        for token in (
            'id="rwTabOutput"',
            'id="rwPanelOutput"',
            'id="rwDeliverables"',
            'id="rwFollowups"',
            'js/report_workspace.js',
        ):
            self.assertIn(token, html)


if __name__ == '__main__':
    unittest.main()

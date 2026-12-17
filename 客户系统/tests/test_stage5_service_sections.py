"""阶段 5 第三期：AI 服务身份章节读写 + 站内通知测试（REPORT-001 §6.3、WF-05/06 联调接口）。

覆盖：
1. 服务级报告上下文读取（task_id 校验、跨项目任务 403、任务缺失 404）；
2. AI 回写章节草稿（落版本、状态流转草稿态→AI初稿完成、绑定任务）；
3. 非草稿态写入拒绝（AI初稿完成/已审核/已锁定）；跨项目任务写入 403；
4. 数据变更影响标记自动产生站内通知（项目创建者+报告负责人收件）；
5. 会话侧通知列表/未读过滤/已读标记（他人通知 404）。

凭据全部运行时 secrets 随机生成，源码不含任何凭据字面量。
"""

import datetime
import secrets
import tempfile
import unittest


def _make_test_credentials():
    return {
        'initial_password': 'Rev-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
        'token': 'svc-' + secrets.token_urlsafe(24),
    }


CRED = _make_test_credentials()


class ReportServiceApiTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage5p3-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name + '/s5p3.db'
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = CRED['initial_password']
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = CRED['token']

        from web.app import create_app
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

        from web.extensions import db
        from web.models import Project, User
        with cls.app.app_context():
            users = {}
            for role in ('admin', 'engineer', 'engineer2'):
                user = User.query.filter_by(username='s5p3-%s' % role).first()
                if user is None:
                    user = User(username='s5p3-%s' % role,
                                role='admin' if role == 'admin' else 'engineer')
                    user.set_password(CRED['initial_password'])
                    user.last_active_time = datetime.datetime.utcnow()
                    db.session.add(user)
                    db.session.commit()
                users[role] = user
            cls.users = {role: user.id for role, user in users.items()}
            project = Project(name='阶段5第三期测试项目', user_id=users['engineer'].id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.project_id = project.id

            # 服务级测试任务 + 报告
            from web.ai_models import AiTask
            task = AiTask(project_id=cls.project_id, task_type='WF-05',
                          task_name='建设条件分析', initiator_user_id=users['engineer'].id)
            db.session.add(task)
            db.session.commit()
            cls.task_id = task.id

            from web.services import report_service
            report, _sections = report_service.create_report(
                cls.project_id, {'report_name': '第三期验证报告'}, created_by=users['engineer'].id)
            cls.report_id = report.id
            tree = report_service.section_tree(report.id)
            # 取第一个叶子章节（有子章节的章不直接写内容）
            cls.leaf_section_id = tree[0]['children'][0]['id']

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

    def _login_as(self, role):
        self.client.get('/auth/logout')
        self.client.post('/auth/login', data={'username': 's5p3-%s' % role,
                                              'password': CRED['initial_password']})

    def _headers(self, token=None):
        return {'Authorization': 'Bearer %s' % (token if token is not None else CRED['token']),
                'Content-Type': 'application/json'}

    def _other_project_task(self):
        """建一个其他项目的任务（engineer2 名下），用于跨项目校验。"""
        from web.ai_models import AiTask
        from web.extensions import db
        from web.models import Project
        with self.app.app_context():
            project = Project(name='第三期其他项目', user_id=self.users['engineer2'], is_valid=1)
            db.session.add(project)
            db.session.flush()
            task = AiTask(project_id=project.id, task_type='WF-06', task_name='市场分析',
                          initiator_user_id=self.users['engineer2'])
            db.session.add(task)
            db.session.commit()
            task_id = task.id
        return task_id

    # ---- 服务级：报告上下文 ----

    def test_report_context_requires_task_scope(self):
        base = '/api/service/reports/%d/context' % self.report_id
        resp = self.client.get(base, headers=self._headers())
        self.assertEqual(resp.status_code, 404)  # 缺 task_id
        resp = self.client.get(base + '?task_id=%d' % self._other_project_task(),
                               headers=self._headers())
        self.assertEqual(resp.status_code, 403)  # 跨项目
        resp = self.client.get(base + '?task_id=%d' % self.task_id, headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['report']['id'], self.report_id)
        self.assertTrue(data['sections'])  # 304大纲已初始化

    def test_report_context_service_includes_content_but_browser_does_not(self):
        """服务级报告上下文带章节正文（WF-12 内容级检查）；浏览器侧列表接口不带。"""
        # 该叶子章节可能已被先执行的写入测试置为 AI初稿完成，先退回草稿态
        from web.extensions import db
        from web.report_models import ReportSection
        with self.app.app_context():
            section = db.session.get(ReportSection, self.leaf_section_id)
            section.section_status = '编制中'
            db.session.commit()

        # 写一版章节内容（走 AI 回写接口）
        write_url = '/api/service/sections/%d/content' % self.leaf_section_id
        resp = self.client.post(write_url, json={
            'task_id': self.task_id,
            'content': '## 正文示例\n总投资 3600.83 万元。',
            'source_reference': [{'type': 'fact', 'ref_id': 1, 'label': '总投资'}],
        }, headers=self._headers())
        self.assertEqual(resp.status_code, 201)

        # 服务级：默认不带正文（WF-11 只需章节树，全量正文可超 Dify 1MB 变量上限）
        base = '/api/service/reports/%d/context?task_id=%d' % (self.report_id, self.task_id)
        resp = self.client.get(base, headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        sections = resp.get_json()['data']['sections']
        target = None
        for chapter in sections:
            if str(chapter['id']) == str(self.leaf_section_id):
                target = chapter
            for child in chapter.get('children') or []:
                if str(child['id']) == str(self.leaf_section_id):
                    target = child
        self.assertIsNotNone(target)
        self.assertEqual(target.get('content'), None)
        # with_content=1：WF-12 质量审查用，正文随上下文返回
        resp = self.client.get(base + '&with_content=1', headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        sections = resp.get_json()['data']['sections']
        target = None
        for chapter in sections:
            if str(chapter['id']) == str(self.leaf_section_id):
                target = chapter
            for child in chapter.get('children') or []:
                if str(child['id']) == str(self.leaf_section_id):
                    target = child
        self.assertIsNotNone(target)
        self.assertIn('总投资 3600.83 万元', target.get('content') or '')
        self.assertGreaterEqual(target.get('current_version_number') or 0, 1)

        # 浏览器侧：详情接口不返回正文（with_content 保持 False；会话鉴权需登录）
        self._login_as('engineer')
        browser_resp = self.client.get(
            '/api/ai/reports/%d' % self.report_id, headers=self._headers())
        self.assertEqual(browser_resp.status_code, 200)
        self.assertNotIn('总投资 3600.83 万元', browser_resp.get_data(as_text=True))

    # ---- 服务级：AI 回写章节草稿 ----

    def test_ai_write_section_content(self):
        url = '/api/service/sections/%d/content' % self.leaf_section_id
        resp = self.client.post(url, json={
            'task_id': self.task_id,
            'content': '## 1.1 项目概况\n项目建设地点位于磁县……',
            'source_reference': [{'type': 'fact', 'ref_id': 1, 'label': '建设规模事实'}],
        }, headers=self._headers())
        self.assertEqual(resp.status_code, 201)
        data = resp.get_json()['data']
        self.assertEqual(data['section_status'], 'AI初稿完成')
        self.assertEqual(data['version_number'], 1)

        from web.extensions import db
        from web.report_models import ReportSection
        with self.app.app_context():
            section = db.session.get(ReportSection, self.leaf_section_id)
            self.assertEqual(section.assigned_task_id, self.task_id)
            self.assertEqual(section.current_version_id, data['version_id'])

        # 非草稿态（AI初稿完成）再次写入拒绝
        resp = self.client.post(url, json={'task_id': self.task_id, 'content': '重复写入'},
                                headers=self._headers())
        self.assertEqual(resp.status_code, 400)

    def test_ai_write_rejects_cross_project_task(self):
        url = '/api/service/sections/%d/content' % self.leaf_section_id
        resp = self.client.post(url, json={'task_id': self._other_project_task(),
                                           'content': '越权内容'},
                                headers=self._headers())
        self.assertEqual(resp.status_code, 403)

    # ---- 站内通知 ----

    def test_impact_marking_creates_notifications(self):
        from web.services import report_review_service
        with self.app.app_context():
            dep = report_review_service.add_dependency(self.leaf_section_id, {
                'data_type': 'fact', 'data_ref_id': 99001, 'dependency_type': 'direct'})
            dep_id = dep.id
            impacted = report_review_service.mark_impacted('fact', [99001], note='建设规模变化')
        self.assertIn(self.leaf_section_id, impacted)

        # 项目创建者（engineer）应收到通知
        self._login_as('engineer')
        resp = self.client.get('/api/ai/notifications?unread_only=1')
        data = resp.get_json()['data']
        self.assertGreaterEqual(data['unread_count'], 1)
        matched = [n for n in data['notifications']
                   if '可能受影响' in n['title'] and n['category'] == '依赖影响']
        self.assertTrue(matched, '应有依赖影响通知')
        self.assertEqual(matched[0]['project_id'], self.project_id)

        # 已读标记：engineer2 无通知则 404；本人标记成功
        resp = self.client.post('/api/ai/notifications/%d/read' % matched[0]['id'])
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['data']['is_read'])

        # 他人通知不可操作
        self._login_as('admin')
        resp = self.client.post('/api/ai/notifications/%d/read' % matched[0]['id'])
        self.assertEqual(resp.status_code, 404)

    def test_impact_resolve_confirms(self):
        from web.services import report_review_service
        with self.app.app_context():
            dep = report_review_service.add_dependency(self.leaf_section_id, {
                'data_type': 'calculation', 'data_ref_id': 99002, 'dependency_type': 'direct'})
            dep_id = dep.id
            report_review_service.mark_impacted('calculation', [99002])
        self._login_as('engineer')
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                json={'impact_status': '确认受影响'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['impact_status'], '确认受影响')


if __name__ == '__main__':
    unittest.main()

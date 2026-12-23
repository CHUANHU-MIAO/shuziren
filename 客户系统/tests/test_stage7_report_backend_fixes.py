"""阶段 7 报告后端小修回归测试。

覆盖四项修复：
1. WF-12 构建脚本的 http_report 读取报告上下文带 with_content=1（正文级质量检查所需），
   其它工作流（尤其 WF-11）的 URL 保持原样；
2. build_task_context 章节兜底：assigned_task_id 反查不到时读取任务 input_payload
   （JSON 字符串或已解析字典）的 section_id，仅同项目章节有效；跨项目/不存在/无
   section_id/非法 JSON 时保持不注入；
3. 人工审核仅允许章节当前版本：旧版本审核被拒（409）且不改变章节/版本/审核记录状态；
4. 影响标记通知的 link_ref 直达报告工作区章节 #sec-<section_id>；
   跟进通知的 link_ref 直达报告工作区成果面板 #deliverables。

凭据全部运行时 secrets 随机生成；临时目录与合成数据，不触碰生产库、不访问外网。
"""

import datetime
import importlib.util
import json
import os
import secrets
import tempfile
import types
import unittest
import uuid


def _make_test_credentials():
    return {
        'initial_password': 'S7bk-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
    }


CRED = _make_test_credentials()


def _load_build_script():
    path = os.path.abspath(os.path.join(
        os.path.dirname(__file__), '..', 'scripts', 'build_stage5_dify_workflows.py'))
    spec = importlib.util.spec_from_file_location('build_stage5_dify_workflows_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Stage7Wf12GraphTest(unittest.TestCase):
    """WF-12 构建图 URL 断言（只读构建函数，不登录控制台、不发布）。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_build_script()

    def test_wf12_report_context_requests_content(self):
        nodes, edges = self.mod.BUILDERS['wf-12']('wf-12')
        http_nodes = [n for n in nodes if n['data'].get('type') == 'http-request']
        report_node = next(n for n in http_nodes if n['id'] == 'http_report')
        url = report_node['data']['url']
        self.assertTrue(url.startswith(
            '{{#env.biz_base_url#}}/api/service/reports/{{#start.report_id#}}/context?'))
        self.assertIn('task_id={{#start.task_id#}}', url)
        self.assertTrue(url.endswith('&with_content=1'), url)
        self.assertEqual(url.count('with_content'), 1)
        self.assertEqual(url.count('?'), 1)
        self.assertEqual(url.count('&'), 1)
        # 仅读取报告上下文这一个节点带 with_content，其余节点不受影响
        self.assertEqual(
            [n['id'] for n in http_nodes
             if 'with_content' in (n['data'].get('url') or '')],
            ['http_report'])
        # 图连接保持完整：code_ctx → http_report → code_report
        self.assertIn(('code_ctx', 'http_report'),
                      {(e['source'], e['target']) for e in edges})
        self.assertIn(('http_report', 'code_report'),
                      {(e['source'], e['target']) for e in edges})

    def test_other_workflows_do_not_request_content(self):
        # WF-11 保持原 URL（生成链路无需正文，避免上下文膨胀）
        wf11_nodes, _ = self.mod.BUILDERS['wf-11']('wf-11')
        wf11_report = next(n for n in wf11_nodes if n['id'] == 'http_report')
        self.assertEqual(
            wf11_report['data']['url'],
            '{{#env.biz_base_url#}}/api/service/reports/{{#start.report_id#}}/context'
            '?task_id={{#start.task_id#}}')
        # 其余工作流（内容分析/测算辅助）均不得带 with_content
        for key in ('wf-04', 'wf-05', 'wf-06', 'wf-07', 'wf-08', 'wf-09', 'wf-11'):
            nodes, _ = self.mod.BUILDERS[key](key)
            for node in nodes:
                self.assertNotIn('with_content',
                                 str(node['data'].get('url') or ''), key)


class Stage7ReportBackendFixesTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-backend-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'FOLLOWUP_SCHEDULER_ENABLED',
            'AI_SERVICE_TOKEN',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = ('sqlite:///' + cls._tempdir.name + '/s7backend.db')
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = CRED['initial_password']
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
            owner = User(username='s7-owner', role='engineer', last_active_time=now)
            owner.set_password(CRED['initial_password'])
            other = User(username='s7-other', role='engineer', last_active_time=now)
            other.set_password(CRED['initial_password'])
            db.session.add_all([owner, other])
            db.session.flush()
            p1 = Project(name='阶段7报告后端修复项目一', user_id=owner.id, is_valid=1)
            p2 = Project(name='阶段7报告后端修复项目二', user_id=owner.id, is_valid=1)
            db.session.add_all([p1, p2])
            db.session.commit()
            cls.owner_id = owner.id
            cls.project_id = p1.id
            cls.other_project_id = p2.id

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

    # ---- 通用助手 ----

    def _login_owner(self):
        self.client.get('/auth/logout')
        self.client.post('/auth/login', data={'username': 's7-owner',
                                              'password': CRED['initial_password']})

    def _new_report_and_leaf(self, project_id=None, name=None):
        from web.services import report_service
        project_id = project_id or self.project_id
        name = name or ('阶段7后端报告-' + uuid.uuid4().hex[:8])
        with self.app.app_context():
            report, _ = report_service.create_report(
                project_id, {'report_name': name}, created_by=self.owner_id)
            tree = report_service.section_tree(report.id)
            chapter = tree[0]
            leaf = chapter['children'][0]
            return {
                'report_id': report.id,
                'leaf_id': leaf['id'],
                'section_code': leaf['section_code'],
                'section_title': leaf['section_title'],
                'parent_title': chapter['section_title'],
            }

    def _create_task(self, project_id, payload, task_name='阶段7章节任务'):
        from web.services.ai_task_service import create_task
        with self.app.app_context():
            return create_task(
                project_id=project_id,
                initiator_user_id=self.owner_id,
                task_type='报告章节编制',
                task_name=task_name,
                workflow_code='wf-11',
                input_payload=payload).id

    def _context(self, task):
        from web.services.service_auth import build_task_context
        with self.app.app_context():
            return build_task_context(task)

    def _context_of_task(self, task_id):
        from web.ai_models import AiTask
        from web.services.service_auth import build_task_context
        with self.app.app_context():
            task = AiTask.query.get(task_id)
            return build_task_context(task)

    def _fake_task(self, task_id, input_payload):
        """按真实任务字段构造轻量任务对象，用于覆盖已解析 dict / 非法 JSON 等输入形态。"""
        from web.ai_models import AiTask
        with self.app.app_context():
            real = AiTask.query.get(task_id)
            return types.SimpleNamespace(
                id=real.id, project_id=real.project_id,
                initiator_user_id=real.initiator_user_id,
                task_type=real.task_type, task_name=real.task_name,
                workflow_code=real.workflow_code, status=real.status,
                input_payload=input_payload)

    # ---- 2. build_task_context 章节兜底 ----

    def test_context_section_fallback_from_input_payload(self):
        info = self._new_report_and_leaf()
        task_id = self._create_task(self.project_id, {
            'query': '按章节体例编制', 'section_id': info['leaf_id']})
        # 前置：未通过 assigned_task_id 绑定（走兜底路径）
        from web.ai_models import AiTask
        from web.report_models import ReportSection
        from web.extensions import db
        with self.app.app_context():
            task = AiTask.query.get(task_id)
            self.assertIsInstance(task.input_payload, str)
            self.assertEqual(json.loads(task.input_payload)['section_id'], info['leaf_id'])
            self.assertEqual(
                ReportSection.query.filter_by(assigned_task_id=task_id).count(), 0)

        data = self._context_of_task(task_id)
        self.assertEqual(data['section'], {
            'section_id': info['leaf_id'],
            'section_code': info['section_code'],
            'section_title': info['section_title'],
            'parent_section_title': info['parent_title'],
        })

        # 已解析字典形态（input_payload 直接为 dict）同样兜底成功
        fake = self._fake_task(task_id, {'section_id': info['leaf_id']})
        data = self._context(fake)
        self.assertEqual(data['section']['section_id'], info['leaf_id'])
        self.assertEqual(data['section']['section_title'], info['section_title'])

        # 数字字符串 section_id 也按同项目兜底
        fake = self._fake_task(task_id, {'section_id': str(info['leaf_id'])})
        self.assertEqual(self._context(fake)['section']['section_id'], info['leaf_id'])

        # 同项目但已通过 assigned_task_id 绑定其它章节时，优先现有路径
        info2 = self._new_report_and_leaf()
        with self.app.app_context():
            section2 = db.session.get(ReportSection, info2['leaf_id'])
            section2.assigned_task_id = task_id
            db.session.commit()
        data = self._context_of_task(task_id)
        self.assertEqual(data['section']['section_id'], info2['leaf_id'])
        with self.app.app_context():
            section2 = db.session.get(ReportSection, info2['leaf_id'])
            section2.assigned_task_id = None
            db.session.commit()

    def test_context_section_fallback_rejects_cross_project_and_invalid(self):
        info = self._new_report_and_leaf()
        other = self._new_report_and_leaf(project_id=self.other_project_id)

        # 1) 跨项目章节：任务属于项目一，input_payload 指向项目二章节 → 不注入
        cross_id = self._create_task(self.project_id, {
            'query': '跨项目探测', 'section_id': other['leaf_id']})
        self.assertIsNone(self._context_of_task(cross_id)['section'])

        # 2) 无 section_id：保持原行为（不注入）
        plain_id = self._create_task(self.project_id, {'query': '普通分析'})
        self.assertIsNone(self._context_of_task(plain_id)['section'])

        # 3) section_id 指向不存在的章节 → 不注入
        missing_id = self._create_task(self.project_id, {'section_id': 99999999})
        self.assertIsNone(self._context_of_task(missing_id)['section'])

        # 4) input_payload 为非法 JSON / 非对象 / 非法 section_id 值 → 不注入
        for payload in ('{not-json', '', '[1, 2]', 'null'):
            self.assertIsNone(self._context(self._fake_task(plain_id, payload))['section'])
        for bad in (None, True, 'abc', {'nested': 1}, 0, -1):
            self.assertIsNone(
                self._context(self._fake_task(plain_id, {'section_id': bad}))['section'])

        # 任务自身项目仍按任务归属返回，不受跨项目兜底影响
        data = self._context_of_task(cross_id)
        self.assertEqual(data['project_id'], self.project_id)
        self.assertEqual(data['authorized_scope']['project_ids'], [self.project_id])
        self.assertIsNone(data['section'])

    # ---- 3. 审核仅允许当前版本 ----

    def _make_section_with_two_versions(self):
        self._login_owner()
        name = '审核版本报告-' + uuid.uuid4().hex[:8]
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': name})
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        report_id = resp.get_json()['data']['id']
        sections = self.client.get('/api/ai/reports/%d' % report_id).get_json()['data']['sections']
        section_id = sections[0]['children'][0]['id']
        self.assertEqual(self.client.post(
            '/api/ai/sections/%d/status' % section_id,
            json={'section_status': '编制中'}).status_code, 200)
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': '第一版内容'})
        self.assertEqual(resp.status_code, 201)
        version1 = resp.get_json()['data']['id']
        self.assertEqual(self.client.post(
            '/api/ai/sections/%d/status' % section_id,
            json={'section_status': '待人工审核'}).status_code, 200)
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': '第二版内容（当前版本）'})
        self.assertEqual(resp.status_code, 201)
        version2 = resp.get_json()['data']['id']
        return section_id, version1, version2

    def test_review_only_current_version(self):
        from web.extensions import db
        from web.report_models import AiReviewRecord, ReportSection, ReportSectionVersion
        section_id, version1, version2 = self._make_section_with_two_versions()
        with self.app.app_context():
            section = db.session.get(ReportSection, section_id)
            self.assertEqual(section.current_version_id, version2)

        # 审核旧版本 → 409，且章节/版本/审核记录均不改变
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                % (section_id, version1),
                                json={'review_result': '通过', 'review_comment': '旧版本审核'})
        self.assertEqual(resp.status_code, 409, resp.get_data(as_text=True))
        self.assertIn('当前版本', resp.get_json()['error'])
        with self.app.app_context():
            db.session.expire_all()
            section = db.session.get(ReportSection, section_id)
            v1 = db.session.get(ReportSectionVersion, version1)
            v2 = db.session.get(ReportSectionVersion, version2)
            self.assertEqual(section.section_status, '待人工审核')
            self.assertEqual(section.current_version_id, version2)
            self.assertEqual(v1.review_status, '未审核')
            self.assertEqual(v2.review_status, '未审核')
            self.assertEqual(
                AiReviewRecord.query.filter_by(section_version_id=version1).count(), 0)
            self.assertEqual(
                AiReviewRecord.query.filter_by(section_version_id=version2).count(), 0)

        # 当前版本仍可正常审核
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                % (section_id, version2),
                                json={'review_result': '通过', 'review_comment': '当前版本通过'})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '已审核')
        with self.app.app_context():
            db.session.expire_all()
            section = db.session.get(ReportSection, section_id)
            v1 = db.session.get(ReportSectionVersion, version1)
            v2 = db.session.get(ReportSectionVersion, version2)
            self.assertEqual(section.section_status, '已审核')
            self.assertEqual(v1.review_status, '未审核')
            self.assertEqual(v2.review_status, '通过')
            self.assertEqual(
                AiReviewRecord.query.filter_by(section_version_id=version2).count(), 1)

        # 当前版本通过后，旧版本仍不可审核（不得回写已审核章节状态）
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                % (section_id, version1),
                                json={'review_result': '退回修改'})
        self.assertEqual(resp.status_code, 409)
        with self.app.app_context():
            db.session.expire_all()
            self.assertEqual(
                db.session.get(ReportSection, section_id).section_status, '已审核')

    # ---- 4. 通知 link_ref ----

    def test_impact_notification_link_ref(self):
        info = self._new_report_and_leaf()
        from web.services import report_review_service
        from web.extensions import db
        from web.notification_models import Notification
        fact_ref = 880001
        with self.app.app_context():
            report_review_service.add_dependency(info['leaf_id'], {
                'data_type': 'fact', 'data_ref_id': fact_ref, 'dependency_type': 'direct'})
            before_id = db.session.query(db.func.max(Notification.id)).scalar() or 0
            impacted = report_review_service.mark_impacted(
                'fact', [fact_ref], note='阶段7通知链接测试')
            self.assertIn(info['leaf_id'], impacted)
            rows = Notification.query.filter(
                Notification.id > before_id,
                Notification.project_id == self.project_id).all()
            self.assertTrue(rows, '影响标记应生成站内通知')
            expected_link = '/project/%d/report/%d#sec-%d' % (
                self.project_id, info['report_id'], info['leaf_id'])
            for row in rows:
                self.assertEqual(row.link_ref, expected_link)
                self.assertNotIn('/projects/', row.link_ref or '')
                self.assertNotIn('/project/detail/', row.link_ref or '')

    def test_followup_notifications_link_ref(self):
        from web.extensions import db
        from web.notification_models import Notification
        self._login_owner()
        name = '跟进链接报告-' + uuid.uuid4().hex[:8]
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': name})
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        report_id = resp.get_json()['data']['id']
        expected_link = '/project/%d/report/%d#deliverables' % (self.project_id, report_id)
        with self.app.app_context():
            before_id = db.session.query(db.func.max(Notification.id)).scalar() or 0
        for status in ('编制中', '审核中', '待确认', '已完成'):
            resp = self.client.patch('/api/ai/reports/%d/status' % report_id,
                                     json={'report_status': status})
            self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        followups = self.client.get('/api/ai/reports/%d/followups' % report_id).get_json()['data']
        self.assertEqual(len(followups), 1)
        followup_id = followups[0]['id']
        with self.app.app_context():
            rows = Notification.query.filter(
                Notification.id > before_id,
                Notification.project_id == self.project_id).all()
            scheduled = [row for row in rows if '跟进' in row.title]
            self.assertTrue(scheduled, '报告完成应生成跟进调度通知')
            for row in rows:
                self.assertEqual(row.link_ref, expected_link)
                self.assertNotIn('/projects/', row.link_ref or '')
                self.assertNotIn('/project/detail/', row.link_ref or '')
            before_exec_id = db.session.query(db.func.max(Notification.id)).scalar() or 0

        # 执行跟进 → 完成通知同样使用新链接
        resp = self.client.post('/api/ai/followups/%d/execute' % followup_id)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        with self.app.app_context():
            rows = Notification.query.filter(
                Notification.id > before_exec_id,
                Notification.project_id == self.project_id).all()
            done = [row for row in rows if '跟进完成' in row.title]
            self.assertTrue(done, '跟进执行应生成完成通知')
            for row in rows:
                self.assertEqual(row.link_ref, expected_link)
                self.assertNotIn('/projects/', row.link_ref or '')
                self.assertNotIn('/project/detail/', row.link_ref or '')


if __name__ == '__main__':
    unittest.main()

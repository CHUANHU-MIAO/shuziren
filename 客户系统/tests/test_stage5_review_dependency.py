"""阶段 5 C5-3：章节人工审核与数据依赖索引测试（DATA-001 §3.10、REPORT-001 §6）。

覆盖：
1. 审核三种结果的状态流转（通过→已审核、退回修改→退回修改、需补资料→待资料）；
2. 审核记录保留历史（多次审核不覆盖）；非法状态审核拒绝；
3. 三类依赖登记（重复登记拒绝、类型校验）；
4. 数据变更影响标记（可能受影响、受影响章节列表、不自动改章节状态）；
5. 影响人工确认（确认受影响/排除/待重新计算）；权限（访客403、其他项目负责人403）。
"""

import datetime
import secrets
import tempfile
import unittest


def _make_test_credentials():
    return {
        'initial_password': 'Rev-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
    }


CRED = _make_test_credentials()


class ReportReviewDependencyTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage5-review-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name + '/review.db'
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = CRED['initial_password']
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = None

        from web.app import create_app
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

        from web.extensions import db
        from web.models import Project, User
        with cls.app.app_context():
            users = {}
            for role in ('admin', 'engineer', 'engineer2', 'visitor'):
                user = User.query.filter_by(username='rev-%s' % role).first()
                if user is None:
                    user = User(username='rev-%s' % role,
                                role='visitor' if role == 'visitor' else 'engineer' if role.startswith('engineer') else 'admin')
                    user.set_password(CRED['initial_password'])
                    user.last_active_time = datetime.datetime.utcnow()
                    db.session.add(user)
                    db.session.commit()
                users[role] = user
            project = Project(name='阶段5 审核依赖测试项目', user_id=users['engineer'].id, is_valid=1)
            db.session.add(project)
            db.session.commit()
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

    def _login_as(self, role):
        self.client.get('/auth/logout')
        self.client.post('/auth/login', data={'username': 'rev-%s' % role,
                                              'password': CRED['initial_password']})

    def _make_section_in_review(self, report_name):
        """创建报告并落一个版本、推进章节到待人工审核，返回 (section_id, version_id)。"""
        self._login_as('engineer')
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': report_name, 'template_type': 'government'})
        report_id = resp.get_json()['data']['id']
        sections = self.client.get('/api/ai/reports/%d' % report_id).get_json()['data']['sections']
        section_id = sections[0]['children'][0]['id']
        self.client.post('/api/ai/sections/%d/status' % section_id,
                         json={'section_status': '编制中'})
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': '待审核内容'})
        version_id = resp.get_json()['data']['id']
        self.client.post('/api/ai/sections/%d/status' % section_id,
                         json={'section_status': '待人工审核'})
        return section_id, version_id

    # ---- 审核 ----

    def test_review_approve_and_history(self):
        section_id, version_id = self._make_section_in_review('审核通过报告')
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review' % (section_id, version_id),
                                json={'review_result': '通过', 'review_comment': '内容完整'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '已审核')

        # 退回已审核章节重新审核 → 通过后再次审核（已审核允许再次审核）
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review' % (section_id, version_id),
                                json={'review_result': '退回修改', 'review_comment': '数据有更新'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '退回修改')

        # 审核历史两条都保留
        from web.report_models import AiReviewRecord
        with self.app.app_context():
            count = AiReviewRecord.query.filter_by(section_version_id=version_id).count()
        self.assertEqual(count, 2)

    def test_review_rejects_wrong_state_and_result(self):
        self._login_as('engineer')
        # 创建"编制中"章节（人工保存不自动流转状态），有效版本但状态不允许审核
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': '非法审核报告'})
        report_id = resp.get_json()['data']['id']
        sections = self.client.get('/api/ai/reports/%d' % report_id).get_json()['data']['sections']
        section_id = sections[0]['children'][0]['id']
        self.client.post('/api/ai/sections/%d/status' % section_id, json={'section_status': '编制中'})
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': '内容'})
        version_id = resp.get_json()['data']['id']
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review' % (section_id, version_id),
                                json={'review_result': '通过'})
        self.assertEqual(resp.status_code, 400)  # 编制中状态不允许审核

    # ---- 依赖索引 ----

    def test_dependency_registration_and_impact(self):
        section_id, _ = self._make_section_in_review('依赖索引报告')
        self._login_as('engineer')

        # 登记 fact 依赖
        resp = self.client.post('/api/ai/sections/%d/dependencies' % section_id,
                                json={'data_type': 'fact', 'data_ref_id': 101})
        self.assertEqual(resp.status_code, 201)
        dep_id = resp.get_json()['data']['id']

        # 重复登记拒绝
        resp = self.client.post('/api/ai/sections/%d/dependencies' % section_id,
                                json={'data_type': 'fact', 'data_ref_id': 101})
        self.assertEqual(resp.status_code, 400)

        # 未知类型拒绝
        resp = self.client.post('/api/ai/sections/%d/dependencies' % section_id,
                                json={'data_type': 'unknown', 'data_ref_id': 1})
        self.assertEqual(resp.status_code, 400)

        # calculation 与 file 依赖（另一个章节）
        from web.services import report_review_service
        with self.app.app_context():
            dep_c = report_review_service.add_dependency(section_id, {
                'data_type': 'calculation', 'data_ref_id': 202, 'dependency_type': 'direct'})
            dep_f = report_review_service.add_dependency(section_id, {
                'data_type': 'file', 'data_ref_id': 303, 'dependency_type': 'indirect'})
            dep_c_id, dep_f_id = dep_c.id, dep_f.id

        # 数据变更：标记可能受影响，不自动改章节状态
        with self.app.app_context():
            impacted = report_review_service.mark_impacted('fact', [101], note='建设规模事实更新')
        self.assertIn(section_id, impacted)
        rows = self.client.get('/api/ai/sections/%d/dependencies' % section_id).get_json()['data']
        status_map = {row['id']: row['impact_status'] for row in rows}
        self.assertEqual(status_map[dep_id], '可能受影响')
        self.assertEqual(status_map[dep_c_id], '无影响')

        # 计算记录变化 → calculation 依赖标记
        with self.app.app_context():
            report_review_service.mark_impacted('calculation', [202])
        rows = self.client.get('/api/ai/sections/%d/dependencies' % section_id).get_json()['data']
        status_map = {row['id']: row['impact_status'] for row in rows}
        self.assertEqual(status_map[dep_c_id], '可能受影响')

        # 人工确认：确认受影响 → 已重新审核
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                json={'impact_status': '待重新编制', 'impact_note': '需重写1.1'})
        self.assertEqual(resp.get_json()['data']['impact_status'], '待重新编制')
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                json={'impact_status': '已重新审核'})
        self.assertEqual(resp.get_json()['data']['impact_status'], '已重新审核')

        # 排除：file 依赖标记后人工排除
        with self.app.app_context():
            report_review_service.mark_impacted('file', [303])
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_f_id,
                                json={'impact_status': '无影响', 'impact_note': '文件变更不影响本章'})
        self.assertEqual(resp.get_json()['data']['impact_status'], '无影响')

    def test_dependency_permissions(self):
        section_id, _ = self._make_section_in_review('依赖权限报告')
        self._login_as('visitor')
        self.assertEqual(self.client.post('/api/ai/sections/%d/dependencies' % section_id,
                                          json={'data_type': 'fact', 'data_ref_id': 1}).status_code, 403)
        # 其他项目负责人（非创建者）也不能改依赖
        self._login_as('engineer2')
        from web.services import report_review_service
        with self.app.app_context():
            dep = report_review_service.add_dependency(section_id, {
                'data_type': 'fact', 'data_ref_id': 999})
            dep_id = dep.id
        self.assertEqual(self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                          json={'impact_status': '确认受影响'}).status_code, 403)


if __name__ == '__main__':
    unittest.main()

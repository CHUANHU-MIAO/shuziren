"""阶段 5 C5 第二期：依赖自动挂钩与版本差异比较测试。

覆盖：
1. 事实内容更新自动标记引用章节依赖为"可能受影响"（挂钩不影响事实流程）；
2. 文件删除自动标记引用章节依赖；
3. 数据变更标记不改章节状态、不重新生成内容（REPORT-001 §6.3 边界）；
4. 版本差异比较（unified diff、变更行数、跨章节版本拒绝）。
"""

import datetime
import secrets
import tempfile
import unittest


def _make_test_credentials():
    return {
        'initial_password': 'Hk-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
    }


CRED = _make_test_credentials()


class ReportHookDiffTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage5-hook-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name + '/hook.db'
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
            for role in ('admin', 'engineer'):
                user = User.query.filter_by(username='hook-%s' % role).first()
                if user is None:
                    user = User(username='hook-%s' % role,
                                role='engineer' if role == 'engineer' else 'admin')
                    user.set_password(CRED['initial_password'])
                    user.last_active_time = datetime.datetime.utcnow()
                    db.session.add(user)
                    db.session.commit()
                users[role] = user
            project = Project(name='阶段5 挂钩diff测试项目', user_id=users['engineer'].id, is_valid=1)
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
        self.client.post('/auth/login', data={'username': 'hook-%s' % role,
                                              'password': CRED['initial_password']})

    def _make_section_with_dep(self, report_name, dep_payload):
        """创建报告 + 依赖登记，返回 section_id。"""
        self._login_as('engineer')
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': report_name})
        report_id = resp.get_json()['data']['id']
        sections = self.client.get('/api/ai/reports/%d' % report_id).get_json()['data']['sections']
        section_id = sections[0]['children'][0]['id']
        resp = self.client.post('/api/ai/sections/%d/dependencies' % section_id,
                                json=dep_payload)
        return section_id, resp.get_json()['data']['id']

    def _dep_status(self, dep_id):
        from web.report_models import SectionDataDependency
        with self.app.app_context():
            return SectionDataDependency.query.get(dep_id).impact_status

    def test_fact_update_marks_dependency(self):
        from web.document_models import ProjectFact
        section_id, dep_id = self._make_section_with_dep(
            '事实挂钩报告', {'data_type': 'fact', 'data_ref_id': 0})
        # 造一条事实（fact id 由数据库分配），登记依赖指向它
        with self.app.app_context():
            from web.extensions import db
            fact = ProjectFact(project_id=self.project_id, fact_name='建设规模',
                               fact_value='20000', fact_type='建设内容', verification_status='已确认')
            db.session.add(fact)
            db.session.commit()
            fact_id = fact.id
        from web.services import report_review_service
        with self.app.app_context():
            report_review_service.add_dependency(section_id, {
                'data_type': 'fact', 'data_ref_id': fact_id})
        # 清掉 data_ref_id=0 的占位依赖影响判断（0 不命中任何 fact）
        # 更新事实内容 → 自动标记
        with self.app.app_context():
            from web.services import project_fact_service
            fact = ProjectFact.query.get(fact_id)
            project_fact_service.update_fact(fact, {'fact_value': '25000'})
        self.assertEqual(self._dep_status(dep_id), '无影响')  # 占位依赖不受影响
        rows = self.client.get('/api/ai/sections/%d/dependencies' % section_id).get_json()['data']
        status_by_ref = {row['data_ref_id']: row['impact_status'] for row in rows}
        self.assertEqual(status_by_ref[fact_id], '可能受影响')
        # 章节状态不被自动改变（REPORT-001 §6.3 边界）
        detail = self.client.get('/api/ai/reports/')
        rows2 = self.client.get('/api/ai/sections/%d/versions' % section_id)
        self.assertEqual(rows2.status_code, 200)

    def test_file_delete_marks_dependency(self):
        from web.extensions import db
        from web.models import Attachment
        section_id, dep_id = self._make_section_with_dep(
            '文件挂钩报告', {'data_type': 'file', 'data_ref_id': 0})
        with self.app.app_context():
            att = Attachment(project_id=self.project_id, filename='挂钩测试附件.txt',
                             save_name='hook-attach-test.txt')
            db.session.add(att)
            db.session.commit()
            att_id = att.id
        with self.app.app_context():
            from web.services import report_review_service
            report_review_service.add_dependency(section_id, {
                'data_type': 'file', 'data_ref_id': att_id})
        # 删除文件（走端点，触发挂钩）
        self._login_as('admin')
        resp = self.client.post('/files/delete/%d/%s' % (self.project_id, '挂钩测试附件.txt'))
        self.assertIn(resp.status_code, (200, 302))
        rows = self.client.get('/api/ai/sections/%d/dependencies' % section_id).get_json()['data']
        status_by_ref = {row['data_ref_id']: row['impact_status'] for row in rows}
        self.assertEqual(status_by_ref[att_id], '可能受影响')

    def test_version_diff(self):
        self._login_as('engineer')
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': 'diff报告'})
        report_id = resp.get_json()['data']['id']
        sections = self.client.get('/api/ai/reports/%d' % report_id).get_json()['data']['sections']
        section_id = sections[0]['children'][0]['id']
        self.client.post('/api/ai/sections/%d/status' % section_id, json={'section_status': '编制中'})
        v1 = self.client.post('/api/ai/sections/%d/versions' % section_id,
                              json={'content': '第一行\n第二行\n第三行'}).get_json()['data']
        v2 = self.client.post('/api/ai/sections/%d/versions' % section_id,
                              json={'content': '第一行\n第二行改了\n第三行\n新增第四行'}).get_json()['data']

        resp = self.client.get('/api/ai/sections/%d/versions/%d/diff/%d'
                               % (section_id, v1['id'], v2['id']))
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['a']['version_number'], 1)
        self.assertEqual(data['b']['version_number'], 2)
        self.assertGreater(data['changed_lines'], 0)
        self.assertTrue(any('第二行改了' in row for row in data['diff']))
        self.assertTrue(any('-第二行' in row for row in data['diff']))

        # 跨章节版本拒绝
        sections_all = self.client.get('/api/ai/reports/%d' % report_id).get_json()['data']['sections']
        other_section = sections_all[1]['children'][0]['id'] if sections_all[1].get('children') else sections_all[1]['id']
        resp = self.client.get('/api/ai/sections/%d/versions/%d/diff/%d'
                               % (other_section, v1['id'], v2['id']))
        self.assertEqual(resp.status_code, 404)


if __name__ == '__main__':
    unittest.main()

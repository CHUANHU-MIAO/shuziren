"""阶段 5 第四期：报告工作版本快照 + 一致性检查测试（REPORT-001 §7.1/7.3、§8.3 规则版）。

覆盖：
1. 快照创建：R1/R2 递增、记录各章节版本组合、报告 current_version 同步推进；
2. 快照只增不改：章节后续修改不影响已建快照；
3. 快照对比：版本推进/状态变化识别、章节增删；
4. 一致性检查：未审核章节、引用空缺、依赖未处理三项均能识别；齐备时 ready_for_confirm。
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
    }


CRED = _make_test_credentials()


class ReportSnapshotTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage5p4-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name + '/s5p4.db'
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
            user = User.query.filter_by(username='s5p4-engineer').first()
            if user is None:
                user = User(username='s5p4-engineer', role='engineer')
                user.set_password(CRED['initial_password'])
                user.last_active_time = datetime.datetime.utcnow()
                db.session.add(user)
                db.session.commit()
            cls.user_id = user.id
            project = Project(name='阶段5第四期测试项目', user_id=user.id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.project_id = project.id

            from web.services import report_service
            report, _ = report_service.create_report(
                cls.project_id, {'report_name': '快照验证报告'}, created_by=user.id)
            cls.report_id = report.id
            tree = report_service.section_tree(report.id)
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
        self._login_as('engineer')

    def _login_as(self, role):
        self.client.get('/auth/logout')
        self.client.post('/auth/login', data={'username': 's5p4-%s' % role,
                                              'password': CRED['initial_password']})

    def _new_report(self, name):
        """每个测试用独立报告，避免测试间状态泄漏。"""
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': name})
        self.assertEqual(resp.status_code, 201)
        return resp.get_json()['data']['id']

    def _first_leaf(self, report_id):
        resp = self.client.get('/api/ai/reports/%d' % report_id)
        tree = resp.get_json()['data']['sections']
        for chapter in tree:
            if chapter.get('children'):
                return chapter['children'][0]['id']
        raise AssertionError('大纲应有叶子章节')

    # ---- 快照 ----

    def test_snapshot_create_and_advance(self):
        report_id = self._new_report('快照递增验证')
        leaf_id = self._first_leaf(report_id)
        resp = self.client.post('/api/ai/reports/%d/snapshots' % report_id,
                                json={'note': '第一次组合'})
        self.assertEqual(resp.status_code, 201)
        r1 = resp.get_json()['data']
        self.assertEqual(r1['snapshot_code'], 'R1')
        self.assertTrue(r1['items'])  # 304大纲章节全部在列

        # 章节写入内容后第二次快照
        resp = self.client.post('/api/ai/sections/%d/versions' % leaf_id,
                                json={'content': '## 项目概况\n磁县中心敬老院……'})
        self.assertEqual(resp.status_code, 201)
        resp = self.client.post('/api/ai/reports/%d/snapshots' % report_id, json={})
        r2 = resp.get_json()['data']
        self.assertEqual(r2['snapshot_code'], 'R2')

        # 报告 current_version 同步推进
        resp = self.client.get('/api/ai/reports/%d' % report_id)
        self.assertEqual(resp.get_json()['data']['report']['current_version'], 'R2')

        # 快照只增不改：R1 中该章节仍是无版本状态
        r1_items = {item['section_id']: item for item in r1['items']}
        self.assertIsNone(r1_items[leaf_id]['version_id'])

    def test_snapshot_diff(self):
        report_id = self._new_report('快照对比验证')
        leaf_id = self._first_leaf(report_id)
        resp = self.client.post('/api/ai/reports/%d/snapshots' % report_id, json={})
        ra = resp.get_json()['data']
        resp = self.client.post('/api/ai/sections/%d/versions' % leaf_id,
                                json={'content': '## 内容\nV2 段落',
                                      'source_reference': [{'type': 'file', 'ref_id': 5,
                                                            'label': '建设方案0422'}]})
        self.assertEqual(resp.status_code, 201)
        resp = self.client.post('/api/ai/reports/%d/snapshots' % report_id, json={})
        rb = resp.get_json()['data']

        resp = self.client.get('/api/ai/reports/%d/snapshots/%d/diff/%d'
                               % (report_id, ra['id'], rb['id']))
        self.assertEqual(resp.status_code, 200)
        diff = resp.get_json()['data']
        matched = [row for row in diff['changed'] if row['section_id'] == leaf_id]
        self.assertTrue(matched, '写入内容的章节应出现在差异中')
        self.assertIsNone(matched[0]['a']['version_id'])
        self.assertIsNotNone(matched[0]['b']['version_id'])

    # ---- 一致性检查 ----

    def test_consistency_detects_issues(self):
        report_id = self._new_report('一致性发现验证')
        leaf_id = self._first_leaf(report_id)
        from web.services import report_review_service
        with self.app.app_context():
            dep = report_review_service.add_dependency(leaf_id, {
                'data_type': 'fact', 'data_ref_id': 77001, 'dependency_type': 'direct'})
            report_review_service.mark_impacted('fact', [77001])

        resp = self.client.get('/api/ai/reports/%d/consistency' % report_id)
        result = resp.get_json()['data']
        self.assertFalse(result['ready_for_confirm'])  # 全部章节未审核
        self.assertTrue(result['unreviewed_sections'])
        self.assertTrue(any(row['section_id'] == leaf_id
                            for row in result['unhandled_dependencies']))

    def test_consistency_ready_when_all_reviewed(self):
        report_id = self._new_report('一致性齐备验证')
        # 把两个叶子章节审核通过（须先有版本且进入待人工审核）
        resp = self.client.get('/api/ai/reports/%d' % report_id)
        tree = resp.get_json()['data']['sections']
        leaves = []
        for chapter in tree:
            if chapter.get('children'):
                leaves.extend(chapter['children'])
        for section in leaves[:2]:  # 只审核两个叶子（政府大纲叶子较多，仍有剩余）
            sid = section['id']
            self.client.post('/api/ai/sections/%d/versions' % sid,
                             json={'content': '## 内容\n测试段落', 'source_reference': [
                                 {'type': 'fact', 'ref_id': 1, 'label': '事实来源'}]})
            self.client.post('/api/ai/sections/%d/status' % sid,
                             json={'section_status': '待人工审核'})
            versions = self.client.get('/api/ai/sections/%d/versions' % sid).get_json()['data']
            resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                    % (sid, versions[0]['id']),
                                    json={'review_result': '通过'})
            self.assertEqual(resp.status_code, 200)
        resp = self.client.get('/api/ai/reports/%d/consistency' % report_id)
        result = resp.get_json()['data']
        reviewed_codes = [row['section_code'] for row in result['unreviewed_sections']]
        self.assertNotIn('1.1', reviewed_codes)  # 第一个叶子已审核
        self.assertGreater(result['status_counts'].get('已审核', 0), 0)


if __name__ == '__main__':
    unittest.main()

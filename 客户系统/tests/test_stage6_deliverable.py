"""阶段 6 第一期：正式成果生成与成果保护测试（REPORT-001 §8.3/§9/§10）。

覆盖：
1. 生成前检查：未审核章节 / 已审核章节引用来源空缺 → 409 阻止，problems 结构化返回；
2. 全链路生成：全部章节已审核+有引用 → 正式版 V1.0、自动快照关联、
   Word 文件落盘且可读（标题页含报告名）、§9.6 生成记录完整；
3. 成果保护（§10.3）：正式成果存在后，AI 服务身份回写章节被 409 拒绝；
4. 修订版本：再次生成 → 修订版 V2.0，原版本记录保留（只增不改）；
5. 成果下载：send_file 附件 200，文件为 docx（PK 头）。
凭据全部运行时 secrets 随机生成，源码不含任何凭据字面量。
"""

import datetime
import json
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


class ReportDeliverableTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage6p1-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name + '/s6p1.db'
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
        from web.ai_models import AiTask
        from web.models import Project, User
        with cls.app.app_context():
            user = User.query.filter_by(username='s6p1-engineer').first()
            if user is None:
                user = User(username='s6p1-engineer', role='engineer')
                user.set_password(CRED['initial_password'])
                user.last_active_time = datetime.datetime.utcnow()
                db.session.add(user)
                db.session.commit()
            cls.user_id = user.id
            project = Project(name='阶段6第一期测试项目', user_id=user.id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.project_id = project.id
            task = AiTask(project_id=project.id, task_type='WF-11', task_name='章节编制',
                          initiator_user_id=user.id)
            db.session.add(task)
            db.session.commit()
            cls.task_id = task.id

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
        self._login_as('engineer')

    def _login_as(self, role):
        self.client.get('/auth/logout')
        self.client.post('/auth/login', data={'username': 's6p1-%s' % role,
                                              'password': CRED['initial_password']})

    def _service_headers(self):
        return {'Authorization': 'Bearer %s' % CRED['token'],
                'Content-Type': 'application/json'}

    def _new_report(self, name):
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': name})
        self.assertEqual(resp.status_code, 201)
        return resp.get_json()['data']['id']

    def _leaf_sections(self, report_id):
        resp = self.client.get('/api/ai/reports/%d' % report_id)
        self.assertEqual(resp.status_code, 200)
        tree = resp.get_json()['data']['sections']
        leaves = []
        for chapter in tree:
            children = chapter.get('children') or []
            if children:
                leaves.extend(child['id'] for child in children)
            else:
                leaves.append(chapter['id'])  # 无子章节的顶层章节本身是叶子
        self.assertTrue(leaves)
        return leaves

    def _approve_section(self, section_id, content, refs):
        """人工全流程：落版本 → 待人工审核 → 审核通过。"""
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': content,
                                      'source_reference': refs})
        self.assertEqual(resp.status_code, 201)
        version_id = resp.get_json()['data']['id']
        resp = self.client.post('/api/ai/sections/%d/status' % section_id,
                                json={'section_status': '待人工审核'})
        self.assertEqual(resp.status_code, 200)
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                % (section_id, version_id),
                                json={'review_result': '通过',
                                      'review_comment': '阶段6测试审核'})
        self.assertEqual(resp.status_code, 200)

    def _approve_all(self, report_id, with_refs=True):
        refs = ([{'type': 'fact', 'ref_id': 1, 'label': '项目基础信息表'}]
                if with_refs else [])
        for section_id in self._leaf_sections(report_id):
            self._approve_section(
                section_id,
                '## 小节内容\n本节为阶段6正式成果生成验证内容。',
                refs)

    def _generate(self, report_id):
        return self.client.post('/api/ai/reports/%d/deliverables' % report_id,
                                json={'note': '阶段6第一期验证'})

    # ---- 生成前检查 ----

    def test_generate_blocked_by_unreviewed_sections(self):
        report_id = self._new_report('未审核阻止验证')
        resp = self._generate(report_id)
        self.assertEqual(resp.status_code, 409)
        body = resp.get_json()
        codes = {p['code'] for p in body['problems']}
        self.assertIn('UNREVIEWED_SECTIONS', codes)
        # 检查不过时不落任何正式成果记录
        resp = self.client.get('/api/ai/reports/%d/deliverables' % report_id)
        self.assertEqual(resp.get_json()['data'], [])

    def test_generate_blocked_by_missing_source_refs(self):
        report_id = self._new_report('引用空缺阻止验证')
        leaves = self._leaf_sections(report_id)
        self._approve_section(leaves[0], '## 有引用内容\n来源齐全。',
                              [{'type': 'fact', 'ref_id': 2, 'label': '选址意见'}])
        self._approve_section(leaves[1], '## 无引用内容\n忘了挂来源。', [])
        resp = self._generate(report_id)
        self.assertEqual(resp.status_code, 409)
        codes = {p['code'] for p in resp.get_json()['problems']}
        self.assertIn('MISSING_SOURCE_REFS', codes)

    # ---- 全链路生成 ----

    def test_generate_success_and_word_content(self):
        report_id = self._new_report('全链路生成验证报告')
        self._approve_all(report_id)
        resp = self._generate(report_id)
        self.assertEqual(resp.status_code, 201)
        data = resp.get_json()['data']
        self.assertEqual(data['deliverable_code'], '正式版 V1.0')
        self.assertEqual(data['deliverable_status'], '已生成')
        self.assertIsNotNone(data['snapshot_id'])
        self.assertTrue(data['file_size'] and data['file_size'] > 0)
        # §9.6 生成记录：检查结果、报告版本
        self.assertEqual(data['report_version'], 'R1')
        self.assertEqual(data['checks']['unreviewed'], 0)
        self.assertGreater(data['checks']['leaf_section_count'], 0)

        # Word 文件真实存在且可读，标题页含报告名，正文含章节标题
        from docx import Document
        from web.config import Config
        import os
        absolute = os.path.join(Config.BASEDIR, 'instance', 'deliverables',
                                data['word_path'])
        self.assertTrue(os.path.isfile(absolute))
        document = Document(absolute)
        full_text = '\n'.join(p.text for p in document.paragraphs)
        self.assertIn('全链路生成验证报告', full_text)
        # 阶段7 版式整改：来源引用清单不再渲染进 Word 正文
        self.assertNotIn('【来源引用】', full_text)
        # 但 source_reference 仍保留在章节版本数据中供追溯
        from web.extensions import db
        from web.report_models import ReportSection, ReportSectionVersion
        with self.app.app_context():
            versions = [
                db.session.get(ReportSectionVersion, section.current_version_id)
                for section in ReportSection.query.filter_by(
                    report_id=report_id).all()
                if section.current_version_id
            ]
            labels = [
                ref.get('label')
                for version in versions
                for ref in json.loads(version.source_reference or '[]')
            ]
            self.assertIn('项目基础信息表', labels)
        # 快照已创建且被成果引用
        resp = self.client.get('/api/ai/reports/%d/snapshots' % report_id)
        snapshot_ids = {s['id'] for s in resp.get_json()['data']}
        self.assertIn(data['snapshot_id'], snapshot_ids)

    def test_download_deliverable(self):
        report_id = self._new_report('下载验证报告')
        self._approve_all(report_id)
        resp = self._generate(report_id)
        deliverable_id = resp.get_json()['data']['id']
        resp = self.client.get('/api/ai/reports/%d/deliverables/%d/download'
                               % (report_id, deliverable_id))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers['Content-Type'],
                         'application/vnd.openxmlformats-officedocument'
                         '.wordprocessingml.document')
        self.assertTrue(resp.data[:2] == b'PK')

    def test_regenerate_creates_revision_v2(self):
        report_id = self._new_report('修订版验证报告')
        self._approve_all(report_id)
        first = self._generate(report_id).get_json()['data']
        second = self._generate(report_id).get_json()['data']
        self.assertEqual(second['deliverable_code'], '修订版 V2.0')
        self.assertNotEqual(second['id'], first['id'])
        resp = self.client.get('/api/ai/reports/%d/deliverables' % report_id)
        self.assertEqual(len(resp.get_json()['data']), 2)  # 只增不改

    # ---- 成果保护 ----

    def test_ai_write_rejected_after_deliverable(self):
        report_id = self._new_report('成果保护验证报告')
        self._approve_all(report_id)
        self._generate(report_id)
        # 章节按状态机合法流转到已锁定，AI 服务身份回写仍被成果保护拒绝
        leaves = self._leaf_sections(report_id)
        resp = self.client.post('/api/ai/sections/%d/status' % leaves[0],
                                json={'section_status': '已锁定'})
        self.assertEqual(resp.status_code, 200)
        resp = self.client.post('/api/service/sections/%d/content' % leaves[0],
                                headers=self._service_headers(),
                                json={'task_id': self.task_id,
                                      'content': '## AI 想覆盖\n正式成果后不该成功'})
        self.assertEqual(resp.status_code, 409)
        self.assertIn('成果保护', resp.get_json()['error'])

    def test_ai_write_allowed_without_deliverable(self):
        """对照：未生成正式成果的报告，草稿态章节 AI 回写不受影响。"""
        report_id = self._new_report('无成果对照报告')
        leaves = self._leaf_sections(report_id)
        resp = self.client.post('/api/service/sections/%d/content' % leaves[0],
                                headers=self._service_headers(),
                                json={'task_id': self.task_id,
                                      'content': '## AI 草稿\n正常写入',
                                      'source_reference':
                                          [{'type': 'fact', 'ref_id': 9,
                                            'label': '基础资料'}]})
        self.assertEqual(resp.status_code, 201)


if __name__ == '__main__':
    unittest.main()

"""编制助手修改意见自动变更集测试（合成数据、临时 SQLite、不连 Dify/生产）。

覆盖：
- 明确的“把/将 X 改为 Y”修改意见汇总生成一个待确认 section_modify 变更集，
  章节编号优先、无编号时对所有叶子章节按旧文本命中应用；非明确语义改写不自动应用；
- 未确认前不写入章节正文；POST apply 后生成新版本与快照；
- 仅含“应改为”等非明确意见（及未匹配旧文本的明确替换）时仍只回答建议，不生成变更集。
"""

import datetime
import os
import secrets
import tempfile
import unittest


CRED = {
    'initial_password': 'Opinion-' + secrets.token_urlsafe(18),
    'secret_key': secrets.token_urlsafe(32),
}


class AssistantOpinionChangeTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-assistant-opinion-')
        keys = ['BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER', 'STANDARD_FILES_FOLDER',
                'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD', 'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN']
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name + '/opinion.db'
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
        from web.models import User
        with cls.app.app_context():
            user = User(username='opinion-engineer', role='engineer')
            user.set_password(CRED['initial_password'])
            user.last_active_time = datetime.datetime.utcnow()
            db.session.add(user)
            db.session.commit()
            cls.user_id = user.id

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

    def _login(self):
        resp = self.client.post('/auth/login', data={'username': 'opinion-engineer',
                                                     'password': CRED['initial_password']})
        self.assertIn(resp.status_code, (200, 302))

    def _new_project(self, name):
        from web.extensions import db
        from web.models import Project
        with self.app.app_context():
            project = Project(name=name, user_id=self.user_id, is_valid=1,
                              project_type='可行性研究报告', location='合成测试地点')
            db.session.add(project)
            db.session.commit()
            return project.id

    def _create_report(self, project_id, name='合成测试可研报告'):
        resp = self.client.post('/api/ai/projects/%d/reports' % project_id,
                                json={'report_name': name, 'template_type': 'government'})
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        return resp.get_json()['data']['id']

    def _section_id(self, report_id, code):
        from web.extensions import db
        from web.report_models import ReportSection
        with self.app.app_context():
            sec = db.session.query(ReportSection).filter_by(report_id=report_id, section_code=code).first()
            self.assertIsNotNone(sec, '未找到章节 %s' % code)
            return sec.id

    def _set_section_content(self, report_id, code, content):
        sec_id = self._section_id(report_id, code)
        resp = self.client.post('/api/ai/sections/%d/versions' % sec_id,
                                json={'content': content, 'change_summary': '初始合成稿'})
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        return sec_id

    def _add_opinion(self, project_id, filename, content, save_name='opinion.txt'):
        from web.config import Config
        from web.extensions import db
        from web.models import Attachment
        from web.services import document_service
        folder = os.path.join(Config.UPLOAD_FOLDER, str(project_id))
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, save_name), 'w', encoding='utf-8') as handle:
            handle.write(content)
        with self.app.app_context():
            att = Attachment(project_id=project_id, filename=filename, save_name=save_name,
                             file_type='opinion', upload_time=datetime.datetime.utcnow(),
                             upload_user='opinion-engineer')
            db.session.add(att)
            db.session.commit()
            att_id = att.id
            task = document_service.parse_attachment(att_id, 'opinion-engineer')
            self.assertEqual(task.status, '已完成', task.error_message)
            return att_id

    def _send(self, project_id, content, report_id):
        return self.client.post('/api/ai/projects/%d/assistant/messages' % project_id,
                                json={'content': content, 'report_id': report_id})

    def _prepare_explicit_project(self, project_name):
        project_id = self._new_project(project_name)
        report_id = self._create_report(project_id)
        section_ids = {
            '1.2': self._set_section_content(
                report_id, '1.2', '项目单位：磁县中心敬老院。\n本项目为合成测试敬老院改造项目。'),
            '3.1': self._set_section_content(report_id, '3.1', '建设必要性：旧表述需更新。'),
            '4.1': self._set_section_content(report_id, '4.1', '项目选址：旧表述需更新。'),
        }
        att_id = self._add_opinion(
            project_id, '合成修改意见.txt',
            '1. 把第1.2章的“磁县中心敬老院”改成“磁县民政局”。\n'
            '2. 1.2 项目单位概况中的项目单位应改为磁县慈善总会。\n'
            '3. 请补充投资估算有关说明。\n'
            '4. 将“旧表述”替换为“新表述”。\n')
        resp = self._send(project_id, '分析修改意见并给出建议', report_id)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return project_id, report_id, section_ids, att_id, resp.get_json()['data']

    def test_01_explicit_opinion_creates_pending_change_set(self):
        self._login()
        project_id, report_id, section_ids, att_id, data = self._prepare_explicit_project('意见变更合成项目A')
        cs = data['change_set']
        self.assertIsNotNone(cs)
        self.assertEqual(cs['kind'], 'section_modify')
        self.assertEqual(cs['status'], '待确认')
        self.assertEqual(cs['payload']['source'], 'opinion')
        self.assertIn(att_id, cs['payload']['attachment_ids'])
        self.assertTrue(cs['payload']['opinions'])
        self.assertIn('合成修改意见.txt', cs['payload']['opinions'][0]['attachment_name'])
        self.assertIn('合成修改意见.txt', cs['reason'])

        self.assertEqual(data['message']['kind'], 'change_set')
        self.assertEqual(data['message']['meta']['change_set_id'], cs['id'])
        self.assertTrue(any(s['type'] == 'file' and '合成修改意见.txt' in s['label']
                            for s in data['message']['meta']['sources']))
        content = data['message']['content']
        self.assertIn('2 条可执行替换', content)
        self.assertIn('3 个章节', content)
        self.assertIn('待确认变更集', content)
        self.assertIn('尚未改写任何章节正文', content)
        self.assertIn('应用', content)

        by_code = {item['section_code']: item for item in cs['items']}
        self.assertEqual(set(by_code), {'1.2', '3.1', '4.1'})
        new12 = by_code['1.2']['new_content']
        self.assertIn('磁县民政局', new12)
        self.assertNotIn('磁县中心敬老院', new12)
        # “项目单位应改为磁县慈善总会”是语义改写，不在本轮自动应用
        self.assertNotIn('磁县慈善总会', new12)
        for code in ('3.1', '4.1'):
            self.assertIn('新表述', by_code[code]['new_content'])
            self.assertNotIn('旧表述', by_code[code]['new_content'])
        for item in cs['items']:
            self.assertEqual(item['status'], '待确认')
            self.assertEqual(item['base_version_number'], 1)
            self.assertTrue(item['diff_text'])
            self.assertIn('合成修改意见.txt', item['reason'])
            self.assertTrue(item['added_lines'] + item['removed_lines'] > 0)

        # 确认前不写入：章节当前版本仍为 V1，正文未变
        from web.extensions import db
        from web.assistant_models import AssistantChangeItem
        from web.report_models import ReportSection, ReportSectionVersion
        with self.app.app_context():
            for code, old_text in (('1.2', '磁县中心敬老院'), ('3.1', '旧表述'), ('4.1', '旧表述')):
                sec = db.session.get(ReportSection, section_ids[code])
                cur = db.session.get(ReportSectionVersion, sec.current_version_id)
                self.assertEqual(cur.version_number, 1)
                self.assertIn(old_text, cur.content)
                self.assertEqual(ReportSectionVersion.query.filter_by(section_id=sec.id).count(), 1)
            items = AssistantChangeItem.query.filter_by(change_set_id=cs['id']).all()
            self.assertEqual(len(items), 3)
            self.assertTrue(all(i.source_kind == 'opinion' for i in items))

    def test_02_apply_opinion_change_set_writes_versions_and_snapshot(self):
        self._login()
        project_id, report_id, section_ids, att_id, data = self._prepare_explicit_project('意见变更合成项目B')
        cs = data['change_set']
        self.assertIsNotNone(cs)
        self.assertEqual(cs['status'], '待确认')

        resp = self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id'])
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        applied = resp.get_json()['data']
        self.assertEqual(applied['change_set']['status'], '已应用')
        self.assertEqual(len(applied['applied']), 3)
        self.assertTrue(all(row['version_number'] == 2 for row in applied['applied']))
        self.assertEqual(applied['stale'], [])
        snap = applied['snapshot']
        self.assertIsNotNone(snap)
        self.assertEqual(snap['snapshot_code'], 'R1')
        self.assertEqual(snap['source_type'], 'assistant_change')
        self.assertEqual(len(snap['changed_sections']), 3)

        from web.extensions import db
        from web.report_models import ReportSection, ReportSectionVersion
        with self.app.app_context():
            for code, old_text, new_text in (
                    ('1.2', '磁县中心敬老院', '磁县民政局'),
                    ('3.1', '旧表述', '新表述'),
                    ('4.1', '旧表述', '新表述')):
                sec = db.session.get(ReportSection, section_ids[code])
                cur = db.session.get(ReportSectionVersion, sec.current_version_id)
                self.assertEqual(cur.version_number, 2)
                self.assertIn(new_text, cur.content)
                self.assertNotIn(old_text, cur.content)
                self.assertNotIn('磁县慈善总会', cur.content)
                self.assertEqual(ReportSectionVersion.query.filter_by(section_id=sec.id).count(), 2)
                old = ReportSectionVersion.query.filter_by(section_id=sec.id, version_number=1).first()
                self.assertIn(old_text, old.content)

    def test_03_unclear_and_unmatched_opinion_stays_answer_only(self):
        self._login()
        project_id = self._new_project('意见变更合成项目C')
        report_id = self._create_report(project_id, '合成测试可研报告C')
        sec12 = self._set_section_content(report_id, '1.2', '项目单位：磁县中心敬老院。')
        self._add_opinion(
            project_id, '合成意见-语义改写.txt',
            '1. 1.2 项目单位概况中的项目单位应改为磁县民政局。\n'
            '2. 请补充投资估算有关说明。\n'
            '3. 把“不存在的旧文本”改成“新文本”。\n')
        resp = self._send(project_id, '分析修改意见并给出建议', report_id)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        data = resp.get_json()['data']
        self.assertIsNone(data['change_set'])
        self.assertEqual(data['message']['kind'], 'answer')
        content = data['message']['content']
        self.assertIn('共拆出 3 条意见', content)
        self.assertIn('建议定位', content)
        self.assertIn('尚未改写任何章节正文', content)
        self.assertIn('未生成变更集', content)
        self.assertIn('不存在的旧文本', content)
        self.assertNotIn('可执行替换', content)

        from web.extensions import db
        from web.assistant_models import AssistantChangeSet
        from web.report_models import ReportSection, ReportSectionVersion
        with self.app.app_context():
            self.assertEqual(AssistantChangeSet.query.filter_by(project_id=project_id).count(), 0)
            sec = db.session.get(ReportSection, sec12)
            cur = db.session.get(ReportSectionVersion, sec.current_version_id)
            self.assertEqual(cur.version_number, 1)
            self.assertIn('磁县中心敬老院', cur.content)
            self.assertNotIn('磁县民政局', cur.content)
            self.assertEqual(ReportSectionVersion.query.filter_by(section_id=sec.id).count(), 1)


if __name__ == '__main__':
    unittest.main()

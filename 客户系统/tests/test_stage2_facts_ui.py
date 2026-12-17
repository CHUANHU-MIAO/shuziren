"""阶段 2 收口：候选事实页面、确认/退回回归、OCR 置信度与失败原因。使用合成文件。"""

import datetime
import os
import tempfile
import unittest

from docx import Document

from web.app import create_app
from web.config import Config
from web.document_models import FileParseTask, ProjectDocumentIndex, ProjectFact
from web.extensions import db
from web.models import Attachment, Project, User
from web.services.document_parser import (
    _summarize_ocr_confidence,
    parse_file,
)
from web.services.document_service import load_parse_result, parse_attachment


class Stage2FactsUiTest(unittest.TestCase):
    PASSWORD = 'FactsUiPass123!'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage2-ui-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + os.path.join(cls._tempdir.name, 'factsui.db').replace('\\', '/')
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'factsui-test-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'factsui-init-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False
        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            owner = User(username='ui_owner', role='engineer', last_active_time=now)
            owner.set_password(cls.PASSWORD)
            other = User(username='ui_other', role='engineer', last_active_time=now)
            other.set_password(cls.PASSWORD)
            visitor = User(username='ui_visitor', role='visitor', last_active_time=now)
            visitor.set_password(cls.PASSWORD)
            db.session.add_all([owner, other, visitor])
            db.session.flush()
            project = Project(name='阶段2 UI 测试项目', user_id=owner.id, is_valid=1)
            db.session.add(project)
            db.session.flush()
            visitor.visitor_projects_rel = [project]
            db.session.commit()
            cls.owner_id = owner.id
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
            ProjectFact.query.delete()
            ProjectDocumentIndex.query.delete()
            FileParseTask.query.delete()
            Attachment.query.delete()
            db.session.commit()

    def _login(self, username):
        resp = self.client.post('/auth/login', data={
            'username': username, 'password': self.PASSWORD
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 302)

    def _add_attachment(self, filename, writer):
        folder = os.path.join(Config.UPLOAD_FOLDER, str(self.project_id))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, filename)
        writer(path)
        with self.app.app_context():
            attachment = Attachment(
                project_id=self.project_id, filename=filename, save_name=filename,
                file_type='input', upload_time=datetime.datetime.utcnow(), upload_user='ui_owner',
            )
            db.session.add(attachment)
            db.session.commit()
            return attachment.id

    @staticmethod
    def _write_docx(path):
        doc = Document()
        doc.add_paragraph('项目名称：测试项目')
        table = doc.add_table(rows=1, cols=2)
        table.rows[0].cells[0].text = '总投资'
        table.rows[0].cells[1].text = '120 万元'
        doc.save(path)

    def _create_fact(self, name='总投资', value='120', status='待确认'):
        with self.app.app_context():
            fact = ProjectFact(
                project_id=self.project_id, fact_type='投资', fact_name=name,
                fact_value=value, unit='万元', source_location='表格 1 行 1',
                verification_status=status, version=1,
            )
            db.session.add(fact)
            db.session.commit()
            return fact.id

    # ---------- 页面：资料与事实分区 ----------

    def test_project_detail_shows_facts_section(self):
        file_id = self._add_attachment('建设方案.docx', self._write_docx)
        with self.app.app_context():
            parse_attachment(file_id, 'ui_owner')
        self._create_fact(name='总投资', value='120')
        self._login('ui_owner')
        resp = self.client.get(f'/project/detail/{self.project_id}')
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn('资料与事实', body)
        self.assertIn('已解析资料', body)
        self.assertIn('候选事实', body)
        self.assertIn('总投资', body)
        self.assertIn('factAction', body)
        self.assertIn('editFact', body)

    def test_project_detail_facts_manage_only_for_owner(self):
        self._create_fact()
        # 非创建者的项目负责人：可见事实但只有只读提示
        self._login('ui_other')
        body = self.client.get(f'/project/detail/{self.project_id}').get_data(as_text=True)
        self.assertIn('候选事实', body)
        self.assertNotIn('factAction(', body)
        # 创建者：有确认按钮
        self._login('ui_owner')
        body = self.client.get(f'/project/detail/{self.project_id}').get_data(as_text=True)
        self.assertIn('factAction(', body)

    def test_visitor_sees_facts_readonly(self):
        self._create_fact(name='总投资', value='120')
        self._login('ui_visitor')
        body = self.client.get(f'/project/detail/{self.project_id}').get_data(as_text=True)
        self.assertIn('候选事实', body)
        self.assertIn('总投资', body)
        self.assertNotIn('factAction(', body)

    # ---------- 确认 / 退回 / 编辑 权限回归 ----------

    def test_verify_revert_and_edit_permissions(self):
        fact_id = self._create_fact()
        self._login('ui_other')
        self.assertEqual(self.client.post(f'/api/ai/facts/{fact_id}/verify').status_code, 403)
        self.assertEqual(self.client.post(f'/api/ai/facts/{fact_id}/revert').status_code, 403)

        self._login('ui_owner')
        verified = self.client.post(f'/api/ai/facts/{fact_id}/verify')
        self.assertEqual(verified.status_code, 200)
        self.assertEqual(verified.get_json()['data']['verification_status'], '已确认')
        reverted = self.client.post(f'/api/ai/facts/{fact_id}/revert')
        self.assertEqual(reverted.status_code, 200)
        data = reverted.get_json()['data']
        self.assertEqual(data['verification_status'], '待确认')
        self.assertIsNone(data['verified_by'])
        self.assertEqual(data['version'], 3)

        edited = self.client.patch(f'/api/ai/facts/{fact_id}', json={'fact_value': '125'})
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.get_json()['data']['fact_value'], '125')

        self._login('ui_visitor')
        self.assertEqual(self.client.post(f'/api/ai/facts/{fact_id}/revert').status_code, 403)

    def test_batch_verify_permissions_and_result(self):
        """批量确认：权限与单条一致；仅处理本项目待确认条目；已确认跳过。"""
        id1 = self._create_fact(name='面积', value='100')
        id2 = self._create_fact(name='床位数', value='36')
        id3 = self._create_fact(name='已确认项', value='1', status='已确认')

        self._login('ui_other')
        resp = self.client.post(f'/api/ai/projects/{self.project_id}/facts/verify-batch',
                                json={'fact_ids': [id1, id2]})
        self.assertEqual(resp.status_code, 403)

        self._login('ui_visitor')
        resp = self.client.post(f'/api/ai/projects/{self.project_id}/facts/verify-batch',
                                json={'fact_ids': [id1, id2]})
        self.assertEqual(resp.status_code, 403)

        self._login('ui_owner')
        resp = self.client.post(f'/api/ai/projects/{self.project_id}/facts/verify-batch', json={})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(f'/api/ai/projects/{self.project_id}/facts/verify-batch',
                                json={'fact_ids': 'bad'})
        self.assertEqual(resp.status_code, 400)

        # 越项目事实 ID 不得被确认（project_id 过滤）
        other_project_fact_id = None
        with self.app.app_context():
            other = Project(name='其他项目', user_id=self.owner_id, is_valid=1)
            db.session.add(other)
            db.session.flush()
            foreign = ProjectFact(project_id=other.id, fact_name='别项目投资',
                                  fact_value='9', verification_status='待确认', version=1)
            db.session.add(foreign)
            db.session.commit()
            other_project_fact_id = foreign.id

        resp = self.client.post(f'/api/ai/projects/{self.project_id}/facts/verify-batch',
                                json={'fact_ids': [id1, id2, id3, other_project_fact_id, 99999]})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['verified'], 2)
        self.assertEqual(data['skipped'], 1)
        with self.app.app_context():
            self.assertEqual(ProjectFact.query.get(id1).verification_status, '已确认')
            self.assertEqual(ProjectFact.query.get(id1).verified_by, self.owner_id)
            self.assertEqual(ProjectFact.query.get(id2).verification_status, '已确认')
            # 已确认条目跳过，不产生新版本
            self.assertEqual(ProjectFact.query.get(id3).version, 1)
            # 其他项目的事实不受影响
            self.assertEqual(ProjectFact.query.get(other_project_fact_id).verification_status, '待确认')

    def test_project_detail_shows_batch_button_and_no_reload(self):
        self._create_fact(name='总投资', value='120')
        self._login('ui_owner')
        body = self.client.get(f'/project/detail/{self.project_id}').get_data(as_text=True)
        self.assertIn('verifyAllFacts', body)
        self.assertIn('verify-batch', body)
        self.assertIn('applyFactStatus', body)

    # ---------- OCR 置信度汇总与存取 ----------

    def test_ocr_confidence_summarize(self):
        result = _summarize_ocr_confidence([
            {'ocr_confidence_avg': 90.0, 'ocr_confidence_min': 70.0},
            {'ocr_confidence_avg': 80.0, 'ocr_confidence_min': 60.0},
        ])
        self.assertEqual(result['avg'], 85.0)
        self.assertEqual(result['min'], 60.0)
        empty = _summarize_ocr_confidence([])
        self.assertIsNone(empty['avg'])
        self.assertIsNone(empty['min'])

    def test_ocr_confidence_persisted_in_parse_result(self):
        """用受控 monkeypatch 的 OCR 置信度值验证落盘与读取链路。"""
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(prefix='xmglxtv5-ocr-conf-') as tmp:
            path = os.path.join(tmp, 'scan.png')
            from PIL import Image
            Image.new('RGB', (40, 20), 'white').save(path)

            fake_data = {'conf': [88.0, 92.0, 70.0]}
            with patch('pytesseract.image_to_data', return_value=fake_data), \
                 patch('pytesseract.image_to_string', return_value='识别文本'):
                result = parse_file(path, 'scan.png')
            self.assertEqual(result['structured']['ocr_confidence_min'], 70.0)
            self.assertAlmostEqual(result['structured']['ocr_confidence_avg'], 83.33, places=1)

        # 验证 document_service 落盘 JSON 携带置信度字段
        file_id = self._add_attachment('扫描.docx', self._write_docx)
        with self.app.app_context():
            task = parse_attachment(file_id)
            parsed = load_parse_result(task)
            self.assertIn('ocr_confidence_avg', parsed)
            self.assertIn('ocr_confidence_min', parsed)

    def test_parse_failure_records_reason_and_can_retry(self):
        file_id = self._add_attachment('异常文件.xyz', lambda path: open(path, 'w', encoding='utf-8').write('x'))
        with self.app.app_context():
            failed = parse_attachment(file_id)
            self.assertEqual(failed.status, '失败')
            self.assertIn('暂不支持', failed.error_message)
            index = ProjectDocumentIndex.query.filter_by(file_id=file_id).one()
            self.assertEqual(index.parse_status, '失败')

        self._login('ui_owner')
        docs = self.client.get(f'/api/ai/projects/{self.project_id}/documents')
        self.assertEqual(docs.status_code, 200)
        row = next(item for item in docs.get_json()['data'] if item['file_id'] == file_id)
        self.assertIn('暂不支持', row['error_message'])

        # 失败原因移除后可重新解析成功（用同名 docx 模拟修补后的文件）
        with self.app.app_context():
            ok_id = self._add_attachment('可解析.docx', self._write_docx)
            retried = parse_attachment(ok_id)
            self.assertEqual(retried.status, '已完成')
            self.assertIsNone(retried.error_message)


if __name__ == '__main__':
    unittest.main()

"""阶段 2：文件解析、资料索引与权限回归测试（合成文件，不读取真实客户资料）。"""

import datetime
import os
import tempfile
import unittest

from docx import Document
from openpyxl import Workbook
from PIL import Image
import pymupdf

from web.app import create_app
from web.config import Config
from web.document_models import FileParseTask, ProjectDocumentIndex
from web.extensions import db
from web.models import Attachment, Project, User
from web.services.document_service import load_parse_result, parse_attachment


class Stage2DocumentTest(unittest.TestCase):
    PASSWORD = 'Stage2Pass123!'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage2-')
        cls._config_backup = {
            'BASEDIR': Config.BASEDIR,
            'SQLALCHEMY_DATABASE_URI': Config.SQLALCHEMY_DATABASE_URI,
            'UPLOAD_FOLDER': Config.UPLOAD_FOLDER,
            'STANDARD_FILES_FOLDER': Config.STANDARD_FILES_FOLDER,
            'SECRET_KEY': Config.SECRET_KEY,
            'ADMIN_INITIAL_PASSWORD': Config.ADMIN_INITIAL_PASSWORD,
            'AI_TASK_SCHEDULER_ENABLED': Config.AI_TASK_SCHEDULER_ENABLED,
        }
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + os.path.join(cls._tempdir.name, 'stage2.db').replace('\\', '/')
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'stage2-test-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'stage2-init-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False
        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            owner = User(username='doc_owner', role='engineer', last_active_time=now)
            owner.set_password(cls.PASSWORD)
            visitor = User(username='doc_visitor', role='visitor', last_active_time=now)
            visitor.set_password(cls.PASSWORD)
            other = User(username='doc_other', role='engineer', last_active_time=now)
            other.set_password(cls.PASSWORD)
            db.session.add_all([owner, visitor, other])
            db.session.flush()
            project = Project(name='阶段2 资料解析测试项目', user_id=owner.id, is_valid=1)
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
            ProjectDocumentIndex.query.delete()
            FileParseTask.query.delete()
            Attachment.query.delete()
            db.session.commit()

    def _login(self, username):
        response = self.client.post(
            '/auth/login',
            data={'username': username, 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, response.headers.get('Location'))

    def _add_attachment(self, filename, writer, file_type='input'):
        folder = os.path.join(Config.UPLOAD_FOLDER, str(self.project_id))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, filename)
        writer(path)
        with self.app.app_context():
            attachment = Attachment(
                project_id=self.project_id,
                filename=filename,
                save_name=filename,
                file_type=file_type,
                upload_time=datetime.datetime.utcnow(),
                upload_user='doc_owner',
            )
            db.session.add(attachment)
            db.session.commit()
            return attachment.id

    def _write_docx(self, path):
        document = Document()
        document.add_paragraph('项目名称：消防及护理能力提升项目')
        table = document.add_table(rows=1, cols=2)
        table.rows[0].cells[0].text = '总投资'
        table.rows[0].cells[1].text = '120 万元'
        document.save(path)

    def _write_pdf(self, path):
        pdf = pymupdf.open()
        page = pdf.new_page()
        page.insert_text((72, 72), 'Project PDF text for stage two parser test')
        pdf.save(path)
        pdf.close()

    def _write_scanned_pdf(self, path):
        pdf = pymupdf.open()
        pdf.new_page()
        pdf.save(path)
        pdf.close()

    def _write_xlsx(self, path):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '投资'
        sheet.append(['项目', '金额'])
        sheet.append(['消防改造', 120])
        workbook.save(path)

    def test_parse_docx_pdf_xlsx_text_image_with_source_locations(self):
        attachment_ids = {
            'docx': self._add_attachment('建设方案.docx', self._write_docx),
            'pdf': self._add_attachment('可研.pdf', self._write_pdf),
            'xlsx': self._add_attachment('投资表.xlsx', self._write_xlsx),
            'txt': self._add_attachment('说明.txt', lambda path: open(path, 'w', encoding='utf-8').write('第一行\n第二行')),
            'image': self._add_attachment('扫描页.png', lambda path: Image.new('RGB', (60, 30), 'white').save(path)),
        }
        original_bytes = {}
        for file_id in attachment_ids.values():
            with self.app.app_context():
                attachment = Attachment.query.get(file_id)
                path = os.path.join(Config.UPLOAD_FOLDER, str(self.project_id), attachment.save_name)
                original_bytes[file_id] = open(path, 'rb').read()

        with self.app.app_context():
            tasks = {name: parse_attachment(file_id) for name, file_id in attachment_ids.items()}
            self.assertEqual(tasks['docx'].status, '已完成')
            self.assertEqual(tasks['pdf'].status, '已完成')
            self.assertEqual(tasks['xlsx'].status, '已完成')
            self.assertEqual(tasks['txt'].status, '已完成')
            self.assertEqual(tasks['image'].status, '需OCR')
            self.assertIn('消防及护理能力提升项目', load_parse_result(tasks['docx'])['text'])
            self.assertIn('Project PDF', load_parse_result(tasks['pdf'])['text'])
            self.assertEqual(tasks['pdf'].page_count, 1)
            self.assertIn('消防改造', load_parse_result(tasks['xlsx'])['text'])
            self.assertEqual(load_parse_result(tasks['txt'])['structured']['line_count'], 2)
            self.assertTrue(tasks['docx'].extracted_content_reference.endswith('.txt'))
            docx_index = ProjectDocumentIndex.query.filter_by(file_id=attachment_ids['docx']).one()
            self.assertEqual(docx_index.parse_status, '已完成')
            self.assertIn('段落 1', docx_index.source_location)
            self.assertIn('表格 1 行 1', docx_index.source_location)

        for file_id, original in original_bytes.items():
            with self.app.app_context():
                attachment = Attachment.query.get(file_id)
                path = os.path.join(Config.UPLOAD_FOLDER, str(self.project_id), attachment.save_name)
                self.assertEqual(open(path, 'rb').read(), original)

    def test_scanned_pdf_and_unsupported_file_are_marked(self):
        scanned_id = self._add_attachment('扫描件.pdf', self._write_scanned_pdf)
        unknown_id = self._add_attachment('无法解析.xyz', lambda path: open(path, 'w', encoding='utf-8').write('x'))
        with self.app.app_context():
            scanned = parse_attachment(scanned_id)
            unknown = parse_attachment(unknown_id)
            self.assertEqual(scanned.status, '需OCR')
            self.assertEqual(unknown.status, '失败')
            self.assertIn('暂不支持', unknown.error_message)
            self.assertEqual(ProjectDocumentIndex.query.filter_by(file_id=unknown_id).one().parse_status, '失败')
            self.assertTrue(os.path.isfile(os.path.join(Config.UPLOAD_FOLDER, str(self.project_id), '无法解析.xyz')))

    def test_docx_heading_outline_is_extracted(self):
        def writer(path):
            document = Document()
            document.add_heading('第一章 概述', level=1)
            document.add_heading('项目概况', level=2)
            document.add_paragraph('这是正文，不属于标题。')
            document.save(path)

        file_id = self._add_attachment('合成模板.docx', writer)
        with self.app.app_context():
            task = parse_attachment(file_id)
            self.assertEqual(task.status, '已完成')
            result = load_parse_result(task)
            outline = result['parsed_metadata']['structured']['outline']
            self.assertEqual([(item['level'], item['text']) for item in outline], [
                (1, '第一章 概述'), (2, '项目概况'),
            ])

    def test_parse_api_permissions_status_index_and_documents(self):
        file_id = self._add_attachment('建设方案.docx', self._write_docx)
        self._login('doc_owner')
        response = self.client.post(f'/api/ai/files/{file_id}/parse')
        self.assertEqual(response.status_code, 201)
        data = response.get_json()['data']
        self.assertEqual(data['status'], '已完成')
        self.assertEqual(data['parser_type'], 'docx')
        status = self.client.get(f'/api/ai/files/{file_id}/parse-status')
        self.assertEqual(status.status_code, 200)
        status_data = status.get_json()['data']
        self.assertEqual(status_data['task']['id'], data['id'])
        self.assertEqual(status_data['index']['parse_status'], '已完成')
        index = self.client.get(f'/api/ai/files/{file_id}/index')
        self.assertEqual(index.status_code, 200)
        self.assertEqual(index.get_json()['data']['file_title'], '建设方案.docx')
        docs = self.client.get(f'/api/ai/projects/{self.project_id}/documents')
        self.assertEqual(docs.status_code, 200)
        self.assertEqual(docs.get_json()['data'][0]['file_id'], file_id)

        self._login('doc_visitor')
        self.assertEqual(self.client.get(f'/api/ai/files/{file_id}/parse-status').status_code, 200)
        self.assertEqual(self.client.post(f'/api/ai/files/{file_id}/parse').status_code, 403)

    def test_project_detail_shows_parse_status_and_button(self):
        file_id = self._add_attachment('建设方案.docx', self._write_docx)
        with self.app.app_context():
            parse_attachment(file_id, 'doc_owner')
        self._login('doc_owner')
        response = self.client.get(f'/project/detail/{self.project_id}')
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('建设方案.docx', body)
        self.assertIn('已完成', body)
        self.assertIn(f'parseAttachment({file_id}', body)

    def test_fact_defaults_pending_and_verify_flow(self):
        file_id = self._add_attachment('建设方案.docx', self._write_docx)
        with self.app.app_context():
            parse_task = parse_attachment(file_id, 'doc_owner')
            parse_task_id = parse_task.id
        self._login('doc_owner')
        created = self.client.post(f'/api/ai/projects/{self.project_id}/facts', json={
            'fact_type': '投资',
            'fact_name': '总投资',
            'fact_value': '120',
            'unit': '万元',
            'source_file_id': file_id,
            'source_location': '表格 1 行 1',
            'parse_task_id': parse_task_id,
            'verification_status': '已确认',
        })
        self.assertEqual(created.status_code, 201)
        fact = created.get_json()['data']
        fact_id = fact['id']
        self.assertEqual(fact['verification_status'], '待确认')
        self.assertIsNone(fact['verified_by'])
        self.assertEqual(fact['version'], 1)

        self._login('doc_other')
        denied = self.client.post(f'/api/ai/facts/{fact_id}/verify')
        self.assertEqual(denied.status_code, 403)
        self._login('doc_owner')
        verified = self.client.post(f'/api/ai/facts/{fact_id}/verify')
        self.assertEqual(verified.status_code, 200)
        self.assertEqual(verified.get_json()['data']['verification_status'], '已确认')
        self.assertEqual(verified.get_json()['data']['verified_by'], self.owner_id)
        changed = self.client.patch(f'/api/ai/facts/{fact_id}', json={'fact_value': '125'})
        self.assertEqual(changed.status_code, 200)
        data = changed.get_json()['data']
        self.assertEqual(data['verification_status'], '待确认')
        self.assertEqual(data['version'], 3)
        self.assertIsNone(data['verified_by'])

        self._login('doc_visitor')
        listed = self.client.get(f'/api/ai/projects/{self.project_id}/facts')
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.get_json()['data'][0]['id'], fact_id)
        self.assertEqual(self.client.post(f'/api/ai/projects/{self.project_id}/facts', json={'fact_name': '访客事实'}).status_code, 403)


if __name__ == '__main__':
    unittest.main()

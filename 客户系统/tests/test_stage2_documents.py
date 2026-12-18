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
from web.document_models import FileParseTask, ProjectDocumentIndex, ProjectFact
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

    def test_parse_compat_csv_broken_xls_and_doc(self):
        # 阶段 7 文件解析兼容性：csv 正常、损坏 xls 与老版 .doc 明确失败不崩溃。
        csv_id = self._add_attachment(
            '设备清单.csv',
            lambda path: open(path, 'w', encoding='utf-8-sig').write('名称,数量\n灭火器,120\n应急灯,60'),
        )
        broken_xls_id = self._add_attachment(
            '损坏表.xls', lambda path: open(path, 'wb').write(b'not-a-real-xls'),
        )
        doc_id = self._add_attachment(
            '老版方案.doc', lambda path: open(path, 'wb').write(b'\xd0\xcf\x11\xe0fake-doc'),
        )
        with self.app.app_context():
            csv_task = parse_attachment(csv_id)
            self.assertEqual(csv_task.status, '已完成')
            self.assertIn('灭火器', load_parse_result(csv_task)['text'])
            self.assertIn('120', load_parse_result(csv_task)['text'])

            xls_task = parse_attachment(broken_xls_id)
            self.assertEqual(xls_task.status, '失败')
            self.assertIn('Excel(.xls) 解析失败', xls_task.error_message)

            doc_task = parse_attachment(doc_id)
            self.assertEqual(doc_task.status, '失败')
            self.assertIn('暂不支持', doc_task.error_message)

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

    def test_stage2_workflow_inputs_include_parsed_project_document(self):
        from tests.test_stage1_ai_tasks import FakeDifyClient, ok_result
        from web.services.ai_task_service import create_task, process_next_task

        file_id = self._add_attachment('建设方案.docx', self._write_docx)
        with self.app.app_context():
            parse_attachment(file_id)
            task = create_task(
                self.project_id,
                self.owner_id,
                '资料分析',
                '注入解析资料测试',
                input_payload={'project_id': self.project_id},
                workflow_code='wf-01-project-analysis',
            )
            fake = FakeDifyClient([ok_result({'summary': '<think>内部推理</think>已收到项目资料分析任务。'})])
            result = process_next_task(client=fake)
            self.assertEqual(result.status, '已完成')
            inputs = fake.calls[0]['inputs']
            self.assertIn('消防及护理能力提升项目', inputs['document_text'])
            self.assertIn('建设方案.docx', inputs['file_list'])
            self.assertEqual(inputs['project_id'], self.project_id)
            self.assertNotIn('内部推理', result.result_summary)
            self.assertIn('已收到项目资料分析任务', result.result_summary)

    def test_wf02_inputs_get_default_knowledge_query(self):
        from tests.test_stage1_ai_tasks import FakeDifyClient, ok_result
        from web.services.ai_task_service import create_task, process_next_task

        with self.app.app_context():
            task = create_task(
                self.project_id,
                self.owner_id,
                '资料完整性检查',
                'WF-02输入测试',
                input_payload={'project_id': self.project_id},
                workflow_code='wf-02-completeness-check',
            )
            fake = FakeDifyClient([ok_result({'summary': '检查完成'})])
            result = process_next_task(client=fake)
            self.assertEqual(result.status, '已完成')
            self.assertIn('knowledge_query', fake.calls[0]['inputs'])

    def test_wf03_inputs_get_default_knowledge_query(self):
        from tests.test_stage1_ai_tasks import FakeDifyClient, ok_result
        from web.services.ai_task_service import create_task, process_next_task

        with self.app.app_context():
            task = create_task(
                self.project_id,
                self.owner_id,
                '政策与标准研究',
                'WF-03输入测试',
                input_payload={'project_id': self.project_id, 'project_region': '河北省邯郸市', 'project_industry': '消防'},
                workflow_code='wf-03-policy-standard-research',
            )
            fake = FakeDifyClient([ok_result({'summary': '检索完成'})])
            result = process_next_task(client=fake)
            self.assertEqual(result.status, '已完成')
            inputs = fake.calls[0]['inputs']
            self.assertIn('knowledge_query', inputs)
            self.assertEqual(inputs['project_region'], '河北省邯郸市')

    def test_wf_fact_extracts_pending_facts_with_source(self):
        from tests.test_stage1_ai_tasks import FakeDifyClient, ok_result
        from web.services.ai_task_service import create_task, process_next_task

        file_id = self._add_attachment('建设方案.docx', self._write_docx)
        with self.app.app_context():
            parse_task = parse_attachment(file_id)
            payload = {
                'summary': '<think>内部推理</think>' + (
                    '{"facts":['
                    '{"fact_type":"投资","fact_name":"总投资","fact_value":"120","unit":"万元",'
                    '"source_file":"建设方案.docx","source_location":"表格 1 行 1"},'
                    '{"fact_type":"工期","fact_name":"建设工期","fact_value":"6","unit":"个月",'
                    '"source_file":"建设方案.docx","source_location":"第 2 段"}'
                    ']}'
                )
            }
            task = create_task(
                self.project_id,
                self.owner_id,
                '项目事实提取',
                'WF-FACT测试',
                input_payload={'project_id': self.project_id},
                workflow_code='wf-fact-extraction',
            )
            fake = FakeDifyClient([ok_result(payload)])
            result = process_next_task(client=fake)
            self.assertEqual(result.status, '已完成')
            facts = ProjectFact.query.filter_by(extraction_task_id=result.id).all()
            self.assertEqual(len(facts), 2)
            for fact in facts:
                self.assertEqual(fact.verification_status, '待确认')
                self.assertEqual(fact.source_file_id, file_id)
                self.assertEqual(fact.parse_task_id, parse_task.id)
            self.assertEqual({fact.fact_name for fact in facts}, {'总投资', '建设工期'})
            self.assertIn('表格 1 行 1', {fact.source_location for fact in facts})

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

    def _make_synthetic_ocr_image(self, tmpdir):
        try:
            import pytesseract
            from PIL import ImageDraw, ImageFont
            from web.services.document_parser import _configure_ocr

            _configure_ocr(pytesseract)
            pytesseract.get_tesseract_version()
            lang, config = _configure_ocr(pytesseract)
        except Exception as error:
            self.skipTest(f'本机 OCR 不可用：{error}')
        font_path = next((path for path in (
            r'C:\Windows\Fonts\msyh.ttc',
            r'C:\Windows\Fonts\simhei.ttf',
            '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
            '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
        ) if os.path.isfile(path)), None)
        if not font_path:
            self.skipTest('没有可用于合成测试的中文字体')
        image = Image.new('RGB', (1200, 360), 'white')
        draw = ImageDraw.Draw(image)
        draw.text((40, 30), '可行性研究报告', font=ImageFont.truetype(font_path, 46), fill='black')
        draw.text((40, 140), '项目总投资120万元，建设工期6个月', font=ImageFont.truetype(font_path, 36), fill='black')
        path = os.path.join(tmpdir, 'synthetic-ocr.png')
        image.save(path)
        probe = pytesseract.image_to_string(image, lang=lang, config=config)
        if '可行性' not in probe or '120' not in probe:
            self.skipTest('本机 Tesseract 中文语言包不可用或识别效果不足')
        return path

    def test_local_ocr_recognizes_synthetic_chinese_image(self):
        from web.services.document_parser import parse_file

        with tempfile.TemporaryDirectory(prefix='xmglxtv5-ocr-') as tmpdir:
            path = self._make_synthetic_ocr_image(tmpdir)
            result = parse_file(path)
            self.assertEqual(result['parser_type'], 'ocr')
            self.assertFalse(result['needs_ocr'])
            self.assertIn('可行性', result['text'])
            self.assertIn('120', result['text'])

    def test_local_ocr_recognizes_synthetic_scanned_pdf(self):
        from web.services.document_parser import parse_file

        with tempfile.TemporaryDirectory(prefix='xmglxtv5-ocr-') as tmpdir:
            image_path = self._make_synthetic_ocr_image(tmpdir)
            pdf_path = os.path.join(tmpdir, 'synthetic-scan.pdf')
            pdf = pymupdf.open()
            page = pdf.new_page(width=595, height=842)
            page.insert_image(pymupdf.Rect(30, 60, 565, 760), filename=image_path)
            pdf.save(pdf_path)
            pdf.close()
            result = parse_file(pdf_path)
            self.assertEqual(result['parser_type'], 'pdf-ocr')
            self.assertFalse(result['needs_ocr'])
            self.assertIn('120', result['text'])
            self.assertIn(1, result['structured']['ocr_pages'])


if __name__ == '__main__':
    unittest.main()

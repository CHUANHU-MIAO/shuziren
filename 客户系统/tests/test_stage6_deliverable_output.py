"""阶段 6 第二期：成果输出线测试（REPORT-001 §9.4/§9.5/§10.2）。

覆盖：
1. 正式模板套版（§9.4）：正文节页眉含报告名、页脚含 PAGE 域、
   标题页后含 TOC 自动目录域（instrText，不含"右键更新目录"操作提示）、封面中文日期
   （对齐 seal_engine.build_cover_page：二〇二六年十二月）；
2. 章节内容表格渲染：markdown 管道表格（含 |---| 分隔行）渲染为
   Table Grid 表格，单元格内容与表头加粗可校验；
3. PDF 成果生成（§9.5）：Word→PDF 转换落库 pdf_path、%PDF 头与
   文件大小>0 基础检查结果记入 generation_log
   （SOFFICE 不存在或不可执行则跳过本项）；
4. 归档状态流转（§10.2 系统内部分）：已生成→已归档、归档时间/操作人
   记入 generation_log、重复归档 400、报告整体状态不变。
凭据全部运行时 secrets 随机生成，源码不含任何凭据字面量。
"""

import datetime
import json
import os
import secrets
import shutil
import tempfile
import unittest


def _make_test_credentials():
    return {
        'initial_password': 'Rev-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
        'token': 'svc-' + secrets.token_urlsafe(24),
    }


CRED = _make_test_credentials()


def _soffice_usable():
    """LibreOffice 可用性：SOFFICE 路径存在（Windows）或在 PATH（Linux）。"""
    try:
        from web.services.seal_engine import SOFFICE
    except Exception:
        return False
    if os.name == 'nt':
        return os.path.isfile(SOFFICE)
    return shutil.which(SOFFICE) is not None


class DeliverableOutputTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage6p2-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name + '/s6p2.db'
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
            user = User.query.filter_by(username='s6p2-engineer').first()
            if user is None:
                user = User(username='s6p2-engineer', role='engineer')
                user.set_password(CRED['initial_password'])
                user.last_active_time = datetime.datetime.utcnow()
                db.session.add(user)
                db.session.commit()
            cls.user_id = user.id
            project = Project(name='阶段6第二期测试项目', user_id=user.id, is_valid=1)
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
        self._login_as('engineer')

    def _login_as(self, role):
        self.client.get('/auth/logout')
        self.client.post('/auth/login', data={'username': 's6p2-%s' % role,
                                              'password': CRED['initial_password']})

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
                leaves.append(chapter['id'])
        self.assertTrue(leaves)
        return leaves

    def _approve_section(self, section_id, content):
        """人工全流程：落版本 → 待人工审核 → 审核通过。"""
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': content,
                                      'source_reference': [
                                          {'type': 'fact', 'ref_id': 1,
                                           'label': '项目基础信息表'}]})
        self.assertEqual(resp.status_code, 201)
        version_id = resp.get_json()['data']['id']
        resp = self.client.post('/api/ai/sections/%d/status' % section_id,
                                json={'section_status': '待人工审核'})
        self.assertEqual(resp.status_code, 200)
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                % (section_id, version_id),
                                json={'review_result': '通过',
                                      'review_comment': '阶段6第二期测试审核'})
        self.assertEqual(resp.status_code, 200)

    def _approve_all_with_content(self, report_id, content_template):
        for section_id in self._leaf_sections(report_id):
            self._approve_section(section_id,
                                  content_template.format(code=section_id))

    def _approve_all(self, report_id):
        self._approve_all_with_content(
            report_id,
            '## 小节内容\n本节为阶段6第二期成果输出线验证内容（章节 {code}）。')

    def _generate(self, report_id):
        resp = self.client.post('/api/ai/reports/%d/deliverables' % report_id,
                                json={'note': '阶段6第二期验证'})
        self.assertEqual(resp.status_code, 201)
        return resp.get_json()['data']

    def _deliverable_word_path(self, word_relative):
        from web.config import Config
        return os.path.join(Config.BASEDIR, 'instance', 'deliverables',
                            word_relative)

    def _read_generation_log(self, deliverable_id):
        with self.app.app_context():
            from web.extensions import db
            from web.report_models import ReportDeliverable
            row = db.session.get(ReportDeliverable, deliverable_id)
            return json.loads(row.generation_log)

    # ---- 正式模板套版（REPORT-001 §9.4） ----

    def test_word_template_header_footer_toc_and_chinese_date(self):
        report_id = self._new_report('模板套版验证报告')
        self._approve_all(report_id)
        data = self._generate(report_id)

        from docx import Document
        from docx.oxml.ns import qn
        document = Document(self._deliverable_word_path(data['word_path']))

        # 页眉：报告名（§9.4 页眉页脚正确）
        header_text = '\n'.join(p.text for p in document.sections[0].header.paragraphs)
        self.assertIn('模板套版验证报告', header_text)

        # 页脚：PAGE 域（§9.4 页码正确）
        footer_xml = document.sections[0].footer.paragraphs[0]._p.xml
        self.assertIn('PAGE', footer_xml)
        self.assertIn('fldChar', footer_xml)

        # 自动目录域（§9.4 自动目录可更新）：instrText 含 TOC 开关
        body_xml = document.element.body.xml
        self.assertIn(r'TOC \o "1-3"', body_xml)
        full_text = '\n'.join(p.text for p in document.paragraphs)
        # 阶段7 版式整改：保留 TOC 域，但不再输出操作提示/占位说明
        self.assertNotIn('右键更新目录', full_text)
        self.assertNotIn('目录为自动域', full_text)

        # 封面中文日期（对齐 seal_engine.build_cover_page：二〇二六年十二月）
        today = datetime.date.today()
        digits = '〇一二三四五六七八九'
        year = ''.join(digits[int(c)] for c in str(today.year))
        if today.month == 10:
            month = '十'
        elif today.month == 11:
            month = '十一'
        elif today.month == 12:
            month = '十二'
        else:
            month = digits[today.month]
        self.assertIn('%s年%s月' % (year, month), full_text)

    # ---- 章节内容表格渲染（REPORT-001 §9.4 表格格式正常） ----

    def test_markdown_pipe_table_rendered_as_docx_table(self):
        report_id = self._new_report('表格渲染验证报告')
        table_content = (
            '## 项目概况表\n'
            '| 项目 | 内容 |\n'
            '|---|---|\n'
            '| 建设地点 | 测试市高新区 |\n'
            '| 总投资 | 10000 万元 |\n'
            '正文段落收尾。'
        )
        self._approve_all_with_content(report_id, table_content)
        data = self._generate(report_id)

        from docx import Document
        document = Document(self._deliverable_word_path(data['word_path']))
        self.assertGreaterEqual(len(document.tables), 1)
        table = document.tables[0]
        self.assertEqual(table.style.name, 'Table Grid')
        first_row = [cell.text for cell in table.rows[0].cells]
        self.assertEqual(first_row, ['项目', '内容'])
        all_cells = [cell.text for row in table.rows for cell in row.cells]
        self.assertIn('建设地点', all_cells)
        self.assertIn('10000 万元', all_cells)
        # 表格不应破坏正文段落渲染
        full_text = '\n'.join(p.text for p in document.paragraphs)
        self.assertIn('正文段落收尾。', full_text)

    # ---- 父子章节内容去重（阶段7：父章节只渲染导语） ----

    def test_parent_section_renders_lede_only(self):
        report_id = self._new_report('父子去重验证报告')
        # 给每个父章节落版本：导语 + 子章节全文复制（批量生成的既有形态）
        with self.app.app_context():
            from web.extensions import db
            from web.report_models import ReportSection, ReportSectionVersion
            chapters = ReportSection.query.filter_by(
                report_id=report_id, parent_section_id=None).all()
            self.assertTrue(chapters)
            for chapter in chapters:
                lede = '## %s %s\n本章导语去重验证内容（章节 %s）。' % (
                    chapter.section_code, chapter.section_title,
                    chapter.section_code)
                dup = lede + '\n### %s.1 复制标题\n父章重复内容标记XYZ不应出现在成果中。' \
                    % chapter.section_code
                db.session.add(ReportSectionVersion(
                    section_id=chapter.id, version_number=1,
                    content=dup, content_format='markdown',
                    source_reference='[]'))
                db.session.commit()
                chapter.current_version_id = ReportSectionVersion.query.filter_by(
                    section_id=chapter.id).order_by(
                    ReportSectionVersion.id.desc()).first().id
                db.session.commit()
        self._approve_all(report_id)
        data = self._generate(report_id)

        from docx import Document
        document = Document(self._deliverable_word_path(data['word_path']))
        full_text = '\n'.join(p.text for p in document.paragraphs)
        # 导语保留
        self.assertIn('本章导语去重验证内容', full_text)
        # 父章内复制的子章内容不渲染
        self.assertNotIn('父章重复内容标记XYZ', full_text)

    # ---- PDF 成果生成（REPORT-001 §9.5） ----

    @unittest.skipIf(not _soffice_usable(), '本机无 LibreOffice（SOFFICE 不可用），跳过 PDF 转换测试')
    def test_pdf_conversion_and_basic_check(self):
        report_id = self._new_report('PDF转换验证报告')
        self._approve_all(report_id)
        data = self._generate(report_id)
        deliverable_id = data['id']

        resp = self.client.post('/api/ai/reports/%d/deliverables/%d/pdf'
                                % (report_id, deliverable_id))
        self.assertEqual(resp.status_code, 200)
        pdf_data = resp.get_json()['data']
        self.assertIsNotNone(pdf_data['pdf_path'])
        self.assertNotEqual(pdf_data['pdf_path'], pdf_data['word_path'])

        # §9.5 程序化基础检查：%PDF 头、文件大小>0，结果记入 generation_log
        absolute = self._deliverable_word_path(pdf_data['pdf_path'])
        self.assertTrue(os.path.isfile(absolute))
        with open(absolute, 'rb') as handle:
            self.assertTrue(handle.read(5).startswith(b'%PDF'))
        self.assertGreater(os.path.getsize(absolute), 0)
        log = self._read_generation_log(deliverable_id)
        self.assertTrue(log['pdf_check']['ok'])
        self.assertTrue(log['pdf_check']['pdf_header_ok'])
        self.assertGreater(log['pdf_check']['pdf_size'], 0)
        self.assertIn('pdf_file', log)
        self.assertIn('pdf_converted_at', log)

        # PDF 下载：转换后可下载（附件、PDF 内容头）
        resp = self.client.get('/api/ai/reports/%d/deliverables/%d/pdf/download'
                               % (report_id, deliverable_id))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data.startswith(b'%PDF'))
        self.assertIn('.pdf', resp.headers.get('Content-Disposition', ''))

    @unittest.skipIf(not _soffice_usable(), '本机无 LibreOffice（SOFFICE 不可用），跳过 PDF 下载测试')
    def test_pdf_download_requires_conversion(self):
        """未转换 PDF 时下载返回 404（明确报错而非空白文件）。"""
        report_id = self._new_report('PDF下载前置验证报告')
        self._approve_all(report_id)
        data = self._generate(report_id)
        resp = self.client.get('/api/ai/reports/%d/deliverables/%d/pdf/download'
                               % (report_id, data['id']))
        self.assertEqual(resp.status_code, 404)
        self.assertIn('尚未转换', resp.get_json()['error'])

    @unittest.skipIf(_soffice_usable(), '本机有 LibreOffice，跳过"SOFFICE 不可用"分支测试')
    def test_pdf_clear_error_when_soffice_unavailable(self):
        """§9.5：LibreOffice 不可用时返回明确错误（503），不落 pdf_path。"""
        report_id = self._new_report('PDF不可用分支验证报告')
        self._approve_all(report_id)
        data = self._generate(report_id)
        resp = self.client.post('/api/ai/reports/%d/deliverables/%d/pdf'
                                % (report_id, data['id']))
        self.assertEqual(resp.status_code, 503)
        self.assertIn('LibreOffice', resp.get_json()['error'])

    # ---- 归档状态流转（REPORT-001 §10.2 系统内部分） ----

    def test_archive_flow_and_idempotent_rejection(self):
        report_id = self._new_report('归档流转验证报告')
        # 归档前记录报告整体状态，验证归档不改报告状态机（§4.1）
        detail = self.client.get('/api/ai/reports/%d' % report_id).get_json()
        status_before = detail['data']['report']['report_status']

        self._approve_all(report_id)
        data = self._generate(report_id)
        deliverable_id = data['id']
        self.assertEqual(data['deliverable_status'], '已生成')

        resp = self.client.patch('/api/ai/reports/%d/deliverables/%d/archive'
                                 % (report_id, deliverable_id))
        self.assertEqual(resp.status_code, 200)
        archived = resp.get_json()['data']
        self.assertEqual(archived['deliverable_status'], '已归档')
        self.assertIsNotNone(archived['archived_at'])

        # 归档时间/操作人记入 generation_log（§10.3 保留操作记录）
        log = self._read_generation_log(deliverable_id)
        self.assertIn('archived_at', log)
        self.assertEqual(log['archived_by'], self.user_id)

        # 重复归档：400 幂等拒绝
        resp = self.client.patch('/api/ai/reports/%d/deliverables/%d/archive'
                                 % (report_id, deliverable_id))
        self.assertEqual(resp.status_code, 400)
        self.assertIn('已归档', resp.get_json()['error'])

        # 列表口径可见归档状态
        resp = self.client.get('/api/ai/reports/%d/deliverables' % report_id)
        rows = resp.get_json()['data']
        target = [r for r in rows if r['id'] == deliverable_id][0]
        self.assertEqual(target['deliverable_status'], '已归档')

        # 报告整体状态不变（归档只是成果级登记，REPORT-001 §4.1）
        detail = self.client.get('/api/ai/reports/%d' % report_id).get_json()
        self.assertEqual(detail['data']['report']['report_status'], status_before)

    def test_archive_nonexistent_deliverable(self):
        report_id = self._new_report('归档不存在成果验证')
        resp = self.client.patch('/api/ai/reports/%d/deliverables/999999/archive'
                                 % report_id)
        self.assertEqual(resp.status_code, 404)

    def test_pdf_nonexistent_deliverable(self):
        report_id = self._new_report('PDF不存在成果验证')
        resp = self.client.post('/api/ai/reports/%d/deliverables/999999/pdf'
                                % report_id)
        self.assertEqual(resp.status_code, 404)

    # ---- 成果废止（REPORT-001 §10.3 修订前置） ----

    def test_void_flow_unlocks_protection_and_keeps_files(self):
        """废止：解除保护、文件保留、记录留痕、重复废止 409、非创建者 403。"""
        from web.models import User
        report_id = self._new_report('成果废止验证报告')
        self._approve_all(report_id)
        data = self._generate(report_id)
        deliverable_id = data['id']

        # 废止前：成果保护生效（已生成状态）
        from web.services import deliverable_service
        with self.app.app_context():
            self.assertTrue(deliverable_service.has_active_deliverable(report_id))

        word_absolute = self._deliverable_word_path(data['word_path'])
        self.assertTrue(os.path.isfile(word_absolute))

        # 非创建者（访客）→ 403
        other = User(username='s6p2-voidvisitor', role='visitor')
        other.set_password(CRED['initial_password'])
        from web.extensions import db
        with self.app.app_context():
            db.session.add(other)
            db.session.commit()
        self._login_as('voidvisitor')
        resp = self.client.post('/api/ai/reports/%d/deliverables/%d/void'
                                % (report_id, deliverable_id),
                                json={'note': '访客不应能废止'})
        self.assertEqual(resp.status_code, 403)

        # 创建者废止：200、状态已废止、日志留痕
        self._login_as('engineer')
        resp = self.client.post('/api/ai/reports/%d/deliverables/%d/void'
                                % (report_id, deliverable_id),
                                json={'note': '质量修订轮次：解除保护'})
        self.assertEqual(resp.status_code, 200)
        voided = resp.get_json()['data']
        self.assertEqual(voided['deliverable_status'], '已废止')

        # 废止后：成果保护解除
        with self.app.app_context():
            self.assertFalse(deliverable_service.has_active_deliverable(report_id))

        # 操作记录（§10.3）：废止人/时间/备注记入 generation_log
        log = self._read_generation_log(deliverable_id)
        self.assertIn('void', log)
        self.assertEqual(log['void']['voided_by'], self.user_id)
        self.assertEqual(log['void']['note'], '质量修订轮次：解除保护')
        self.assertIn('voided_at', log['void'])

        # 文件保留（只增不改）：Word 文件仍存在
        self.assertTrue(os.path.isfile(word_absolute))

        # 重复废止：409
        resp = self.client.post('/api/ai/reports/%d/deliverables/%d/void'
                                % (report_id, deliverable_id))
        self.assertEqual(resp.status_code, 409)
        self.assertIn('已废止', resp.get_json()['error'])

        # 已废止成果仍可下载（文件保留，仅供追溯）
        resp = self.client.get('/api/ai/reports/%d/deliverables/%d/download'
                               % (report_id, deliverable_id))
        self.assertEqual(resp.status_code, 200)

    def test_void_nonexistent_deliverable(self):
        report_id = self._new_report('废止不存在成果验证')
        resp = self.client.post('/api/ai/reports/%d/deliverables/999999/void'
                                % report_id)
        self.assertEqual(resp.status_code, 404)


if __name__ == '__main__':
    unittest.main()

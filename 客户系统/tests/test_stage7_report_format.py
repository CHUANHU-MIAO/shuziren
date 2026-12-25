"""阶段 7：正式 Word 报告版式与正文清洁回归（合成数据）。

覆盖：
1. 页面与样式：A4、参考报告边距；Normal 宋体 14pt/两端对齐/首行缩进
   32.15pt/固定行距 30pt/段后 0；Heading1 16pt 加粗居中，Heading2/3/4
   宋体 14pt 加粗；标题不使用模板默认 Calibri/蓝色主题字体；
2. 标题层级与去重：章节按编号层级映射（1→H1、1.1→H2、1.1.1→H3、
   1.1.1.1→H4），Markdown 重复章标题不重复渲染，其他子标题按相对层级映射，
   章节按编号数值顺序输出（1、1.1、1.2、2、3…）；
3. 正文清洁（仅影响 Word，不改数据库版本）：
   - 来源标记/来源引用清单不进入正文，但 source_reference 仍保留在数据库；
   - 待确认事项整节（Markdown 标题或普通行标题）跳过；
   - 含过程话术的句子删除，同一行/段中不含过程词的真实句子保留；
   - 表格单元格清洁、全空行丢弃、真实表格仍渲染为 docx Table；
   - 封面不出现内部模板版本号，TOC 域保留但无"右键更新目录"等提示。
全部样例为合成文本，不含真实客户资料；测试使用临时 SQLite 与临时目录。
"""

import datetime
import json
import os
import secrets
import tempfile
import unittest

from web.services import report_document_cleaner as cleaner


def _make_test_credentials():
    return {
        'initial_password': 'Rev-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
        'token': 'svc-' + secrets.token_urlsafe(24),
    }


CRED = _make_test_credentials()

REPORT_NAME = '合成版式验证报告'
REPORT_TYPE = '可行性研究报告'
SOURCE_LABEL = '合成来源引用标签'

FORBIDDEN_IN_WORD = (
    '【已有事实】', '【AI分析】', '【外部资料】', '【来源引用】',
        '待确认', '待建设单位确认', '资料未提供', '暂无法列示', '未记载', '核验状态',
    '未提供', '待明确',
    '任务授权材料', '检索资料', '须由项目单位提供证明材料',
    '需由项目单位提供', '右键更新目录', '目录为自动域',
    '（已确认）', '（项目事实待确认）', SOURCE_LABEL,
)


def _all_document_text(document):
    """正文段落 + 表格单元格 + 页眉页脚的全部可见文字。"""
    chunks = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                chunks.append(cell.text)
    for section in document.sections:
        chunks.extend(p.text for p in section.header.paragraphs)
        chunks.extend(p.text for p in section.footer.paragraphs)
    return '\n'.join(chunks)


# 合成章节正文：键为 section_code，值为 (章节标题, Markdown 正文, 是否叶子)
SYNTHETIC_SECTIONS = {
    '1': ('概述', '\n'.join([
        '# 1 概述',
        '【已有事实】合成测试区概述导语保留。',
        '项目位于合成测试新区。项目投资来源待确认。建设工期 24 个月。',
        '## 编制说明',
        '本报告依据合成资料编制。',
        '## 1.1 项目概况',
        '子章节复制内容不应出现。',
    ]), False),
    '1.1': ('项目概况', '\n'.join([
        '### 1.1 项目概况',
        '【已有事实】合成测试区概况句保留。',
        '待确认：投资来源待确认。合成测试区总投资 10000 万元（项目事实待确认）。'
        '建设工期 24 个月（已确认）。具体运营模式待建设单位确认。',
        '## 建设内容',
        '【AI分析】建设内容分析句保留。',
        '资料未提供历史数据，暂无法列示。建设床位 200 张。',
        '## 待确认事项',
        '待确认事项清单内容不应出现。',
        '### 嵌套说明',
        '嵌套待确认内容不应出现。',
        '## 后续安排',
        '【外部资料】后续运营由合成机构负责。核验状态为"待确认"。'
        '运营期限 20 年。',
    ]), True),
    '1.2': ('项目单位概况', '\n'.join([
        '# 1.2 项目单位概况',
        '单位基本情况真实句保留。',
        '| 项目 | 内容 |',
        '|---|---|',
        '| 单位名称 | 合成单位（已确认） |',
        '| 联系信息 | 待确认 |',
        '| 历史沿革 | 资料未提供 |',
        '| 成立年份 | 2001 年 |',
        '| 待确认 | 待确认 |',
    ]), True),
    '1.3': ('编制依据', '\n'.join([
        '编制依据首句保留。',
        '**待确认事项**',
        '- 普通列表待确认条目不应出现。',
        '待确认事项清单',
        '第二段待确认不应出现。',
    ]), True),
    '2': ('研究结论', '\n'.join([
        '# 2 研究结论',
        '结论真实句保留。',
    ]), True),
    '3': ('附表', '', False),
    '3.1': ('附表一', '', False),
    '3.1.1': ('附表说明', '', False),
    '3.1.1.1': ('明细', '\n'.join([
        '明细数据真实句保留。',
    ]), True),
}

PARENT_BY_CODE = {
    '1': None,
    '1.1': '1',
    '1.2': '1',
    '1.3': '1',
    '2': None,
    '3': None,
    '3.1': '3',
    '3.1.1': '3.1',
    '3.1.1.1': '3.1.1',
}

LEAF_CODES = ('1.1', '1.2', '1.3', '2', '3.1.1.1')


class ReportCleanerUnitTest(unittest.TestCase):
    """纯函数单测：不依赖 Flask/数据库。"""

    def test_strip_source_marks_keeps_real_text(self):
        text = ('【已有事实】合成事实句保留。'
                '【AI分析】合成分析句保留。'
                '【外部资料】合成资料句保留。'
                '【待确认】合成说明。')
        cleaned = cleaner.strip_source_marks(text)
        for mark in ('【已有事实】', '【AI分析】', '【外部资料】', '【待确认】'):
            self.assertNotIn(mark, cleaned)
        self.assertIn('合成事实句保留。', cleaned)
        self.assertIn('合成分析句保留。', cleaned)
        self.assertIn('合成资料句保留。', cleaned)

    def test_process_sentences_removed_but_real_sentences_kept(self):
        text = ('项目位于合成测试新区。'
                '项目投资来源待确认。'
                '资料未提供历史数据，暂无法列示。'
                '建设工期 24 个月（已确认）。'
                '核验状态为"待确认"。'
                '资金筹措方案待明确。'
                '项目未提供历史数据。'
                '运营期限 20 年。')
        cleaned = cleaner.clean_process_sentences(text)
        self.assertEqual(
            cleaned,
            '项目位于合成测试新区。建设工期 24 个月。运营期限 20 年。')
        for word in ('待确认', '资料未提供', '暂无法列示', '核验状态',
                     '已确认', '待明确', '未提供'):
            self.assertNotIn(word, cleaned)

    def test_process_sentence_deleted_with_semicolon_boundary(self):
        text = '投资来源均无记载；建设床位 200 张。'
        self.assertEqual(cleaner.clean_process_sentences(text),
                         '建设床位 200 张。')

    def test_pending_markdown_section_skips_nested_until_same_level(self):
        markdown = '\n'.join([
            '## 待确认事项',
            '待确认条目一。',
            '### 嵌套子标题',
            '嵌套待确认条目。',
            '## 下一节',
            '下一节真实内容保留。',
        ])
        cleaned = cleaner.clean_section_markdown(markdown)
        self.assertNotIn('待确认', cleaned)
        self.assertNotIn('嵌套待确认条目', cleaned)
        self.assertIn('## 下一节', cleaned)
        self.assertIn('下一节真实内容保留。', cleaned)

    def test_pending_plain_title_skips_until_next_heading(self):
        markdown = '\n'.join([
            '前文真实句保留。',
            '**待确认事项**',
            '- 过程条目一',
            '过程条目二',
            '## 后续小节',
            '后续真实内容保留。',
        ])
        cleaned = cleaner.clean_section_markdown(markdown)
        self.assertIn('前文真实句保留。', cleaned)
        self.assertNotIn('待确认', cleaned)
        self.assertNotIn('过程条目', cleaned)
        self.assertIn('## 后续小节', cleaned)
        self.assertIn('后续真实内容保留。', cleaned)

    def test_pending_title_with_numbering_and_list_title(self):
        for line in ('### 2.2.7 待确认事项', '## 10.2.3 待确认事项清单',
                     '**待确认事项**', '五、待确认事项', '待确认事项清单：'):
            self.assertTrue(cleaner.is_pending_section_title(line), line)
        self.assertTrue(cleaner.is_pending_plain_title('**待确认事项**'))
        self.assertTrue(cleaner.is_pending_plain_title('待确认事项清单'))
        # 含句末标点的普通叙述句不是整节标题
        self.assertFalse(cleaner.is_pending_plain_title(
            '待确认事项由项目单位负责。'))

    def test_inline_source_reference_block_removed(self):
        markdown = '\n'.join([
            '正文首句保留。',
            '【来源引用】',
            '· [knowledge] 合成资料条目',
            '· [file] 合成文件条目',
            '',
            '下一段真实内容保留。',
        ])
        cleaned = cleaner.clean_section_markdown(markdown)
        self.assertIn('正文首句保留。', cleaned)
        self.assertIn('下一段真实内容保留。', cleaned)
        self.assertNotIn('【来源引用】', cleaned)
        self.assertNotIn('合成资料条目', cleaned)
        self.assertNotIn('合成文件条目', cleaned)

    def test_cell_text_keeps_value_and_removes_process_annotation(self):
        self.assertEqual(cleaner.clean_cell_text('10000 万元（待确认）'),
                         '10000 万元')
        self.assertEqual(cleaner.clean_cell_text('合成单位（已确认）'), '合成单位')
        self.assertEqual(cleaner.clean_cell_text('待确认'), '')
        self.assertEqual(cleaner.clean_cell_text('【已有事实】合成数值'), '合成数值')
        self.assertEqual(cleaner.clean_cell_text('资料未提供'), '')

    def test_duplicate_heading_matches_code_and_title(self):
        self.assertTrue(cleaner.is_duplicate_section_heading(
            '### 1.1 项目概况', '1.1', '项目概况'))
        self.assertTrue(cleaner.is_duplicate_section_heading(
            '# 1 概述', '1', '概述'))
        self.assertTrue(cleaner.is_duplicate_section_heading(
            '项目概况', '1.1', '项目概况'))
        self.assertTrue(cleaner.is_duplicate_section_heading(
            '1.1、项目概况', '1.1', '项目概况'))
        self.assertFalse(cleaner.is_duplicate_section_heading(
            '## 建设内容', '1.1', '项目概况'))
        self.assertFalse(cleaner.is_duplicate_section_heading(
            '### 1.1.1 子节标题', '1.1', '项目概况'))

    def test_clean_heading_text_removes_qualifier_or_whole_heading(self):
        self.assertEqual(cleaner.clean_heading_text('项目概况（待确认）'),
                         '项目概况')
        self.assertEqual(cleaner.clean_heading_text('【AI分析】建设内容'),
                         '建设内容')
        self.assertEqual(cleaner.clean_heading_text('资料未提供'), '')


class ReportWordFormatTest(unittest.TestCase):
    """端到端生成合成报告并用 python-docx 检查版式/清洁/数据保留。"""

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(
            prefix='xmglxtv5-stage7-fmt-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + cls._tempdir.name + '/s7fmt.db')
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = CRED['initial_password']
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = CRED['token']

        from web.app import create_app
        cls.app = create_app()
        cls.app.config['TESTING'] = True

        from web.extensions import db
        from web.models import Project, User
        with cls.app.app_context():
            user = User(username='s7fmt-engineer', role='engineer')
            user.set_password(CRED['initial_password'])
            user.last_active_time = datetime.datetime.utcnow()
            db.session.add(user)
            db.session.commit()
            cls.user_id = user.id
            project = Project(name='合成版式验证项目', user_id=user.id,
                              is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.project_id = project.id

            from web.report_models import (
                Report, ReportDeliverable, ReportSection,
                ReportSectionVersion,
            )
            report = Report(
                project_id=project.id,
                report_name=REPORT_NAME,
                report_type=REPORT_TYPE,
                template_type='government',
                template_version='304号-2023',
                report_status='编制中',
                current_version='R1',
                responsible_user_id=user.id,
            )
            db.session.add(report)
            db.session.commit()
            cls.report_id = report.id

            sections_by_code = {}
            for order, (code, (_title, content, _is_leaf)) in enumerate(
                    SYNTHETIC_SECTIONS.items(), start=1):
                parent_code = PARENT_BY_CODE[code]
                parent = sections_by_code.get(parent_code)
                section = ReportSection(
                    project_id=project.id,
                    report_id=report.id,
                    parent_section_id=parent.id if parent is not None else None,
                    section_code=code,
                    section_title=_title,
                    section_order=order,
                    section_status='编制中',
                )
                db.session.add(section)
                db.session.flush()
                sections_by_code[code] = section
                if content:
                    version = ReportSectionVersion(
                        section_id=section.id,
                        version_number=1,
                        content=content,
                        content_format='markdown',
                        source_reference=json.dumps(
                            [{'type': 'file', 'ref_id': 1,
                              'label': SOURCE_LABEL}],
                            ensure_ascii=False),
                    )
                    db.session.add(version)
                    db.session.flush()
                    section.current_version_id = version.id
                if code in LEAF_CODES:
                    section.section_status = '已审核'
            db.session.commit()
            cls.original_content_by_code = {
                code: content
                for code, (_title, content, _leaf) in SYNTHETIC_SECTIONS.items()
                if content
            }
            cls.section_ids_by_code = {
                code: section.id for code, section in sections_by_code.items()}

            from web.services import deliverable_service
            deliverable = deliverable_service.generate_report_deliverable(
                report.id, created_by=user.id, note='合成版式验证生成')
            cls.deliverable_id = deliverable.id
            cls.word_path = deliverable.word_path
            cls.generation_log = json.loads(deliverable.generation_log)

        from docx import Document
        cls.document = Document(os.path.join(
            Config.BASEDIR, 'instance', 'deliverables', cls.word_path))
        cls.full_text = _all_document_text(cls.document)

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

    # ---- 页面与样式 ----

    def test_page_is_a4_with_reference_margins(self):
        self.assertEqual(len(self.document.sections), 1)
        section = self.document.sections[0]
        # 以 twips 断言（Word 文档的存储单位，重开文档后不再有 EMU 取整误差）
        # A4 11906×16838 twips；参考报告边距：上下 1440、左 1814、右 1463 twips
        self.assertEqual(section.page_width.twips, 11906)
        self.assertEqual(section.page_height.twips, 16838)
        self.assertEqual(section.top_margin.twips, 1440)
        self.assertEqual(section.bottom_margin.twips, 1440)
        self.assertEqual(section.left_margin.twips, 1814)
        self.assertEqual(section.right_margin.twips, 1463)
        # 对应厘米：21×29.7cm、上下 2.54cm、左 3.2cm、右 2.58cm
        self.assertAlmostEqual(section.left_margin.cm, 3.2, places=2)
        self.assertAlmostEqual(section.right_margin.cm, 2.58, places=2)
        self.assertAlmostEqual(section.top_margin.cm, 2.54, places=2)

    def test_normal_style_matches_reference(self):
        from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
        from docx.oxml.ns import qn
        style = self.document.styles['Normal']
        self.assertEqual(style.font.name, '宋体')
        rfonts = style.element.rPr.rFonts
        self.assertEqual(rfonts.get(qn('w:eastAsia')), '宋体')
        self.assertEqual(rfonts.get(qn('w:ascii')), '宋体')
        self.assertEqual(rfonts.get(qn('w:hAnsi')), '宋体')
        self.assertEqual(style.font.size.pt, 14)
        pf = style.paragraph_format
        self.assertEqual(pf.alignment, WD_ALIGN_PARAGRAPH.JUSTIFY)
        self.assertAlmostEqual(pf.first_line_indent.pt, 32.15, places=2)
        self.assertEqual(pf.line_spacing_rule, WD_LINE_SPACING.EXACTLY)
        self.assertEqual(pf.line_spacing.pt, 30)
        self.assertEqual(pf.space_before.pt, 0)
        self.assertEqual(pf.space_after.pt, 0)

    def test_heading_styles_are_song_black_not_theme_blue(self):
        from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
        from docx.oxml.ns import qn
        expected = {
            1: (16, WD_ALIGN_PARAGRAPH.CENTER),
            2: (14, WD_ALIGN_PARAGRAPH.LEFT),
            3: (14, WD_ALIGN_PARAGRAPH.LEFT),
            4: (14, WD_ALIGN_PARAGRAPH.LEFT),
        }
        for level, (size_pt, alignment) in expected.items():
            style = self.document.styles['Heading %d' % level]
            self.assertEqual(style.font.name, '宋体', level)
            self.assertEqual(style.font.size.pt, size_pt, level)
            self.assertTrue(style.font.bold, level)
            self.assertFalse(style.font.italic, level)
            self.assertEqual(str(style.font.color.rgb), '000000', level)
            rfonts = style.element.rPr.rFonts
            self.assertEqual(rfonts.get(qn('w:eastAsia')), '宋体', level)
            self.assertIsNone(rfonts.get(qn('w:asciiTheme')), level)
            self.assertIsNone(rfonts.get(qn('w:eastAsiaTheme')), level)
            pf = style.paragraph_format
            self.assertEqual(pf.alignment, alignment, level)
            self.assertEqual(pf.first_line_indent.pt, 0, level)
            self.assertEqual(pf.line_spacing_rule, WD_LINE_SPACING.EXACTLY,
                             level)
            self.assertEqual(pf.line_spacing.pt, 30, level)

    def test_body_runs_do_not_override_style_font(self):
        body = [p for p in self.document.paragraphs
                if p.style.name == 'Normal'
                and p.text == '建设床位 200 张。']
        self.assertEqual(len(body), 1)
        para = body[0]
        self.assertGreaterEqual(len(para.runs), 1)
        for run in para.runs:
            self.assertIsNone(run.font.name)
            rpr = run._element.rPr
            self.assertTrue(rpr is None or rpr.rFonts is None)

    # ---- 封面/目录/页眉页脚 ----

    def test_cover_has_no_internal_template_version_and_toc_has_no_hint(self):
        from web.services.deliverable_service import _chinese_date
        paragraphs = [p.text for p in self.document.paragraphs]
        self.assertEqual(paragraphs[0], REPORT_NAME)
        self.assertIn(REPORT_TYPE, paragraphs)
        self.assertIn(_chinese_date(), paragraphs)
        self.assertNotIn('304号-2023', self.full_text)
        self.assertNotIn('（304号-2023）', self.full_text)
        # TOC 域仍保留，但“目 录”标题之外的占位说明/更新提示已删除
        body_xml = self.document.element.body.xml
        self.assertIn(r'TOC \o "1-3"', body_xml)
        self.assertIn('目  录', paragraphs)
        self.assertNotIn('右键更新目录', self.full_text)
        self.assertNotIn('目录为自动域', self.full_text)
        self.assertNotIn('在 Word 中按 F9', self.full_text)
        # 页眉报告名 + 页脚 PAGE 域
        header_text = '\n'.join(
            p.text for p in self.document.sections[0].header.paragraphs)
        self.assertIn(REPORT_NAME, header_text)
        footer_xml = self.document.sections[0].footer.paragraphs[0]._p.xml
        self.assertIn('PAGE', footer_xml)
        self.assertIn('fldChar', footer_xml)
        # 模板版本仍保留在生成记录（仅封面不展示内部模板号）
        self.assertEqual(self.generation_log['template_version'], '304号-2023')

    # ---- 标题层级/去重/顺序 ----

    def _headings(self):
        return [(p.style.name, p.text) for p in self.document.paragraphs
                if p.style.name.startswith('Heading')]

    def test_heading_hierarchy_and_dedup(self):
        expected = [
            ('Heading 1', '1 概述'),
            ('Heading 3', '编制说明'),
            ('Heading 2', '1.1 项目概况'),
            ('Heading 4', '建设内容'),
            ('Heading 4', '后续安排'),
            ('Heading 2', '1.2 项目单位概况'),
            ('Heading 2', '1.3 编制依据'),
            ('Heading 1', '2 研究结论'),
            ('Heading 1', '3 附表'),
            ('Heading 2', '3.1 附表一'),
            ('Heading 3', '3.1.1 附表说明'),
            ('Heading 4', '3.1.1.1 明细'),
        ]
        self.assertEqual(self._headings(), expected)
        h1_texts = [text for style, text in self._headings()
                    if style == 'Heading 1']
        self.assertEqual(h1_texts, ['1 概述', '2 研究结论', '3 附表'])
        # 重复的章/节标题不产生同名重复标题
        texts = [text for _style, text in self._headings()]
        for title in ('1 概述', '1.1 项目概况', '1.2 项目单位概况', '2 研究结论'):
            self.assertEqual(texts.count(title), 1, title)
        self.assertNotIn('1.2 项目单位概况', [
            text for style, text in self._headings()
            if style == 'Heading 3'])

    # ---- 正文清洁 ----

    def test_word_contains_no_internal_process_wording(self):
        for word in FORBIDDEN_IN_WORD:
            self.assertNotIn(word, self.full_text, word)

    def test_real_sentences_kept_and_process_sentences_dropped(self):
        kept = [
            '合成测试区概述导语保留。',
            '项目位于合成测试新区。',
            '建设工期 24 个月。',
            '本报告依据合成资料编制。',
            '合成测试区概况句保留。',
            '建设内容分析句保留。',
            '建设床位 200 张。',
            '后续运营由合成机构负责。',
            '运营期限 20 年。',
            '单位基本情况真实句保留。',
            '编制依据首句保留。',
            '结论真实句保留。',
            '明细数据真实句保留。',
        ]
        for text in kept:
            self.assertIn(text, self.full_text, text)
        for removed in (
                '子章节复制内容不应出现', '待确认事项清单内容不应出现',
                '嵌套待确认内容不应出现', '普通列表待确认条目不应出现',
                '第二段待确认不应出现', '资料未提供历史数据',
                '核验状态为', '项目投资来源待确认', '投资来源待确认'):
            self.assertNotIn(removed, self.full_text, removed)
        # 同一行中的过程句删除后，真实句子仍独立成段保留（不整段丢弃）
        paragraphs = [p.text for p in self.document.paragraphs]
        self.assertIn('建设床位 200 张。', paragraphs)
        self.assertIn('建设工期 24 个月。', paragraphs)

    # ---- 表格 ----

    def test_tables_rendered_cleaned_with_empty_rows_dropped(self):
        self.assertEqual(len(self.document.tables), 1)
        table = self.document.tables[0]
        self.assertEqual(table.style.name, 'Table Grid')
        rows = [[cell.text for cell in row.cells] for row in table.rows]
        self.assertEqual(rows[0], ['项目', '内容'])
        self.assertEqual(rows[1], ['单位名称', '合成单位'])
        self.assertEqual(rows[2], ['联系信息', ''])
        self.assertEqual(rows[3], ['历史沿革', ''])
        self.assertEqual(rows[4], ['成立年份', '2001 年'])
        self.assertEqual(len(rows), 5)
        self.assertNotIn(['待确认', '待确认'], rows)
        flat = '\n'.join(cell for row in rows for cell in row)
        for word in ('【已有事实】', '【AI分析】', '待确认', '资料未提供',
                     '（已确认）'):
            self.assertNotIn(word, flat, word)
        # 表头加粗、字号 10.5pt、宋体由 Normal 样式继承；表格段落无首行缩进
        header_run = table.rows[0].cells[0].paragraphs[0].runs[0]
        self.assertTrue(header_run.font.bold)
        self.assertEqual(header_run.font.size.pt, 10.5)
        self.assertIsNone(header_run.font.name)
        body_run = table.rows[1].cells[0].paragraphs[0].runs[0]
        self.assertNotEqual(body_run.font.bold, True)
        self.assertEqual(body_run.font.size.pt, 10.5)
        cell_para = table.rows[1].cells[0].paragraphs[0]
        self.assertEqual(cell_para.style.name, 'Normal')
        self.assertEqual(cell_para.paragraph_format.first_line_indent.pt, 0)

    # ---- 数据保留（仅影响 Word 输出） ----

    def test_source_reference_and_version_content_still_in_database(self):
        with self.app.app_context():
            from web.extensions import db
            from web.report_models import (
                ReportDeliverable, ReportSection, ReportSectionVersion,
            )
            labels = []
            for section in ReportSection.query.filter_by(
                    report_id=self.report_id).all():
                if not section.current_version_id:
                    continue
                version = db.session.get(ReportSectionVersion,
                                         section.current_version_id)
                # 数据库版本内容未被清洁函数回写
                self.assertEqual(version.content,
                                 self.original_content_by_code[
                                     section.section_code])
                for ref in json.loads(version.source_reference or '[]'):
                    labels.append(ref.get('label'))
            self.assertIn(SOURCE_LABEL, labels)
            deliverable = db.session.get(ReportDeliverable,
                                         self.deliverable_id)
            self.assertEqual(deliverable.generation_log,
                             json.dumps(self.generation_log,
                                        ensure_ascii=False))

    def test_generation_log_section_versions_keep_natural_order(self):
        entries = self.generation_log['section_versions']
        self.assertEqual(
            [entry['section_code'] for entry in entries],
            list(SYNTHETIC_SECTIONS.keys()))
        # 所有章节（包括无正文的父章节）仍登记在渲染记录中
        self.assertEqual(len(entries), len(SYNTHETIC_SECTIONS))
        self.assertEqual(self.generation_log['template_version'], '304号-2023')


if __name__ == '__main__':
    unittest.main()

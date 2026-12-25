"""阶段 6：正式成果生成服务（REPORT-001 §8.3/§9/§10、DEV-001 阶段6）。

职责：
- 生成前置检查（§8.3 最终成果审核 + §9.3 生成前检查）：复用报告一致性规则检查，
  存在未审核章节 / 引用来源空缺 / 未处理依赖时阻止生成；
- Word 成果生成：按章节树组装正文（python-docx），标题层级跟随章节层级，
  每章末尾附来源引用清单（来源追溯不依赖 Word 脚注，REPORT-001 §2.4）；
- 正式成果版本管理（§7/§9.6）：生成前自动创建工作版本快照并关联，
  每次生成为新记录（正式版 V1.0 → 修订版 V2.0），只增不改；
- 成果保护（§10.3）：正式成果存在（未废止）期间，AI 任务不得回写该报告章节。

- 正式模板套版（§9.4）：正文节页眉（报告名）+ 页脚（PAGE 域页码）、标题页后
  插入自动目录域（Word 打开后按 F9/右键"更新域"生成）、封面中文日期对齐
  seal_engine.build_cover_page 风格（二〇二六年十二月）；
- 章节表格渲染：markdown 管道表格（| a | b |，含 |---| 分隔行）渲染为
  Table Grid 表格（§9.4"表格格式正常"）；
- PDF 成果生成（§9.5）：从确认后的 Word 成果经 seal_engine.docx_to_pdf
  （LibreOffice 无头）转换，程序化基础检查（%PDF 头、文件大小>0），
  检查结果记入 generation_log（§9.6 检查结果）；
- 成果归档（§10.2 系统内部分）：已生成 → 已归档状态流转，归档时间/操作人
  记入 generation_log（§10.3 保留操作记录）。

边界：
- 不修改报告整体状态（由业务系统管理，REPORT-001 §4.1）；归档仅为成果级
  状态登记，不改报告状态机；
- §10.2"归档到现有项目文件档案体系"：现有 files.py/document_models.py 为
  项目资料上传与解析索引链路，无正式成果登记入口，联动登记待后续迭代
  （本期只落本地成果目录并登记文件标识）；
- PDF 深度检查（字体/表格清晰度/空白页等）依赖人工抽检，本期只做
  程序化基础检查（§9.5 检查清单的机器可判子集）。
"""

import datetime
import json
import logging
import os
import re
from types import SimpleNamespace

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from web.extensions import db
from web.report_models import (
    DELIVERABLE_STATUSES,
    Report,
    ReportDeliverable,
    ReportSection,
    ReportSectionVersion,
)
from web.services.report_service import (
    ReportError,
    check_report_consistency,
    create_snapshot,
    get_report_or_error,
)

_logger = logging.getLogger(__name__)

# 成果文件存储根目录：客户系统/instance/deliverables/<report_id>/<文件名>
DELIVERABLE_STORAGE_DIRNAME = 'deliverables'


def _notify_knowledge_after_commit(action, callback):
    """C13 Phase 2：业务 commit 后通知知识库派生副本生命周期。

    自动入队/移除标记/替代标记均只写 generation_log.dify_sync；任何异常只记日志
    并 rollback 通知本身的事务，绝不影响已提交的归档/废止结果（不回滚业务）。
    """
    try:
        action()
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        _logger.warning(
            '正式成果知识库自动处理异常（%s，%s）：仅记录日志，不影响已提交的业务结果',
            callback, type(error).__name__)


def _storage_root():
    from web.config import Config
    return os.path.join(Config.BASEDIR, 'instance', DELIVERABLE_STORAGE_DIRNAME)


def _section_mtime_ok(section):
    """生成内容用章节当前已审核版本；无版本视为空章节。"""
    return section.current_version_id is not None


def check_deliverable_ready(report_id):
    """§9.3 生成前检查，返回 (ok, problems, checks_dict)。

    problems 非空时阻止生成；checks_dict 记入 generation_log（§9.6 检查结果）。
    """
    consistency = check_report_consistency(report_id)
    problems = []
    if consistency['unreviewed_sections']:
        problems.append({
            'code': 'UNREVIEWED_SECTIONS',
            'message': '存在未完成审核的章节（%d 个）'
                       % len(consistency['unreviewed_sections']),
            'sections': consistency['unreviewed_sections'],
        })
    if consistency['missing_source_refs']:
        problems.append({
            'code': 'MISSING_SOURCE_REFS',
            'message': '已审核章节存在无来源引用的内容（%d 个）'
                       % len(consistency['missing_source_refs']),
            'sections': consistency['missing_source_refs'],
        })
    if consistency['unhandled_dependencies']:
        problems.append({
            'code': 'UNHANDLED_DEPENDENCIES',
            'message': '存在未处理的数据变化影响（%d 项）'
                       % len(consistency['unhandled_dependencies']),
            'dependencies': consistency['unhandled_dependencies'],
        })
    # 空章节检查（§9.3 未完成章节）：已审核但无内容版本
    empty_sections = []
    report = get_report_or_error(report_id)
    sections = ReportSection.query.filter_by(report_id=report.id).all()
    for section in sections:
        if (section.section_status in ('已审核', '已锁定')
                and not _section_mtime_ok(section)):
            empty_sections.append({'section_id': section.id,
                                   'section_code': section.section_code,
                                   'section_title': section.section_title})
    if empty_sections:
        problems.append({
            'code': 'EMPTY_SECTIONS',
            'message': '已审核章节缺少内容版本（%d 个）' % len(empty_sections),
            'sections': empty_sections,
        })
    checks = {
        'leaf_section_count': consistency['leaf_section_count'],
        'status_counts': consistency['status_counts'],
        'unreviewed': len(consistency['unreviewed_sections']),
        'missing_source_refs': len(consistency['missing_source_refs']),
        'unhandled_dependencies': len(consistency['unhandled_dependencies']),
        'empty_sections': len(empty_sections),
    }
    return not problems, problems, checks


def has_active_deliverable(report_id):
    """成果保护（REPORT-001 §10.3）：报告存在未废止的正式成果即返回 True。"""
    return ReportDeliverable.query.filter_by(
        report_id=report_id,
        deliverable_status=DELIVERABLE_STATUSES[0],  # 已生成
    ).first() is not None or ReportDeliverable.query.filter_by(
        report_id=report_id,
        deliverable_status=DELIVERABLE_STATUSES[1],  # 已归档
    ).first() is not None


def void_deliverable(report_id, deliverable_id, voided_by=None, note=None):
    """成果废止（REPORT-001 §10.3 修订前置）：解除成果保护。

    - 仅「已生成/已归档」可废止；已废止不可重复废止（409）；
    - 成果文件与数据库记录保留（只增不改），废止人/时间/备注记入 generation_log；
    - 废止后 has_active_deliverable 不再命中，章节可回写修订，
      修订完成后生成新正式成果版本（修订版 V2.0）。
    """
    deliverable = _deliverable_or_error(report_id, deliverable_id)
    if deliverable.deliverable_status not in (DELIVERABLE_STATUSES[0],
                                              DELIVERABLE_STATUSES[1]):
        raise ReportError('该成果已废止，无需重复操作', 409)
    log = {}
    if deliverable.generation_log:
        try:
            log = json.loads(deliverable.generation_log)
        except (TypeError, ValueError):
            log = {}
    log['void'] = {
        'voided_by': voided_by,
        'note': note,
        'voided_at': datetime.datetime.utcnow().isoformat(timespec='seconds') + 'Z',
    }
    deliverable.deliverable_status = DELIVERABLE_STATUSES[2]  # 已废止
    deliverable.generation_log = json.dumps(log, ensure_ascii=False)
    db.session.commit()
    deliverable_id = deliverable.id

    def _notify_voided():
        from web.services import deliverable_knowledge_service
        deliverable_knowledge_service.on_deliverable_voided(
            deliverable_id, requested_by=voided_by)

    _notify_knowledge_after_commit(_notify_voided, 'void')
    return deliverable


# ---- Markdown → Word 渲染（章节内容 content_format=markdown） ----

_HEADING_RE = re.compile(r'^(#{1,4})\s+(.*)$')
_LIST_RE = re.compile(r'^\s*[-*]\s+(.*)$')
_TABLE_SEP_CELL_RE = re.compile(r'^:?-{3,}:?$')


def _style_run(run, size_pt=12, bold=False):
    run.font.name = 'Times New Roman'
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    # 中文字体须显式设置 eastAsia，否则显示为默认西文字体
    run._element.rPr.rFonts.set(qn('w:eastAsia'), '宋体')


def _is_table_separator_row(cells):
    """|---|---| 分隔行判定（§9.4 管道表格语法）。"""
    return bool(cells) and all(_TABLE_SEP_CELL_RE.match(c) for c in cells)


def _parse_pipe_row(line):
    """拆一行管道表格为单元格清单：去掉首尾 | 后按 | 切分。"""
    text = line.strip()
    if text.startswith('|'):
        text = text[1:]
    if text.endswith('|'):
        text = text[:-1]
    return [cell.strip() for cell in text.split('|')]


def _render_markdown_table(document, row_lines):
    """管道表格 → docx Table（Table Grid 样式，§9.4 表格格式正常）。

    首行为表头（加粗），分隔行不落表；单元格文本统一走 _style_run
    （宋体 + eastAsia 显式设置）。图片渲染本期不做（章节内容无图片约定）。
    """
    rows = [_parse_pipe_row(line) for line in row_lines]
    if len(rows) < 2 or not _is_table_separator_row(rows[1]):
        # 非法表格语法退化为普通段落渲染，不丢内容
        for line in row_lines:
            para = document.add_paragraph()
            run = para.add_run(line.strip())
            _style_run(run)
        return
    col_count = max(len(row) for row in rows)
    body_rows = [rows[0]] + rows[2:]
    table = document.add_table(rows=len(body_rows), cols=col_count)
    table.style = 'Table Grid'
    for r_idx, row in enumerate(body_rows):
        for c_idx in range(col_count):
            cell_para = table.cell(r_idx, c_idx).paragraphs[0]
            text = row[c_idx] if c_idx < len(row) else ''
            run = cell_para.add_run(text)
            _style_run(run, size_pt=10.5, bold=(r_idx == 0))


_SOURCE_MARK_RE = re.compile(r'【(?:已有事实|AI分析|外部资料|待确认)】')


def _strip_source_marks(text):
    """剥离章节正文中的内部来源标记（阶段7 #24：正式成果不出现【已有事实】等标记）。

    标记本身只作 AI 起草过程区分来源用，来源追溯由 source_reference 承载。
    """
    return _SOURCE_MARK_RE.sub('', text or '')


def _render_markdown_paragraphs(document, text):
    """把章节 markdown 正文渲染进 document（段落/标题/列表/表格）。

    管道表格（| a | b |，含 |---| 分隔行）渲染为 Table Grid 表格（§9.4）；
    连续以 | 开头的行视为一个表格块。图片本期不解析（章节内容无图片约定）。
    """
    text = _strip_source_marks(text)
    lines = (text or '').splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].rstrip()
        if not line.strip():
            index += 1
            continue
        # 表格块：连续以 | 开头的行（REPORT-001 §9.4 表格渲染）
        if line.strip().startswith('|'):
            block = []
            while index < len(lines) and lines[index].strip().startswith('|'):
                block.append(lines[index])
                index += 1
            _render_markdown_table(document, block)
            continue
        heading = _HEADING_RE.match(line.strip())
        if heading:
            level = min(len(heading.group(1)) + 1, 4)  # 章节标题已占 1 级
            para = document.add_heading(heading.group(2).strip(), level=level)
            for run in para.runs:
                _style_run(run, size_pt=14 - level, bold=True)
            index += 1
            continue
        list_item = _LIST_RE.match(line)
        if list_item:
            para = document.add_paragraph(style='List Bullet')
            run = para.add_run(list_item.group(1))
            _style_run(run)
            index += 1
            continue
        para = document.add_paragraph()
        run = para.add_run(line.strip())
        _style_run(run)
        index += 1


# ---- 正式模板套版（REPORT-001 §9.4：页眉页脚/页码/自动目录） ----

def _chinese_date(today=None):
    """中文日期（对齐 seal_engine.build_cover_page 封面风格）：
    2026-12-16 → 二〇二六年十二月。"""
    day = today or datetime.date.today()
    digits = '〇一二三四五六七八九'
    year = ''.join(digits[int(c)] for c in str(day.year))
    if day.month == 10:
        month = '十'
    elif day.month == 11:
        month = '十一'
    elif day.month == 12:
        month = '十二'
    else:
        month = digits[day.month]
    return '%s年%s月' % (year, month)


def _add_page_field(paragraph):
    """页脚插入 PAGE 域（§9.4 页码正确；Word 打开时自动显示当前页码）。"""

    def _fld_char(char_type):
        element = OxmlElement('w:fldChar')
        element.set(qn('w:fldCharType'), char_type)
        return element

    begin_run = paragraph.add_run()
    _style_run(begin_run, size_pt=9)
    begin_run._element.append(_fld_char('begin'))
    instr_run = paragraph.add_run()
    _style_run(instr_run, size_pt=9)
    instr = OxmlElement('w:instrText')
    instr.set(qn('xml:space'), 'preserve')
    instr.text = ' PAGE '
    instr_run._element.append(instr)
    end_run = paragraph.add_run()
    _style_run(end_run, size_pt=9)
    end_run._element.append(_fld_char('end'))


def _apply_header_footer(document, report_name):
    """正文节页眉（报告名居中）+ 页脚（PAGE 域页码居中，§9.4）。"""
    section = document.sections[0]
    header_para = section.header.paragraphs[0]
    header_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = header_para.add_run(report_name)
    _style_run(run, size_pt=9)
    footer_para = section.footer.paragraphs[0]
    footer_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_page_field(footer_para)


def _add_toc_field(document):
    """标题页后插入自动目录域（§9.4 自动目录可更新）。

    instrText：TOC \\o "1-3" \\h \\z \\u —— Word 打开后按 F9 或
    右键"更新域"生成目录；另附提示段说明更新方式。
    """
    title_para = document.add_paragraph()
    title_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title_para.add_run('目  录')
    _style_run(run, size_pt=16, bold=True)

    para = document.add_paragraph()
    run = para.add_run()
    _style_run(run)
    begin = OxmlElement('w:fldChar')
    begin.set(qn('w:fldCharType'), 'begin')
    run._element.append(begin)
    instr_run = para.add_run()
    _style_run(instr_run)
    instr = OxmlElement('w:instrText')
    instr.set(qn('xml:space'), 'preserve')
    instr.text = r'TOC \o "1-3" \h \z \u'
    instr_run._element.append(instr)
    separate_run = para.add_run()
    _style_run(separate_run)
    separate = OxmlElement('w:fldChar')
    separate.set(qn('w:fldCharType'), 'separate')
    separate_run._element.append(separate)
    placeholder_run = para.add_run('（目录为自动域：在 Word 中按 F9 或右键"更新域"生成目录）')
    _style_run(placeholder_run, size_pt=10.5)
    end_run = para.add_run()
    _style_run(end_run)
    end = OxmlElement('w:fldChar')
    end.set(qn('w:fldCharType'), 'end')
    end_run._element.append(end)

    hint = document.add_paragraph()
    hint.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = hint.add_run('右键更新目录')
    _style_run(run, size_pt=10.5)


def _chapter_lede(content, section_code):
    """父章节只保留导语（阶段7 父子内容去重）。

    批量生成的父章节正文 = 导语 + 子章节全文复制，直接渲染会导致
    正式成果重复。渲染时截断到第一个子节标题行（编号以 code. 开头的
    标题）之前，只保留章导语；存储版本不动（只增不改，可回溯）。
    """
    if not content:
        return content
    prefix = section_code + '.'
    lines = content.split('\n')
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith('#') and \
                stripped.lstrip('#').strip().startswith(prefix):
            return '\n'.join(lines[:idx]).rstrip()
    return content


def _add_section_block(document, section, version, include_refs=True):
    """渲染一个章节（标题 + 正文 + 来源引用清单）。"""
    document.add_heading('%s %s' % (section.section_code, section.section_title),
                         level=1)
    for run in document.paragraphs[-1].runs:
        _style_run(run, size_pt=15, bold=True)
    _render_markdown_paragraphs(document, version.content if version else '')
    if include_refs and version is not None:
        refs = json.loads(version.source_reference or '[]')
        if refs:
            document.add_paragraph()
            note = document.add_paragraph()
            run = note.add_run('【来源引用】')
            _style_run(run, size_pt=10.5, bold=True)
            for ref in refs:
                if isinstance(ref, dict):
                    label = ref.get('label') or ref.get('ref_name') \
                        or ref.get('ref_id') or ''
                    ref_type = ref.get('type') or '来源'
                    line = document.add_paragraph()
                    run = line.add_run('· [%s] %s' % (ref_type, label))
                    _style_run(run, size_pt=10.5)
                else:
                    line = document.add_paragraph()
                    run = line.add_run('· %s' % ref)
                    _style_run(run, size_pt=10.5)


def _next_deliverable_code(report_id):
    """正式版 V1.0 → 修订版 V2.0 → …（REPORT-001：修订形成新版本，保留原版本）。"""
    last = ReportDeliverable.query.filter_by(report_id=report_id).order_by(
        ReportDeliverable.id.desc()).first()
    seq = 1
    if last is not None and last.deliverable_code:
        digits = re.search(r'V(\d+)(?:\.(\d+))?', last.deliverable_code)
        if digits:
            seq = int(digits.group(1)) + 1
    return '正式版 V%d.0' % seq if seq == 1 else '修订版 V%d.0' % seq


def generate_report_deliverable(report_id, created_by=None, note=None):
    """生成正式成果（§8.3 → §9）。

    步骤：前置检查 → 创建工作版本快照（记录使用的章节版本）→ 组装 Word →
    落正式成果记录（含 §9.6 生成记录）。检查不过时抛 ReportError，
    携带 problems 清单（问题阻止生成，REPORT-001 §9.3）。
    """
    report = get_report_or_error(report_id)
    ok, problems, checks = check_deliverable_ready(report_id)
    if not ok:
        raise ReportError('正式成果生成前检查未通过', 409,
                          payload={'problems': problems, 'checks': checks})

    snapshot = create_snapshot(report_id, created_by=created_by,
                               note='正式成果生成自动快照')

    document = Document()
    # 标题页（封面：报告名 + 报告类型 + 中文日期，日期风格对齐
    # seal_engine.build_cover_page：二〇二六年十二月）
    title = document.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run(report.report_name)
    _style_run(run, size_pt=22, bold=True)
    # 中部留白：把报告类型与日期压向页面下方（封面版式）
    for _ in range(6):
        spacer = document.add_paragraph()
        spacer_run = spacer.add_run('')
        _style_run(spacer_run)
    subtitle = document.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = subtitle.add_run(report.report_type)
    _style_run(run, size_pt=16, bold=True)
    template_line = document.add_paragraph()
    template_line.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = template_line.add_run('（%s）' % report.template_version)
    _style_run(run, size_pt=12)
    date_line = document.add_paragraph()
    date_line.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = date_line.add_run(_chinese_date())
    _style_run(run, size_pt=12)
    document.add_page_break()

    # 自动目录页（§9.4 自动目录可更新，Word 内按 F9 生成）
    _add_toc_field(document)
    document.add_page_break()

    # 页眉页脚（§9.4：页眉报告名、页脚 PAGE 域页码）
    _apply_header_footer(document, report.report_name)

    # 章节树按编号排序渲染（section_code 字典序即 1、1.1、1.2、2 顺序）
    sections = ReportSection.query.filter_by(report_id=report.id).order_by(
        ReportSection.section_code.asc()).all()
    child_parent_ids = {
        row[0] for row in db.session.query(ReportSection.parent_section_id)
        .filter_by(report_id=report.id).all() if row[0] is not None}
    rendered = []
    for section in sections:
        version = ReportSectionVersion.query.get(section.current_version_id) \
            if section.current_version_id else None
        render_version = version
        if section.id in child_parent_ids and version is not None:
            lede = _chapter_lede(version.content, section.section_code)
            if lede != version.content:
                render_version = SimpleNamespace(
                    content=lede, source_reference=version.source_reference)
        _add_section_block(document, section, render_version)
        rendered.append({
            'section_id': section.id,
            'section_code': section.section_code,
            'section_title': section.section_title,
            'version_id': version.id if version else None,
            'version_number': version.version_number if version else None,
        })

    report_dir = os.path.join(_storage_root(), str(report.id))
    os.makedirs(report_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    word_filename = '%s-%s-%s.docx' % (report.id, snapshot.snapshot_code, stamp)
    word_path = os.path.join(report_dir, word_filename)
    document.save(word_path)
    file_size = os.path.getsize(word_path)
    relative_path = os.path.join(str(report.id), word_filename)

    deliverable_code = _next_deliverable_code(report_id)
    generation_log = {
        'report_version': snapshot.snapshot_code,
        'template_version': report.template_version,
        'template_type': report.template_type,
        'section_versions': rendered,
        'checks': checks,
        'generated_at': datetime.datetime.utcnow().isoformat() + 'Z',
        'word_file': relative_path,
    }
    deliverable = ReportDeliverable(
        report_id=report.id,
        project_id=report.project_id,
        deliverable_code=deliverable_code,
        snapshot_id=snapshot.id,
        word_path=relative_path,
        file_size=file_size,
        generation_log=json.dumps(generation_log, ensure_ascii=False),
        deliverable_status='已生成',
        generated_by=created_by,
    )
    db.session.add(deliverable)
    db.session.commit()
    return deliverable


def deliverable_to_dict(deliverable):
    log = {}
    if deliverable.generation_log:
        try:
            log = json.loads(deliverable.generation_log)
        except (TypeError, ValueError):
            log = {}
    return {
        'id': deliverable.id,
        'report_id': deliverable.report_id,
        'project_id': deliverable.project_id,
        'deliverable_code': deliverable.deliverable_code,
        'snapshot_id': deliverable.snapshot_id,
        'word_path': deliverable.word_path,
        'pdf_path': deliverable.pdf_path,
        'file_size': deliverable.file_size,
        'deliverable_status': deliverable.deliverable_status,
        'generated_by': deliverable.generated_by,
        'created_at': deliverable.created_at.isoformat() + 'Z'
            if deliverable.created_at else None,
        'report_version': log.get('report_version'),
        'checks': log.get('checks'),
        'archived_at': log.get('archived_at'),
        # C13：知识库同步公开状态（generation_log.dify_sync；含密钥的配置不在此处）
        'dify_sync': log.get('dify_sync'),
    }


def list_deliverables(report_id):
    rows = ReportDeliverable.query.filter_by(report_id=report_id).order_by(
        ReportDeliverable.id.desc()).all()
    return [deliverable_to_dict(row) for row in rows]


def _deliverable_or_error(report_id, deliverable_id):
    deliverable = ReportDeliverable.query.get(deliverable_id)
    if deliverable is None or deliverable.report_id != int(report_id):
        raise ReportError('正式成果不存在或不属于该报告', 404)
    return deliverable


def get_deliverable_file(report_id, deliverable_id):
    """返回成果 Word 文件绝对路径（下载用）。文件缺失时报错而非重建。"""
    deliverable = _deliverable_or_error(report_id, deliverable_id)
    if not deliverable.word_path:
        raise ReportError('该正式成果没有 Word 文件', 404)
    absolute = os.path.join(_storage_root(), deliverable.word_path)
    if not os.path.isfile(absolute):
        raise ReportError('成果文件缺失：%s' % deliverable.word_path, 404)
    return deliverable, absolute


def get_deliverable_pdf_file(report_id, deliverable_id):
    """返回成果 PDF 文件绝对路径（下载用）。未转换或缺失时报错。"""
    deliverable = _deliverable_or_error(report_id, deliverable_id)
    if not deliverable.pdf_path:
        raise ReportError('该正式成果尚未转换 PDF', 404)
    absolute = os.path.join(_storage_root(), deliverable.pdf_path)
    if not os.path.isfile(absolute):
        raise ReportError('成果 PDF 文件缺失：%s' % deliverable.pdf_path, 404)
    return deliverable, absolute


# ---- PDF 成果生成（REPORT-001 §9.5） ----

def _soffice_available():
    """LibreOffice 可用性检查（Windows 查安装路径，Linux 查 PATH）。"""
    import shutil
    from web.services.seal_engine import SOFFICE
    if os.name == 'nt':
        return os.path.isfile(SOFFICE)
    return shutil.which(SOFFICE) is not None


def generate_deliverable_pdf(report_id, deliverable_id, operated_by=None):
    """从已确认 Word 成果转换 PDF（REPORT-001 §9.5）。

    复用 seal_engine.docx_to_pdf（LibreOffice 无头转换）；转换后做程序化
    基础检查（PDF 头 %PDF、文件大小>0，§9.5 检查清单的机器可判子集），
    检查结果与转换时间/操作人记入 generation_log（§9.6）。
    """
    deliverable = _deliverable_or_error(report_id, deliverable_id)
    if not deliverable.word_path:
        raise ReportError('该正式成果没有 Word 文件，无法转换 PDF', 404)
    word_absolute = os.path.join(_storage_root(), deliverable.word_path)
    if not os.path.isfile(word_absolute):
        raise ReportError('成果 Word 文件缺失：%s' % deliverable.word_path, 404)
    if not _soffice_available():
        raise ReportError('LibreOffice（soffice）不可用，无法执行 Word→PDF 转换；'
                          '请安装 LibreOffice 后重试', 503)

    try:
        from web.services.seal_engine import docx_to_pdf
        pdf_absolute = docx_to_pdf(word_absolute, os.path.dirname(word_absolute))
    except Exception as err:  # subprocess 失败/超时等
        raise ReportError('Word→PDF 转换失败：%s' % err, 500)

    # 程序化基础检查（§9.5）：PDF 头 %PDF、文件大小>0
    with open(pdf_absolute, 'rb') as handle:
        head = handle.read(5)
    pdf_size = os.path.getsize(pdf_absolute)
    header_ok = head == b'%PDF-'
    size_ok = pdf_size > 0
    check_ok = header_ok and size_ok

    relative_pdf = os.path.join(str(deliverable.report_id),
                                os.path.basename(pdf_absolute))
    log = {}
    if deliverable.generation_log:
        try:
            log = json.loads(deliverable.generation_log)
        except (TypeError, ValueError):
            log = {}
    log['pdf_converted_at'] = datetime.datetime.utcnow().isoformat() + 'Z'
    log['pdf_operated_by'] = operated_by
    log['pdf_check'] = {
        'pdf_header_ok': header_ok,
        'pdf_size': pdf_size,
        'ok': check_ok,
    }
    if check_ok:
        log['pdf_file'] = relative_pdf
        deliverable.pdf_path = relative_pdf
    deliverable.generation_log = json.dumps(log, ensure_ascii=False)
    db.session.commit()
    if not check_ok:
        raise ReportError('PDF 转换结果基础检查未通过（PDF 头或文件大小异常）', 500)
    return deliverable


# ---- 成果归档（REPORT-001 §10.2 系统内部分） ----

def archive_deliverable(report_id, deliverable_id, operated_by=None):
    """成果级归档登记：已生成 → 已归档（§10.2）。

    校验当前状态：仅"已生成"可归档，重复归档拒绝（幂等保护 400）；
    归档时间/操作人记入 generation_log（§10.3 保留操作记录）。
    不修改报告整体状态（§4.1 报告状态机归业务系统管理）。
    """
    deliverable = _deliverable_or_error(report_id, deliverable_id)
    if deliverable.deliverable_status == '已归档':
        raise ReportError('该正式成果已归档，不可重复归档', 400)
    if deliverable.deliverable_status != '已生成':
        raise ReportError('仅"已生成"状态的成果可归档，当前状态：%s'
                          % deliverable.deliverable_status, 400)
    deliverable.deliverable_status = '已归档'
    log = {}
    if deliverable.generation_log:
        try:
            log = json.loads(deliverable.generation_log)
        except (TypeError, ValueError):
            log = {}
    log['archived_at'] = datetime.datetime.utcnow().isoformat() + 'Z'
    log['archived_by'] = operated_by
    deliverable.generation_log = json.dumps(log, ensure_ascii=False)
    db.session.commit()
    deliverable_id = deliverable.id

    def _notify_archived():
        from web.services import deliverable_knowledge_service
        deliverable_knowledge_service.on_deliverable_archived(
            deliverable_id, requested_by=operated_by)

    _notify_knowledge_after_commit(_notify_archived, 'archive')
    return deliverable

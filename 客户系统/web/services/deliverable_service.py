"""阶段 6：正式成果生成服务（REPORT-001 §8.3/§9/§10、DEV-001 阶段6）。

职责：
- 生成前置检查（§8.3 最终成果审核 + §9.3 生成前检查）：复用报告一致性规则检查，
  存在未审核章节 / 引用来源空缺 / 未处理依赖时阻止生成；
- Word 成果生成：按章节树组装正文（python-docx），标题层级跟随章节层级，
  每章末尾附来源引用清单（来源追溯不依赖 Word 脚注，REPORT-001 §2.4）；
- 正式成果版本管理（§7/§9.6）：生成前自动创建工作版本快照并关联，
  每次生成为新记录（正式版 V1.0 → 修订版 V2.0），只增不改；
- 成果保护（§10.3）：正式成果存在（未废止）期间，AI 任务不得回写该报告章节。

边界：
- 不修改报告整体状态（由业务系统管理，REPORT-001 §4.1）；
- PDF 转换本期不实现（§9.5：从确认后的 Word 转换，属后续迭代）；
- 归档到现有文件档案体系属第二期（本期落本地成果目录并登记文件标识）。
"""

import datetime
import json
import os
import re

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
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

# 成果文件存储根目录：客户系统/instance/deliverables/<report_id>/<文件名>
DELIVERABLE_STORAGE_DIRNAME = 'deliverables'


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


# ---- Markdown → Word 渲染（章节内容 content_format=markdown） ----

_HEADING_RE = re.compile(r'^(#{1,4})\s+(.*)$')
_LIST_RE = re.compile(r'^\s*[-*]\s+(.*)$')


def _style_run(run, size_pt=12, bold=False):
    run.font.name = 'Times New Roman'
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    # 中文字体须显式设置 eastAsia，否则显示为默认西文字体
    run._element.rPr.rFonts.set(qn('w:eastAsia'), '宋体')


def _render_markdown_paragraphs(document, text):
    """把章节 markdown 正文渲染进 document（段落/标题/列表）。

    表格与图片本期不解析（阶段内容以文字为主，表格支持属后续迭代）。
    """
    for raw_line in (text or '').splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        heading = _HEADING_RE.match(line.strip())
        if heading:
            level = min(len(heading.group(1)) + 1, 4)  # 章节标题已占 1 级
            para = document.add_heading(heading.group(2).strip(), level=level)
            for run in para.runs:
                _style_run(run, size_pt=14 - level, bold=True)
            continue
        list_item = _LIST_RE.match(line)
        if list_item:
            para = document.add_paragraph(style='List Bullet')
            run = para.add_run(list_item.group(1))
            _style_run(run)
            continue
        para = document.add_paragraph()
        run = para.add_run(line.strip())
        _style_run(run)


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
    # 标题页（简版封面：报告名 + 报告类型 + 模板版本 + 生成日期）
    title = document.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run(report.report_name)
    _style_run(run, size_pt=22, bold=True)
    subtitle = document.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = subtitle.add_run('%s（%s）' % (report.report_type, report.template_version))
    _style_run(run, size_pt=14)
    date_line = document.add_paragraph()
    date_line.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = date_line.add_run(datetime.date.today().strftime('%Y年%m月%d日'))
    _style_run(run, size_pt=12)
    document.add_page_break()

    # 章节树按编号排序渲染（section_code 字典序即 1、1.1、1.2、2 顺序）
    sections = ReportSection.query.filter_by(report_id=report.id).order_by(
        ReportSection.section_code.asc()).all()
    rendered = []
    for section in sections:
        version = ReportSectionVersion.query.get(section.current_version_id) \
            if section.current_version_id else None
        _add_section_block(document, section, version)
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

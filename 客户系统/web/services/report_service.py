"""阶段 5：报告与章节管理服务（DATA-001 §3.8–3.9、REPORT-001、DEC-001 附录C）。

口径（DEC-001 附录C 定稿）：
- 章节结构：304号大纲一键初始化（government/enterprise 两套种子），界面可调；
- 章节内容：Markdown（content_format='markdown'）；
- 版本：每次 AI 生成、人工编辑保存、退回重编均落新版本（V1、V2…），只增不删。

边界：
- 报告整体状态只由业务系统用户操作变更，AI 不得变更（REPORT-001 §4.1）；
- AI 生成的章节内容默认是草稿（AI初稿完成），须经人工审核通过。
"""

import hashlib
import json

from web.extensions import db
from web.report_models import (
    OUTLINE_SEEDS,
    OUTLINE_TEMPLATE_TYPES,
    REPORT_STATUSES,
    Report,
    ReportSection,
    ReportSectionVersion,
    ReportSnapshot,
    SECTION_STATUSES,
)

_ALLOWED_SECTION_TRANSITIONS = {
    '待编制': {'待资料', '编制中'},
    '待资料': {'编制中'},
    '编制中': {'待人工审核', 'AI初稿完成'},
    'AI初稿完成': {'AI审查中', '待人工审核'},
    'AI审查中': {'待人工审核', '退回修改'},
    '待人工审核': {'已审核', '退回修改'},
    '退回修改': {'编制中'},
    # 已审核 → 编制中：修订重开（REPORT-001 §7.4/§10.3：成果废止后修订须重开章节、
    # 修订版本重新审核；成果保护由 has_active_deliverable 在回写入口把关）
    '已审核': {'已锁定', '编制中'},
    '已锁定': set(),
}

_ALLOWED_REPORT_TRANSITIONS = {
    '待编制': {'资料准备中', '编制中', '已暂停'},
    '资料准备中': {'编制中', '已暂停'},
    '编制中': {'审核中', '已暂停'},
    '审核中': {'待确认', '编制中', '已暂停'},
    '待确认': {'已完成', '审核中'},
    '已完成': set(),
    '已暂停': {'编制中', '资料准备中'},
}


class ReportError(ValueError):
    """业务规则错误，message 可直接返回给用户；status 为建议 HTTP 状态码。

    payload 可选：结构化附加数据（如成果生成前置检查的 problems 清单），
    端点可直接并入响应体，不必再从 message 文本解析。
    """

    def __init__(self, message, status=400, payload=None):
        super().__init__(message)
        self.status = status
        self.payload = payload


# ---- 报告 ----

def create_report(project_id, payload, created_by=None):
    """创建报告并按大纲种子初始化章节树。

    返回 (report, created_sections)；同一项目同名报告拒绝重复创建。
    """
    name = (payload.get('report_name') or '').strip()
    template_type = payload.get('template_type') or 'government'
    if not name:
        raise ReportError('报告名称不能为空')
    if template_type not in OUTLINE_TEMPLATE_TYPES:
        raise ReportError('模板类型必须是 government 或 enterprise')
    exists = Report.query.filter_by(project_id=project_id, report_name=name).first()
    if exists is not None:
        raise ReportError('该项目已存在同名报告：%s' % name)
    report = Report(
        project_id=project_id,
        report_name=name,
        report_type=payload.get('report_type') or '可行性研究报告',
        template_type=template_type,
        template_version='304号-2023',
        report_status='待编制',
        current_version='R1',
        responsible_user_id=payload.get('responsible_user_id') or created_by,
    )
    db.session.add(report)
    db.session.flush()
    created = _seed_sections(report, OUTLINE_SEEDS[template_type])
    db.session.commit()
    return report, created


def _seed_sections(report, outline):
    """按大纲种子（章→节两级）生成章节树，返回章节 id 列表。"""
    ids = []
    for chapter_no, (chapter_title, subsections) in enumerate(outline, start=1):
        chapter = ReportSection(
            project_id=report.project_id,
            report_id=report.id,
            section_code=str(chapter_no),
            section_title=chapter_title,
            section_order=chapter_no,
            section_status='待编制',
        )
        db.session.add(chapter)
        db.session.flush()
        ids.append(chapter.id)
        for sub_no, sub_title in enumerate(subsections, start=1):
            sub = ReportSection(
                project_id=report.project_id,
                report_id=report.id,
                parent_section_id=chapter.id,
                section_code='%d.%d' % (chapter_no, sub_no),
                section_title=sub_title,
                section_order=sub_no,
                section_status='待编制',
            )
            db.session.add(sub)
            ids.append(sub.id)
    db.session.flush()
    return ids


def get_report_or_error(report_id):
    report = Report.query.get(report_id)
    if report is None:
        raise ReportError('报告不存在', 404)
    return report


def report_to_dict(report):
    return {
        'id': report.id,
        'project_id': report.project_id,
        'report_name': report.report_name,
        'report_type': report.report_type,
        'template_type': report.template_type,
        'template_version': report.template_version,
        'report_status': report.report_status,
        'current_version': report.current_version,
        'responsible_user_id': report.responsible_user_id,
        'created_at': report.created_at.isoformat() + 'Z' if report.created_at else None,
        'updated_at': report.updated_at.isoformat() + 'Z' if report.updated_at else None,
    }


def section_to_dict(section, with_content=False):
    data = {
        'id': section.id,
        'report_id': section.report_id,
        'parent_section_id': section.parent_section_id,
        'section_code': section.section_code,
        'section_title': section.section_title,
        'section_order': section.section_order,
        'section_status': section.section_status,
        'current_version_id': section.current_version_id,
        'assigned_task_id': section.assigned_task_id,
        'required_inputs': json.loads(section.required_inputs) if section.required_inputs else None,
        'updated_at': section.updated_at.isoformat() + 'Z' if section.updated_at else None,
    }
    if with_content and section.current_version_id:
        version = ReportSectionVersion.query.get(section.current_version_id)
        if version is not None:
            data['content'] = version.content
            data['current_version_number'] = version.version_number
    return data


def section_tree(report_id, with_content=False):
    """返回章节树（章→子节两级嵌套）。

    with_content=True 时附带各章节当前版本的正文（服务级报告上下文用，
    供 WF-12 质量审查做内容级检查；浏览器侧列表接口保持不带正文）。
    """
    rows = ReportSection.query.filter_by(report_id=report_id).order_by(
        ReportSection.section_code.asc(), ReportSection.section_order.asc()).all()
    by_parent = {}
    for row in rows:
        by_parent.setdefault(row.parent_section_id, []).append(row)
    tree = []
    for chapter in by_parent.get(None, []):
        node = section_to_dict(chapter, with_content=with_content)
        node['children'] = [
            section_to_dict(sub, with_content=with_content)
            for sub in by_parent.get(chapter.id, [])
        ]
        tree.append(node)
    return tree


# ---- 章节 ----

def _section_or_error(section_id):
    section = ReportSection.query.get(section_id)
    if section is None:
        raise ReportError('章节不存在', 404)
    return section


def create_section(report_id, payload):
    """新增章节（可挂在某章下作为子节，section_code 自动编号）。"""
    report = get_report_or_error(report_id)
    title = (payload.get('section_title') or '').strip()
    if not title:
        raise ReportError('章节标题不能为空')
    parent_id = payload.get('parent_section_id')
    if parent_id is not None:
        parent = _section_or_error(parent_id)
        if parent.report_id != report.id:
            raise ReportError('父章节不属于该报告')
        if parent.parent_section_id is not None:
            raise ReportError('首期只支持两级章节结构（章→节）')
        siblings = ReportSection.query.filter_by(parent_section_id=parent.id).count()
        code = '%s.%d' % (parent.section_code, siblings + 1)
        order = siblings + 1
    else:
        siblings = ReportSection.query.filter(
            ReportSection.report_id == report.id,
            ReportSection.parent_section_id.is_(None)).count()
        code = str(siblings + 1)
        order = siblings + 1
    section = ReportSection(
        project_id=report.project_id,
        report_id=report.id,
        parent_section_id=parent_id,
        section_code=code,
        section_title=title,
        section_order=order,
        section_status='待编制',
    )
    db.session.add(section)
    db.session.commit()
    return section


def update_section(section_id, payload):
    """编辑章节标题/顺序/所需输入；状态流转走 change_section_status。"""
    section = _section_or_error(section_id)
    if 'section_title' in payload:
        title = (payload.get('section_title') or '').strip()
        if not title:
            raise ReportError('章节标题不能为空')
        section.section_title = title
    if 'section_order' in payload:
        section.section_order = int(payload['section_order'])
    if 'required_inputs' in payload:
        section.required_inputs = json.dumps(payload['required_inputs'], ensure_ascii=False)
    db.session.commit()
    return section


def change_section_status(section_id, new_status):
    """章节状态流转（REPORT-001 §4.2 状态机），非法流转报错。"""
    section = _section_or_error(section_id)
    if new_status not in SECTION_STATUSES:
        raise ReportError('未知章节状态：%s' % new_status)
    allowed = _ALLOWED_SECTION_TRANSITIONS.get(section.section_status, set())
    if new_status not in allowed:
        raise ReportError('章节状态不允许从 %s 变更为 %s（允许：%s）'
                          % (section.section_status, new_status,
                             '、'.join(sorted(allowed)) or '无'))
    section.section_status = new_status
    db.session.commit()
    return section


def delete_section(section_id):
    """删除章节：有子章节或已锁定时拒绝；有版本时一并保留版本行（版本表随 section_id 删除）。"""
    section = _section_or_error(section_id)
    if section.section_status == '已锁定':
        raise ReportError('已锁定章节不可删除')
    children = ReportSection.query.filter_by(parent_section_id=section.id).count()
    if children:
        raise ReportError('该章节包含子章节，请先删除子章节')
    ReportSectionVersion.query.filter_by(section_id=section.id).delete()
    db.session.delete(section)
    db.session.commit()
    return section.id


# ---- 版本（DEC-001 附录C 口径3：每次保存均落新版本） ----

def _content_hash(content):
    """章节内容 SHA-256（可空历史数据不补算；新版本写入）。"""
    if content is None:
        return None
    return hashlib.sha256(str(content).encode('utf-8')).hexdigest()


def save_section_version(section_id, payload, created_by=None, generated_by_task_id=None, commit=True):
    """保存章节内容为新的工作版本（Vn+1），并更新章节当前版本指针。

    commit=False 时只 flush 不提交事务（编制助手在变更集应用 / 回滚中用于保持整批原子性）。

    source_reference：JSON 数组，元素形如
      {"type": "fact"|"file"|"calculation", "ref_id": int, "label": str}
    AI 生成时 section 状态自动流转为 AI初稿完成（从编制中）。
    """
    section = _section_or_error(section_id)
    content = payload.get('content')
    if content is None:
        raise ReportError('章节内容不能为空')
    last = ReportSectionVersion.query.filter_by(section_id=section.id).order_by(
        ReportSectionVersion.version_number.desc()).first()
    # 人工保存未显式携带 source_reference 时沿用上一版（避免页面保存清空来源引用）；
    # 显式传入（含空数组 []）时按传入值落库。
    if 'source_reference' in payload and payload.get('source_reference') is not None:
        source_reference = payload.get('source_reference')
    elif last is not None and last.source_reference:
        try:
            source_reference = json.loads(last.source_reference)
        except (TypeError, ValueError):
            source_reference = []
    else:
        source_reference = []
    version = ReportSectionVersion(
        section_id=section.id,
        version_number=(last.version_number + 1) if last else 1,
        content=content,
        content_format=payload.get('content_format') or 'markdown',
        source_reference=json.dumps(source_reference, ensure_ascii=False),
        generated_by_task_id=generated_by_task_id,
        change_summary=(payload.get('change_summary') or '')[:300],
        review_status='未审核',
        created_by=created_by,
        content_hash=_content_hash(content),
        source_change_item_id=payload.get('source_change_item_id'),
    )
    db.session.add(version)
    db.session.flush()
    section.current_version_id = version.id
    # AI 任务产出版本 → 章节进入 AI初稿完成；人工保存 → 编制中（保持人工在环）
    if generated_by_task_id and section.section_status in ('编制中', '待编制'):
        section.section_status = 'AI初稿完成'
    elif not generated_by_task_id and section.section_status in ('待编制', '退回修改'):
        section.section_status = '编制中'
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return version


def version_to_dict(version):
    return {
        'id': version.id,
        'section_id': version.section_id,
        'version_number': version.version_number,
        'content': version.content,
        'content_format': version.content_format,
        'source_reference': json.loads(version.source_reference) if version.source_reference else [],
        'generated_by_task_id': version.generated_by_task_id,
        'change_summary': version.change_summary,
        'review_status': version.review_status,
        'created_by': version.created_by,
        'created_at': version.created_at.isoformat() + 'Z' if version.created_at else None,
    }


def list_section_versions(section_id):
    rows = ReportSectionVersion.query.filter_by(section_id=section_id).order_by(
        ReportSectionVersion.version_number.desc()).all()
    return [version_to_dict(v) for v in rows]


def restore_section_version(section_id, version_id, created_by=None):
    """把某个历史版本内容恢复为新的工作版本（不删除、不回写历史版本）。"""
    section = _section_or_error(section_id)
    if section.section_status == '已锁定':
        raise ReportError('已锁定章节不可恢复版本')
    version = ReportSectionVersion.query.get(version_id)
    if version is None or version.section_id != section.id:
        raise ReportError('版本不存在或不属于该章节')
    return save_section_version(
        section_id,
        {'content': version.content, 'content_format': version.content_format,
         'change_summary': '恢复自 V%d' % version.version_number,
         'source_reference': json.loads(version.source_reference) if version.source_reference else []},
        created_by=created_by,
    )


# ---- 报告状态 ----

def change_report_status(report_id, new_status):
    if new_status not in REPORT_STATUSES:
        raise ReportError('未知报告状态：%s' % new_status)
    report = get_report_or_error(report_id)
    allowed = _ALLOWED_REPORT_TRANSITIONS.get(report.report_status, set())
    if new_status not in allowed:
        raise ReportError('报告状态不允许从 %s 变更为 %s（允许：%s）'
                          % (report.report_status, new_status,
                             '、'.join(sorted(allowed)) or '无'))
    report.report_status = new_status
    db.session.commit()
    if new_status == '已完成':
        # DEV-001 阶段6 第9条：报告完成后约 4—5 天触发定时跟进任务
        # （"已完成"是终态，状态流转成功即调度；防御性，不影响状态流转主流程）
        _schedule_followup_after_completion(report_id)
    return report


def _schedule_followup_after_completion(report_id):
    """报告状态变为"已完成"后调度定时跟进（阶段6 第二期挂钩，防御性）。"""
    try:
        from web.services.followup_service import schedule_followup_for_report
        schedule_followup_for_report(report_id)
    except Exception:
        db.session.rollback()  # 调度/通知失败不影响报告状态流转结果


# ---- 版本差异比较（REPORT-001 §7.3） ----

def diff_versions(section_id, version_a, version_b, context_lines=3):
    """比较同章节两个版本的文本差异（difflib unified diff）。

    返回 {'a': 元信息, 'b': 元信息, 'diff': 行列表}；内容按行对比（Markdown）。
    """
    import difflib
    va = ReportSectionVersion.query.get(version_a)
    vb = ReportSectionVersion.query.get(version_b)
    for v in (va, vb):
        if v is None or v.section_id != section_id:
            raise ReportError('版本不存在或不属于该章节', 404)
    a_lines = (va.content or '').splitlines()
    b_lines = (vb.content or '').splitlines()
    diff_rows = list(difflib.unified_diff(
        a_lines, b_lines,
        fromfile='V%d' % va.version_number, tofile='V%d' % vb.version_number,
        lineterm='', n=context_lines))
    return {
        'section_id': section_id,
        'a': {'id': va.id, 'version_number': va.version_number,
              'created_at': va.created_at.isoformat() + 'Z' if va.created_at else None},
        'b': {'id': vb.id, 'version_number': vb.version_number,
              'created_at': vb.created_at.isoformat() + 'Z' if vb.created_at else None},
        'changed_lines': sum(1 for row in diff_rows
                             if row.startswith('+') and not row.startswith('+++')
                             or row.startswith('-') and not row.startswith('---')),
        'diff': diff_rows,
    }


# ---- 报告工作版本快照（REPORT-001 §7.1/7.2/7.3） ----

def create_snapshot(report_id, created_by=None, note=None, parent_snapshot_id=None,
                    source_type='manual', source_ref_id=None, changed_sections=None,
                    commit=True):
    """创建报告工作版本快照：记录各章节当前版本组合（Rn = Rn-1 + 1）。

    快照只增不改——历史事实不随章节后续修改变化；报告 current_version 同步推进。
    编制助手 N1 扩展（均为可选参数，兼容既有调用）：
      - parent_snapshot_id 缺省指向上一个快照（形成版本链）；
      - source_type / source_ref_id 记录来源（manual / assistant_change / rollback ...）；
      - changed_sections 缺省按父快照自动比较各章节版本指针得到（版本号/增删行数）。
    """
    report = get_report_or_error(report_id)
    items = []
    sections = ReportSection.query.filter_by(report_id=report.id).order_by(
        ReportSection.id.asc()).all()
    for section in sections:
        version = ReportSectionVersion.query.get(section.current_version_id) \
            if section.current_version_id else None
        items.append({
            'section_id': section.id,
            'section_code': section.section_code,
            'section_title': section.section_title,
            'version_id': version.id if version else None,
            'version_number': version.version_number if version else None,
            'section_status': section.section_status,
        })
    last = ReportSnapshot.query.filter_by(report_id=report.id).order_by(
        ReportSnapshot.id.desc()).first()
    if parent_snapshot_id is None and last is not None:
        parent_snapshot_id = last.id
    if changed_sections is None:
        parent = ReportSnapshot.query.get(parent_snapshot_id) if parent_snapshot_id else None
        changed_sections = _compute_changed_sections(parent, items)
    if not isinstance(changed_sections, (list, tuple)):
        changed_sections = []
    code = 'R%d' % ((int(last.snapshot_code[1:]) if last and last.snapshot_code[1:].isdigit() else 0) + 1)
    snapshot = ReportSnapshot(
        report_id=report.id,
        snapshot_code=code,
        snapshot_items=json.dumps(items, ensure_ascii=False),
        note=(note or '')[:300],
        created_by=created_by,
        parent_snapshot_id=parent_snapshot_id,
        source_type=source_type,
        source_ref_id=source_ref_id,
        changed_sections=json.dumps(changed_sections, ensure_ascii=False),
    )
    report.current_version = code
    db.session.add(snapshot)
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return snapshot


def _compute_changed_sections(parent, items):
    """按快照清单比较章节版本指针，返回变更章节摘要（含增删行数）。"""
    import difflib
    if parent is None:
        return []
    try:
        old_items = {row['section_id']: row for row in json.loads(parent.snapshot_items or '[]')}
    except (TypeError, ValueError):
        old_items = {}
    changed = []
    for item in items:
        old = old_items.get(item['section_id'])
        old_vid = old.get('version_id') if old else None
        if old_vid == item.get('version_id'):
            continue
        old_ver = ReportSectionVersion.query.get(old_vid) if old_vid else None
        new_ver = ReportSectionVersion.query.get(item['version_id']) if item.get('version_id') else None
        old_lines = (old_ver.content or '').splitlines() if old_ver else []
        new_lines = (new_ver.content or '').splitlines() if new_ver else []
        added = removed = 0
        for row in difflib.unified_diff(old_lines, new_lines, lineterm='', n=0):
            if row.startswith('+') and not row.startswith('+++'):
                added += 1
            elif row.startswith('-') and not row.startswith('---'):
                removed += 1
        changed.append({
            'section_id': item['section_id'],
            'section_code': item.get('section_code', ''),
            'section_title': item.get('section_title', ''),
            'from_version_id': old_vid,
            'from_version_number': old.get('version_number') if old else None,
            'to_version_id': item.get('version_id'),
            'to_version_number': item.get('version_number'),
            'added': added,
            'removed': removed,
        })
    return changed


def snapshot_to_dict(snapshot):
    return {
        'id': snapshot.id,
        'report_id': snapshot.report_id,
        'snapshot_code': snapshot.snapshot_code,
        'items': json.loads(snapshot.snapshot_items),
        'note': snapshot.note,
        'created_by': snapshot.created_by,
        'created_at': snapshot.created_at.isoformat() + 'Z' if snapshot.created_at else None,
        'parent_snapshot_id': getattr(snapshot, 'parent_snapshot_id', None),
        'source_type': getattr(snapshot, 'source_type', None) or 'manual',
        'source_ref_id': getattr(snapshot, 'source_ref_id', None),
        'changed_sections': _json_list(getattr(snapshot, 'changed_sections', None)),
    }


def _json_list(raw):
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def list_snapshots(report_id):
    rows = ReportSnapshot.query.filter_by(report_id=report_id).order_by(
        ReportSnapshot.id.desc()).all()
    return [snapshot_to_dict(row) for row in rows]


def _snapshot_or_error(report_id, snapshot_id):
    snapshot = ReportSnapshot.query.get(snapshot_id)
    if snapshot is None or snapshot.report_id != int(report_id):
        raise ReportError('快照不存在或不属于该报告', 404)
    return snapshot


def diff_snapshots(report_id, snapshot_a_id, snapshot_b_id):
    """比较两个工作版本快照：章节版本推进、状态变化、章节增删。

    返回 {'added': [], 'removed': [], 'changed': [{section_code, title, a:{...}, b:{...}}]}。
    """
    sa = _snapshot_or_error(report_id, snapshot_a_id)
    sb = _snapshot_or_error(report_id, snapshot_b_id)
    a_map = {item['section_id']: item for item in json.loads(sa.snapshot_items)}
    b_map = {item['section_id']: item for item in json.loads(sb.snapshot_items)}
    changed = []
    for section_id, b_item in b_map.items():
        a_item = a_map.get(section_id)
        if a_item is None:
            continue
        if (a_item['version_id'] != b_item['version_id']
                or a_item['section_status'] != b_item['section_status']):
            changed.append({
                'section_id': section_id,
                'section_code': b_item['section_code'],
                'section_title': b_item['section_title'],
                'a': {key: a_item[key] for key in ('version_id', 'version_number', 'section_status')},
                'b': {key: b_item[key] for key in ('version_id', 'version_number', 'section_status')},
            })
    return {
        'a': {'id': sa.id, 'snapshot_code': sa.snapshot_code},
        'b': {'id': sb.id, 'snapshot_code': sb.snapshot_code},
        'added': [{'section_id': sid, 'section_code': item['section_code'],
                   'section_title': item['section_title']}
                  for sid, item in b_map.items() if sid not in a_map],
        'removed': [{'section_id': sid, 'section_code': item['section_code'],
                     'section_title': item['section_title']}
                    for sid, item in a_map.items() if sid not in b_map],
        'changed': sorted(changed, key=lambda row: row['section_code']),
    }


# ---- 报告一致性检查（REPORT-001 §8.3 前置清单，规则版） ----

def check_report_consistency(report_id):
    """报告级规则检查（供"审核中→待确认"提交前人工核对）：

    1. 审核状态齐备性：叶子章节是否全部已审核/已锁定（根章节除外）；
    2. 引用来源空缺：已审核/已锁定章节的当前版本 source_reference 为空；
    3. 依赖影响未处理：章节存在"可能受影响/确认受影响/待重新计算/待重新编制"依赖；
    4. 章节状态汇总：各状态计数。

    只读不改任何状态；结果供项目负责人与最终审核参考。
    """
    report = get_report_or_error(report_id)
    sections = ReportSection.query.filter_by(report_id=report.id).all()
    section_ids = {section.id for section in sections}
    parent_ids = {section.parent_section_id for section in sections
                  if section.parent_section_id}
    leaf_sections = [section for section in sections if section.id not in parent_ids]

    unreviewed = [{'section_id': section.id, 'section_code': section.section_code,
                   'section_title': section.section_title,
                   'section_status': section.section_status}
                  for section in leaf_sections
                  if section.section_status not in ('已审核', '已锁定')]

    missing_refs = []
    for section in leaf_sections:
        if section.section_status not in ('已审核', '已锁定') or not section.current_version_id:
            continue
        version = ReportSectionVersion.query.get(section.current_version_id)
        if version is not None and not json.loads(version.source_reference or '[]'):
            missing_refs.append({'section_id': section.id,
                                 'section_code': section.section_code,
                                 'section_title': section.section_title})

    unhandled_deps = []
    if section_ids:
        from web.report_models import SectionDataDependency
        dep_rows = SectionDataDependency.query.filter(
            SectionDataDependency.section_id.in_(section_ids),
            SectionDataDependency.impact_status.in_(
                ('可能受影响', '确认受影响', '待重新计算', '待重新编制'))).all()
        section_map = {section.id: section for section in sections}
        for dep in dep_rows:
            section = section_map.get(dep.section_id)
            unhandled_deps.append({
                'dependency_id': dep.id,
                'section_id': dep.section_id,
                'section_code': section.section_code if section else None,
                'data_type': dep.data_type,
                'data_ref_id': dep.data_ref_id,
                'impact_status': dep.impact_status,
            })

    status_counts = {}
    for section in leaf_sections:
        status_counts[section.section_status] = status_counts.get(section.section_status, 0) + 1

    return {
        'report_id': report.id,
        'report_status': report.report_status,
        'leaf_section_count': len(leaf_sections),
        'unreviewed_sections': unreviewed,
        'missing_source_refs': missing_refs,
        'unhandled_dependencies': unhandled_deps,
        'status_counts': status_counts,
        'ready_for_confirm': not (unreviewed or unhandled_deps),
    }

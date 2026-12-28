"""编制助手（N1）：项目级对话、问答、许愿修改（变更集）与整本生成计划。

明确边界：
- 对话按项目保存（一个项目一条会话）；所有修改先形成变更集，用户确认前不写章节版本；
- 只做增量修改：只生成受影响章节 / 片段的新版本，未涉及章节版本不变；
- 问答只读、必须带来源；无记录时明确写“未记录 / 未查到”；不修改合同 / 开票 / 结款等正式字段；
- 整本生成先给计划，确认后按现有 AiTask 队列逐章创建任务（wf-11-report-section-drafting）；
- 当前版本为确定性解析（关键词 / 明确替换指令）。需要大模型自由改写的场景后续经 Dify 规划
  工作流接入（见计划 N0），不得在未接入时假装已完成。
"""

import datetime
import json
import os
import re
import uuid

from flask import current_app

from web.extensions import db
from web.models import Attachment, Project, User
from web.document_models import ProjectFact
from web.report_models import Report, ReportSection, ReportSectionVersion, ReportSnapshot
from web.assistant_models import (
    AssistantChangeItem,
    AssistantChangeSet,
    AssistantConversation,
    AssistantMessage,
)
from web.services import report_service, version_service
from web.services.report_service import ReportError

try:  # 计算记录表可能在某些最小测试库中未注册
    from web.calc_models import CalculationRecord
except Exception:  # pragma: no cover
    CalculationRecord = None


class AssistantError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _now():
    return datetime.datetime.utcnow()


def _iso(dt):
    return dt.isoformat() + 'Z' if dt else None


def _json_loads(raw, default):
    if not raw:
        return default
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


# ---------------------------------------------------------------------------
# 对话 / 变更集序列化
# ---------------------------------------------------------------------------

def conversation_to_dict(conv):
    return {
        'id': conv.id,
        'project_id': conv.project_id,
        'created_by': conv.created_by,
        'created_at': _iso(conv.created_at),
        'updated_at': _iso(conv.updated_at),
    }


def message_to_dict(msg):
    return {
        'id': msg.id,
        'role': msg.role,
        'content': msg.content,
        'kind': msg.kind or 'text',
        'meta': _json_loads(msg.meta_json, {}),
        'created_at': _iso(msg.created_at),
    }


def change_item_to_dict(item):
    return {
        'id': item.id,
        'change_set_id': item.change_set_id,
        'section_id': item.section_id,
        'section_code': item.section_code or '',
        'section_title': item.section_title or '',
        'base_version_id': item.base_version_id,
        'base_version_number': item.base_version_number,
        'new_content': item.new_content,
        'diff_text': item.diff_text or '',
        'added_lines': item.added_lines or 0,
        'removed_lines': item.removed_lines or 0,
        'added': item.added_lines or 0,
        'removed': item.removed_lines or 0,
        'reason': item.reason or '',
        'status': item.status,
        'applied_version_id': item.applied_version_id,
        'applied_at': _iso(item.applied_at),
        'error_message': item.error_message,
    }


def change_set_to_dict(cs, with_items=True):
    items = AssistantChangeItem.query.filter_by(change_set_id=cs.id).order_by(
        AssistantChangeItem.section_code.asc(), AssistantChangeItem.id.asc()).all()
    payload = _json_loads(cs.payload_json, {})
    data = {
        'id': cs.id,
        'project_id': cs.project_id,
        'conversation_id': cs.conversation_id,
        'report_id': cs.report_id,
        'kind': cs.kind,
        'status': cs.status,
        'reason': cs.reason or '',
        'summary': cs.summary or '',
        'snapshot_id': cs.snapshot_id,
        'created_at': _iso(cs.created_at),
        'applied_at': _iso(cs.applied_at),
        'section_count': len(items),
        'payload': payload,
    }
    if with_items:
        data['items'] = [change_item_to_dict(row) for row in items]
    return data


def get_or_create_conversation(project_id, user_id):
    conv = AssistantConversation.query.filter_by(project_id=project_id).first()
    if conv is None:
        conv = AssistantConversation(project_id=project_id, created_by=user_id)
        db.session.add(conv)
        db.session.flush()
    return conv


def conversation_history(project_id):
    conv = AssistantConversation.query.filter_by(project_id=project_id).first()
    if conv is None:
        return None, [], []
    msgs = AssistantMessage.query.filter_by(conversation_id=conv.id).order_by(
        AssistantMessage.id.asc()).all()
    pending = AssistantChangeSet.query.filter_by(project_id=project_id, status='待确认').order_by(
        AssistantChangeSet.id.desc()).all()
    return conv, msgs, pending


# ---------------------------------------------------------------------------
# 问答（只读、带来源）
# ---------------------------------------------------------------------------

def _src(type_, label, ref_id=None):
    row = {'type': type_, 'label': label}
    if ref_id is not None:
        row['id'] = ref_id
    return row


def _fmt_money(value):
    if value is None:
        return '未填写'
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number):
        return '%s' % format(int(number), ',')
    return ('%.2f' % number).rstrip('0').rstrip('.')


def _attachment_sources(attachments):
    return [_src('file', '资料《%s》（%s）' % (a.filename, a.file_type or '资料'), a.id) for a in attachments]


def _answer_contract(project, text):
    attachments = Attachment.query.filter_by(project_id=project.id).order_by(
        Attachment.upload_time.desc(), Attachment.id.desc()).all()
    contracts = [a for a in attachments if (a.file_type or '') == 'contract']
    refs = [a for a in attachments if (a.file_type or '') == 'reference']
    lines = []
    if contracts:
        lines.append('资料区有 %d 份合同类附件：' % len(contracts))
        for a in contracts[:10]:
            lines.append('- 《%s》%s' % (a.filename, ('，上传时间 ' + a.upload_time.strftime('%Y-%m-%d %H:%M')) if a.upload_time else ''))
    else:
        lines.append('资料区未找到合同类附件，因此无法确认合同原件是否已签回或存放在哪份文件。')
    lines.append('系统项目字段：合同状态=%s，合同金额=%s 万元。' % (
        project.contract_status or '未填写', _fmt_money(project.contract_amount)))
    if refs:
        lines.append('参考资料：' + '、'.join('《%s》' % a.filename for a in refs[:5]) + '。')
    sources = [_src('field', '项目字段：合同状态 / 合同金额', project.id)] + _attachment_sources(contracts)
    if not contracts:
        sources.append(_src('file', '资料区：未找到合同类附件'))
    return '\n'.join(lines), sources


def _answer_payment(project, text):
    lines = [
        '系统项目字段（截至查询时）：',
        '- 结款状态：%s' % (project.payment_settlement_status or project.payment_status or '未填写'),
        '- 合同金额：%s 万元；已结款 / 已收金额：%s 万元' % (
            _fmt_money(project.contract_amount), _fmt_money(project.settled_amount)),
        '- 开票状态：%s；已开票金额：%s 万元' % (
            project.invoice_status or '未填写', _fmt_money(project.invoiced_amount)),
    ]
    if not (project.payment_status or project.payment_settlement_status or project.settled_amount):
        lines.append('提示：系统未填写结款相关字段，不等于项目一定未结款；请以合同 / 回款凭据为准。')
    sources = [_src('field', '项目字段：结款状态 / 已结款金额 / 开票状态', project.id)]
    return '\n'.join(lines), sources


def _answer_facts(project, text):
    facts = ProjectFact.query.filter_by(project_id=project.id).order_by(ProjectFact.id.asc()).all()
    confirmed = [f for f in facts if f.verification_status == '已确认']
    pool = confirmed or facts
    keywords = [kw for kw in ('项目单位', '建设单位', '业主', '总投资', '投资', '建设内容', '建筑面积') if kw in text]
    matched = []
    for f in pool:
        hay = '%s %s %s' % (f.fact_name or '', f.fact_type or '', f.fact_value or '')
        if not keywords or any(k in hay for k in keywords):
            matched.append(f)
    lines = []
    sources = []
    tag = '已确认' if confirmed else '待确认'
    for f in matched[:12]:
        lines.append('- %s：%s%s（%s）' % (f.fact_name, f.fact_value or '', (' ' + f.unit) if f.unit else '', tag))
        sources.append(_src('fact', '项目事实：%s（%s）' % (f.fact_name, f.verification_status or '待确认'), f.id))
    if not matched:
        lines.append('未从项目事实中找到与“%s”直接匹配的内容（共 %d 条事实，%d 条已确认）。' % (
            '、'.join(keywords) or '问题', len(facts), len(confirmed)))
    if project.total_investment is not None and ('总投资' in text or '投资' in text):
        lines.append('- 系统字段：项目总投资 %s 万元。' % _fmt_money(project.total_investment))
        sources.append(_src('field', '项目字段：总投资', project.id))
    if not confirmed and facts:
        lines.append('提示：以上事实目前均为候选事实（待确认），仅供参考。')
    return '\n'.join(lines), sources


def _version_rows(project_id):
    return (db.session.query(ReportSectionVersion, ReportSection, Report)
            .join(ReportSection, ReportSectionVersion.section_id == ReportSection.id)
            .join(Report, ReportSection.report_id == Report.id)
            .filter(Report.project_id == project_id)
            .order_by(ReportSectionVersion.id.desc()).all())


def _answer_counts(project, text):
    rows = _version_rows(project.id)
    snapshots = (db.session.query(ReportSnapshot).join(Report, ReportSnapshot.report_id == Report.id)
                 .filter(Report.project_id == project.id).all())
    sets = AssistantChangeSet.query.filter_by(project_id=project.id, status='已应用').all()
    lines = [
        '“改过多少次”要区分口径（不混成一个数）：',
        '- 章节新增版本：%d 个（按章节版本记录计，含 AI 起草 / 人工保存 / 回滚）' % len(rows),
        '- 报告版本（快照）：%d 个（R 编号）' % len(snapshots),
        '- 已应用的 AI 变更集：%d 个' % len(sets),
    ]
    sources = [_src('version', '报告章节版本 / 报告快照 / AI 变更集记录')]
    round_rows = rows[:10]
    if round_rows:
        lines.append('最近章节版本：')
        for ver, sec, rep in round_rows[:5]:
            when = ver.created_at.strftime('%Y-%m-%d %H:%M') if ver.created_at else '时间未记录'
            why = ver.change_summary or '未记录原因'
            lines.append('- %s · %s %s · V%d · %s' % (when, sec.section_code or '', sec.section_title or '', ver.version_number, why))
    return '\n'.join(lines), sources


def _answer_why(project, text):
    # 优先：已应用的 AI 变更集（有原话、时间）
    sets = AssistantChangeSet.query.filter_by(project_id=project.id, status='已应用').order_by(
        AssistantChangeSet.id.desc()).limit(5).all()
    lines = []
    sources = []
    if sets:
        lines.append('最近的 AI 修改记录（有明确原因）：')
        for cs in sets:
            when = (cs.applied_at or cs.created_at).strftime('%Y-%m-%d %H:%M')
            lines.append('- %s：%s（变更集 #%d）' % (when, (cs.reason or cs.summary or '未记录原因')[:180], cs.id))
            sources.append(_src('change_set', 'AI 变更集 #%d：%s' % (cs.id, (cs.reason or cs.summary or '')[:80]), cs.id))
    rows = _version_rows(project.id)[:8]
    with_summary = [(v, s, r) for v, s, r in rows if (v.change_summary or '').strip()]
    if with_summary:
        lines.append('带修改说明的章节版本：')
        for ver, sec, rep in with_summary[:5]:
            when = ver.created_at.strftime('%Y-%m-%d %H:%M') if ver.created_at else '时间未记录'
            lines.append('- %s · %s V%d：%s' % (when, sec.section_title or '', ver.version_number, ver.change_summary))
            sources.append(_src('version', '章节《%s》V%d' % (sec.section_title or '', ver.version_number), ver.id))
    if not lines:
        return ('未找到有记录的修改原因：系统历史上没有保存修改说明，可能是手工编辑或早期 AI 生成。'
                '我无法推断原因，就如实标为“未记录”。以后的 AI 修改会强制记录何时、为什么、改了什么。'), [_src('version', '章节版本 / 变更集：无原因记录')]
    lines.append('说明：早期版本的修改说明多为空或“恢复自 Vn”，无记录的原因如实标为“未记录”。')
    return '\n'.join(lines), sources


def _answer_timeline_summary(project, text):
    from web.services import timeline_service
    data = timeline_service.build_project_timeline(project.id, limit=20)
    counts = data['counts']
    lines = ['时间线概览（最近 %d 条）：' % len(data['events'])]
    for ev in data['events'][:10]:
        lines.append('- %s · %s：%s' % ((ev.get('time') or '')[:16].replace('T', ' '), ev.get('title', ''), (ev.get('detail') or '')[:90]))
    lines.append('口径：章节版本 %d 个 / 报告版本 %d 个 / 已应用 AI 变更 %d 个 / 正式成果 %d 个。' % (
        counts.get('section_versions', 0), counts.get('report_versions', 0),
        counts.get('change_sets', 0), counts.get('deliverables', 0)))
    return '\n'.join(lines), [_src('version', '项目时间线')]


def _answer_overview(project, text):
    lines = ['我是编制助手（当前为 N1 能力：项目问答、单章/整本生成计划、明确的“把 X 改成 Y”修改、版本管理）。项目《%s》概况：' % project.name,
             '- 项目类型：%s；地点：%s' % (project.project_type or '未填写', project.location or '未填写'),
             '- 合同状态：%s；结款状态：%s' % (project.contract_status or '未填写', project.payment_settlement_status or project.payment_status or '未填写')]
    lines.append('你可以问我：合同有没有签回来、结款了没有、改过几次、为什么改；也可以说：生成整本报告 / 生成第 4 章 / 把第 4 章的“旧内容”改成“新内容”。')
    return '\n'.join(lines), [_src('field', '项目字段', project.id)]


def _is_question(text):
    if '?' in text or '？' in text:
        return True
    for kw in ('为什么', '为何', '几次', '多少', '在哪', '哪里', '有没有', '是否', '哪些', '什么', '怎么',
               '吗', '多久', '何时', '哪份', '哪一章', '哪一个'):
        if kw in text:
            return True
    return False


# ---------------------------------------------------------------------------
# 意图解析与处理
# ---------------------------------------------------------------------------

def _resolve_report(project, report_id=None):
    if report_id:
        try:
            report = Report.query.get(int(report_id))
        except (TypeError, ValueError):
            report = None
        if report is not None and report.project_id == project.id:
            return report
    return Report.query.filter_by(project_id=project.id).order_by(Report.id.desc()).first()


def _all_sections(report):
    return ReportSection.query.filter_by(report_id=report.id).order_by(ReportSection.id.asc()).all()


def _mentioned_codes(text):
    codes = []
    for m in re.finditer(r'第\s*(\d+(?:\.\d+)?)\s*[章节]', text):
        codes.append(m.group(1))
    for m in re.finditer(r'第\s*(\d+(?:\.\d+)?)\s*(?:部分|点)', text):
        codes.append(m.group(1))
    # 独立小数编号（如 4.2 节 / 4.2 章）避免匹配版本号 V1.2
    for m in re.finditer(r'(?<![\d.Vv])(\d+\.\d+)\s*[章节]', text):
        codes.append(m.group(1))
    out = []
    for c in codes:
        if c not in out:
            out.append(c)
    return out


def _sections_for_codes(report, codes):
    """编码 -> 目标叶子章节（父章节含子章节时展开为其叶子）。"""
    all_sections = _all_sections(report)
    by_id = {s.id: s for s in all_sections}
    children = {}
    for s in all_sections:
        if s.parent_section_id:
            children.setdefault(s.parent_section_id, []).append(s)
    result = []
    for code in codes:
        matches = [s for s in all_sections if (s.section_code or '') == code]
        for sec in matches:
            if sec.id in children:
                stack = list(children[sec.id])
                while stack:
                    node = stack.pop(0)
                    if node.id in children:
                        stack.extend(children[node.id])
                    else:
                        result.append(node)
            else:
                result.append(sec)
    seen = set()
    unique = []
    for sec in result:
        if sec.id not in seen:
            seen.add(sec.id)
            unique.append(sec)
    return unique


def _parse_replacement(text):
    """解析“把 X 改成 Y / 将 X 替换为 Y”。返回 (old, new) 或 None。"""
    for pattern in (
        r'(?:把|将)\s*(.+?)\s*(?:全部)?(?:改成|改为|替换为|替换成|换成|变更为)\s*(.+?)\s*(?:[，。；;！!？?\n]|$)',
        r'(.+?)\s*(?:全部)?(?:改成|改为|替换为|替换成|换成|变更为)\s*(.+?)\s*(?:[，。；;！!？?\n]|$)',
    ):
        m = re.search(pattern, text)
        if m:
            old = m.group(1).strip().strip('“”"\'「」『』 ')
            new = m.group(2).strip().strip('“”"\'「」『』 ')
            if old and new and old != new:
                return old, new
    return None


def _opinion_replacement(item):
    """从一条修改意见中提取明确的“把/将 X 改为 Y”替换指令。

    只接受带“把/将”的明确替换写法；类似“1.2 项目单位概况中的项目单位应改为 XX”
    这类语义改写返回 None，留给人工处理或后续大模型工作流，不自动生成变更。
    """
    text = item or ''
    stripped = re.sub(r'第\s*\d+(?:\.\d+)*\s*[章节]\s*(?:中的|里的|的)?\s*[，,、:：]?', '', text)
    # 裸章节号只剥离位于条目开头或“把/将”之后的部分，避免误伤引号内的旧文本
    stripped = re.sub(
        r'(?:^|(?<=[把将：:，,；;]))\s*\d+(?:\.\d+)*\s*[章节]\s*(?:中的|里的|的)?\s*[，,、:：]?',
        '', stripped)
    stripped = re.sub(r'^\s*\d+(?:\.\d+)*\s*(?:[：:、，,]|\s)\s*', '', stripped)
    stripped = re.sub(r'(把|将)\s*(?:全文|全部章节|所有章节|每一章|整篇|本章|当前章节|这一章)\s*(?:中的|里的|的)?', r'\1', stripped)
    match = re.search(
        r'(?:把|将)\s*(.+?)\s*(?:全部|都)?\s*(?:改成|改为|替换为|替换成|换成|变更为)\s*(.+?)\s*(?:[，。；;！!？?\n]|$)',
        stripped)
    if not match:
        return None
    old = match.group(1).strip().strip('“”"\'‘’「」『』 ')
    new = match.group(2).strip().strip('“”"\'‘’「」『』 ')
    if not old or not new or old == new:
        return None
    return old, new


def _opinion_codes(item):
    """提取一条意见提到的章节编号（优先用于确定替换目标）。"""
    text = item or ''
    codes = list(_mentioned_codes(text))
    for match in re.finditer(r'(?<![\d.Vv])(\d+(?:\.\d+)*)\s*[章节]', text):
        code = match.group(1)
        if code not in codes:
            codes.append(code)
    # “1.2 项目单位概况…”“4 把 …”这类条目开头的裸编号
    match = re.match(r'^\s*(\d+(?:\.\d+)*)(?![\d.])', text)
    if match:
        code = match.group(1)
        if code not in codes:
            codes.append(code)
    return codes


def _create_message(conv, project, role, content, kind='text', meta=None, user_id=None):
    msg = AssistantMessage(
        conversation_id=conv.id, project_id=project.id, role=role,
        content=content, kind=kind,
        meta_json=json.dumps(meta or {}, ensure_ascii=False), user_id=user_id)
    db.session.add(msg)
    db.session.flush()
    return msg


def _reply(conv, project, content, kind='text', meta=None):
    msg = _create_message(conv, project, 'assistant', content, kind=kind, meta=meta or {})
    conv.updated_at = _now()
    return msg


def _create_task_for_section(project, user_id, report, section, idempotency_key=None):
    from web.services import ai_task_service
    title = ('%s %s' % (section.section_code or '', section.section_title or '')).strip()
    return ai_task_service.create_task(
        project_id=project.id,
        initiator_user_id=user_id,
        task_type='wf-11-report-section-drafting',
        task_name=('编制助手·起草 ' + title)[:100],
        workflow_code='wf-11-report-section-drafting',
        input_payload={'report_id': report.id, 'section_id': section.id},
        idempotency_key=idempotency_key,
    )


def _active_deliverable_guard(report_id):
    """报告存在未废止的正式成果时禁止助手写章节（REPORT-001 §10.3 成果保护）。"""
    from web.services import deliverable_service
    if deliverable_service.has_active_deliverable(report_id):
        raise AssistantError('该报告存在未废止的正式成果，受成果保护，不能直接修改或回滚；请先按正式成果流程废止后再修订。', 409)


def _explicit_replace_request(text):
    """判断是否明确的“把 X 改成 Y”指令（仅用于意图排序，真正解析在 _handle_modify）。"""
    if not any(k in text for k in ('改成', '改为', '替换为', '替换成', '换成', '变更为')):
        return False
    stripped = re.sub(r'第\s*\d+(?:\.\d+)?\s*[章节]\s*(?:中的|里的|的)?\s*[，,、:：]?', '', text)
    stripped = re.sub(r'(把|将)\s*(?:全文|全部章节|所有章节|每一章|整篇|本章|当前章节|这一章)\s*(?:中的|里的|的)?', r'\1', stripped)
    return _parse_replacement(stripped) is not None


def _read_parsed_text(attachment):
    """读取最近一次解析任务的纯文本（若尚未解析 / 失败返回 None）。"""
    from web.document_models import FileParseTask
    task = FileParseTask.query.filter_by(file_id=attachment.id).order_by(FileParseTask.id.desc()).first()
    if task is None or task.status not in ('已完成', '需OCR'):
        return None
    ref = (task.extracted_content_reference or '').strip()
    if not ref:
        return None
    base = os.path.abspath(current_app.config['UPLOAD_FOLDER'])
    path = os.path.abspath(os.path.join(base, ref))
    if os.path.commonpath([base, path]) != base or not os.path.isfile(path):
        return None
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as handle:
            return handle.read()
    except OSError:
        return None


def _split_opinion_items(text):
    """规则拆分修改意见条目：优先按编号行（1. / （1） / 一、等），否则按非空行。"""
    lines = [ln.strip() for ln in (text or '').splitlines() if ln.strip()]
    if not lines:
        return []
    marker = re.compile(r'^\s*(?:\d+\s*[\.、．)）]|[（(]\s*\d+\s*[)）]|[一二三四五六七八九十]+\s*[、.．)）]|[-*•]\s)')
    items = []
    current = None
    for line in lines:
        if marker.match(line):
            if current:
                items.append(current)
            current = re.sub(r'^\s*(?:\d+\s*[\.、．)）]|[（(]\s*\d+\s*[)）]|[一二三四五六七八九十]+\s*[、.．)）]|[-*•]\s)\s*', '', line).strip()
        elif current is not None:
            current += ' ' + line
        elif len(line) >= 6:
            current = line
    if current:
        items.append(current)
    return [it for it in items if it and len(it) >= 4][:30]


def _answer_opinions(project, text, user=None, report=None, conv=None):
    """修改意见处理（规则版）：拆解意见、定位建议章节，并对明确替换生成待确认变更集。

    只生成 AssistantChangeSet（待确认），不直接改写章节正文；应用仍走 apply_change_set。
    返回 (content, sources, change_set)；没有可执行替换时 change_set 为 None，回复与原有建议一致。
    """
    attachments = Attachment.query.filter_by(project_id=project.id).order_by(
        Attachment.upload_time.desc(), Attachment.id.desc()).all()
    opinions = [a for a in attachments if (a.file_type or '') == 'opinion' or '意见' in (a.filename or '')]
    if not opinions:
        return ('资料区还没有修改意见类资料。请上传文件并把资料类型选为「修改意见」，点“解析资料”后再让我分析。',
                [_src('file', '资料区：未找到修改意见资料')], None)
    report = report if report is not None else _resolve_report(project)
    sections = _all_sections(report) if report else []
    lines = []
    sources = []
    total = 0
    all_items = []
    for pos, att in enumerate(opinions):
        text_body = _read_parsed_text(att)
        show = pos < 5
        if not text_body:
            if show:
                lines.append('- 《%s》尚未解析成功或无可用文本，请先在资料区点“解析资料”。' % att.filename)
                sources.append(_src('file', '修改意见《%s》（待解析）' % att.filename, att.id))
            continue
        items = _split_opinion_items(text_body)
        for idx, item in enumerate(items, start=1):
            all_items.append((att, idx, item))
        if not show:
            continue
        total += len(items)
        lines.append('《%s》共拆出 %d 条意见（规则拆分，未经大模型语义改写）：' % (att.filename, len(items)))
        sources.append(_src('file', '修改意见《%s》' % att.filename, att.id))
        for idx, item in enumerate(items[:20], start=1):
            matched = []
            for sec in sections:
                title = (sec.section_title or '').strip()
                if len(title) >= 2 and title in item:
                    matched.append(sec)
            if not matched:
                for sec in sections:
                    if (sec.section_code or '') and re.search(r'(?<![\d.])' + re.escape(sec.section_code) + r'(?![\d.])', item):
                        matched.append(sec)
            if matched:
                matched = matched[:3]
                suggest = '建议定位：' + '；'.join('%s %s' % (s.section_code or '', s.section_title or '') for s in matched) + '。请按该意见核对并在章节中修改。'
                for s in matched:
                    sources.append(_src('version', '章节《%s %s》' % (s.section_code or '', s.section_title or ''), s.id))
            else:
                suggest = '未自动匹配到具体章节，建议：由负责人手动指派章节或确认意见适用范围。'
            lines.append('%d. 意见：%s' % (idx, item[:280] + ('…' if len(item) > 280 else '')))
            lines.append('   建议：' + suggest)

    # 对明确替换指令汇总生成一个待确认变更集；同一章节多条替换按意见顺序应用到副本
    working = {}
    applied_opinions = []
    unmatched = []
    for att, idx, item in all_items:
        pair = _opinion_replacement(item)
        if pair is None:
            continue
        old, new = pair
        base_info = {'attachment_id': att.id, 'attachment_name': att.filename,
                     'item_index': idx, 'item': item, 'old': old, 'new': new}
        if report is None:
            unmatched.append(dict(base_info, reason='当前项目还没有报告，无法定位可修改章节'))
            continue
        codes = _opinion_codes(item)
        if codes:
            targets = _sections_for_codes(report, codes)
        else:
            targets = version_service.leaf_sections(report.id)
        if not targets:
            reason = ('未找到章节 %s' % '、'.join(codes)) if codes else '报告中没有可修改的叶子章节'
            unmatched.append(dict(base_info, reason=reason))
            continue
        touched = []
        missing = []
        no_content = []
        for sec in targets:
            if sec.id not in working:
                cur = ReportSectionVersion.query.get(sec.current_version_id) if sec.current_version_id else None
                if cur is None or not (cur.content or ''):
                    no_content.append(sec)
                    continue
                working[sec.id] = {'section': sec, 'cur': cur, 'original': cur.content,
                                   'content': cur.content, 'ops': []}
            row = working[sec.id]
            if old not in row['content']:
                missing.append(sec)
                continue
            row['content'] = row['content'].replace(old, new)
            row['ops'].append({'attachment_id': att.id, 'attachment_name': att.filename,
                               'item_index': idx, 'item': item, 'old': old, 'new': new})
            if sec.id not in touched:
                touched.append(sec.id)
        if touched:
            applied_opinions.append(dict(base_info, section_ids=touched,
                                         section_codes=[(working[sid]['section'].section_code or '') for sid in touched]))
        else:
            if no_content and not missing:
                reason = '目标章节尚无正文版本'
            else:
                scope = ('章节 %s' % '、'.join(codes)) if codes else '所有叶子章节'
                reason = '未在%s找到旧文本“%s”' % (scope, old[:60])
            unmatched.append(dict(base_info, reason=reason))

    rows = []
    effective = []
    if report is not None:
        changed_ids = set()
        for sec_id, row in working.items():
            if not row['ops'] or row['content'] == row['original']:
                continue
            added, removed, diff_text = version_service._diff_stats(row['original'], row['content'])
            rows.append({'section': row['section'], 'cur': row['cur'], 'new_content': row['content'],
                         'added': added, 'removed': removed, 'diff_text': diff_text, 'ops': row['ops']})
            changed_ids.add(sec_id)
        order = {s.id: i for i, s in enumerate(sections)}
        rows.sort(key=lambda r: order.get(r['section'].id, 0))
        effective = [op for op in applied_opinions if any(sid in changed_ids for sid in op['section_ids'])]

    if rows:
        if conv is None:
            conv = AssistantConversation.query.filter_by(project_id=project.id).first()
            if conv is None and user is not None:
                conv = get_or_create_conversation(project.id, user.id)
        for row in rows:
            row['reason'] = '；'.join(
                '《%s》第%d条：%s' % (op['attachment_name'], op['item_index'], op['item'][:160])
                for op in row['ops'])
        reason_text = '\n'.join(
            '《%s》第%d条：%s' % (op['attachment_name'], op['item_index'], op['item'][:200])
            for op in effective)
        summary = '按修改意见自动替换：%d 条意见、%d 个章节' % (len(effective), len(rows))
        attachment_ids = []
        for op in effective:
            if op['attachment_id'] not in attachment_ids:
                attachment_ids.append(op['attachment_id'])
        payload = {
            'source': 'opinion',
            'attachment_ids': attachment_ids,
            'opinions': [{
                'attachment_id': op['attachment_id'], 'attachment_name': op['attachment_name'],
                'item_index': op['item_index'], 'item': op['item'][:500],
                'old': op['old'], 'new': op['new'],
                'section_ids': op['section_ids'], 'section_codes': op['section_codes'],
            } for op in effective],
            'unmatched_opinions': [{
                'attachment_id': u['attachment_id'], 'attachment_name': u['attachment_name'],
                'item_index': u['item_index'], 'item': u['item'][:300], 'reason': u['reason'],
            } for u in unmatched],
        }
        cs = AssistantChangeSet(
            project_id=project.id, conversation_id=conv.id if conv else None, report_id=report.id,
            kind='section_modify', status='待确认', reason=reason_text, summary=summary[:300],
            created_by=getattr(user, 'id', None),
            payload_json=json.dumps(payload, ensure_ascii=False))
        db.session.add(cs)
        db.session.flush()
        for row in rows:
            sec, cur = row['section'], row['cur']
            db.session.add(AssistantChangeItem(
                change_set_id=cs.id, project_id=project.id, report_id=report.id, section_id=sec.id,
                section_code=sec.section_code or '', section_title=sec.section_title or '',
                base_version_id=cur.id, base_version_number=cur.version_number,
                new_content=row['new_content'], new_content_format=cur.content_format or 'markdown',
                diff_text=row['diff_text'], added_lines=row['added'], removed_lines=row['removed'],
                reason=row['reason'], source_kind='opinion', status='待确认'))
            sources.append(_src('version', '章节《%s %s》当前 V%d' % (
                sec.section_code or '', sec.section_title or '', cur.version_number), cur.id))
        db.session.flush()
        msg_lines = [
            '我从修改意见中识别到 %d 条可执行替换、涉及 %d 个章节，已生成待确认变更集 #%d（状态：待确认）。' % (
                len(effective), len(rows), cs.id),
            '拟修改章节（仅预览，尚未写入）：',
        ]
        for row in rows:
            sec = row['section']
            msg_lines.append('- %s %s：当前 V%d → 待确认新版本；增 %d 行 / 删 %d 行' % (
                sec.section_code or '', sec.section_title or '', row['cur'].version_number,
                row['added'], row['removed']))
        if unmatched:
            msg_lines.append('未匹配、未应用的意见：')
            for u in unmatched:
                msg_lines.append('- 《%s》第%d条：%s（%s）' % (
                    u['attachment_name'], u['item_index'], u['item'][:120], u['reason']))
        msg_lines.append('以下为逐条意见分析与修改建议（未识别为明确“把 X 改为 Y / 将 X 替换为 Y”的意见不会自动应用）：')
        msg_lines.extend(lines)
        msg_lines.append('说明：已生成待确认变更集 #%d，尚未改写任何章节正文；请在页面点击「应用」确认后才会写入章节新版本（应用时若章节已被修改，方案会标为过期）。' % cs.id)
        return '\n'.join(msg_lines), sources, cs

    if unmatched:
        lines.append('已识别到明确替换指令，但未生成变更集：')
        for u in unmatched:
            lines.append('- 《%s》第%d条：%s（%s）' % (
                u['attachment_name'], u['item_index'], u['item'][:120], u['reason']))
    lines.append('说明：以上为修改建议，尚未改写任何章节正文；如需按明确改法修改，可直接对助手说“把第 X 章的‘旧表述’改成‘新表述’”，生成待确认变更集。')
    return '\n'.join(lines), sources, None


def _handle_generate(conv, project, user, text, report, section_id=None):
    if report is None:
        return {'content': '当前项目还没有报告。请先在报告工作区创建报告（按 304 大纲初始化章节），再让我生成。', 'kind': 'text', 'meta': {}}
    from web.services import deliverable_service
    if deliverable_service.has_active_deliverable(report.id):
        return {'content': '该报告存在未废止的正式成果，受成果保护，不能直接重新起草或生成整本；请先按正式成果流程处理。', 'kind': 'error', 'meta': {}}
    structure = version_service.validate_report_structure(report)
    codes = _mentioned_codes(text)
    full = any(k in text for k in ('整本', '全部章节', '全部', '整篇', '全文', '所有章节'))
    targets = []
    if full:
        targets = version_service.leaf_sections(report.id)
    elif codes:
        targets = _sections_for_codes(report, codes)
    elif section_id:
        sec = ReportSection.query.get(section_id)
        if sec is not None and sec.report_id == report.id:
            targets = _sections_for_codes(report, [sec.section_code]) or [sec]
    if not targets:
        return {'content': '请告诉我生成整本报告，或指定要生成的章节（例如“生成第 4 章” / “生成 4.2 节”），也可以在左侧选中章节后再说。', 'kind': 'text', 'meta': {}}
    if full and not structure['ok']:
        names = '、'.join(row['title'] for row in structure['missing'][:12])
        return {'content': '304 大纲必备章节不全，暂不能生成整本：缺少 %d 项（%s%s）。请先补齐章节结构（只增不减）。' % (
            len(structure['missing']), names, ' 等' if len(structure['missing']) > 12 else ''), 'kind': 'error', 'meta': {'structure': structure}}
    if full:
        # 整本：先出计划，确认后为每个叶子章节创建起草任务
        summary = '生成整本报告（%d 章）' % len(targets)
        cs = AssistantChangeSet(
            project_id=project.id, conversation_id=conv.id, report_id=report.id,
            kind='report_generation', status='待确认', reason=text, summary=summary,
            created_by=user.id,
            payload_json=json.dumps({'structure': structure, 'planned_task_count': len(targets)}, ensure_ascii=False))
        db.session.add(cs)
        db.session.flush()
        for sec in targets:
            cur = ReportSectionVersion.query.get(sec.current_version_id) if sec.current_version_id else None
            db.session.add(AssistantChangeItem(
                change_set_id=cs.id, project_id=project.id, report_id=report.id, section_id=sec.id,
                section_code=sec.section_code or '', section_title=sec.section_title or '',
                base_version_id=cur.id if cur else None,
                base_version_number=cur.version_number if cur else None,
                new_content=None, reason=text, source_kind='chat', status='待确认'))
        db.session.flush()
        msg = _reply(conv, project,
                     '准备为《%s》生成整本报告，共 %d 个叶子章节。304 大纲结构校验：%d/%d 项齐备%s。\n确认后将为每个章节创建 AI 起草任务（新草稿版本，不自动审核 / 不自动生成正式成果）。请点「确认生成」或回复“确认”。' % (
                         report.report_name, len(targets), structure['present_count'], structure['required_count'],
                         ('，另有增补章节 %d 个' % len(structure['extra_titles'])) if structure['extra_titles'] else ''),
                     kind='plan', meta={'change_set_id': cs.id})
        return {'message': msg, 'change_set': cs}
    # 单章 / 少量章节：直接创建起草任务（用户显式发起）
    tasks = []
    errors = []
    for sec in targets:
        try:
            task = _create_task_for_section(project, user.id, report, sec,
                                             idempotency_key='assistant-draft-%d-%d-%s' % (project.id, sec.id, uuid.uuid4().hex[:12]))
            tasks.append({'id': task.id, 'section_id': sec.id, 'section_code': sec.section_code,
                          'section_title': sec.section_title, 'task_name': task.task_name,
                          'status': task.status})
        except Exception as exc:  # 任务创建失败不静默
            errors.append('%s：%s' % (sec.section_title or sec.id, exc))
    if not tasks:
        return {'content': '创建起草任务失败：' + '；'.join(errors[:5]), 'kind': 'error', 'meta': {}}
    lines = ['已为 %d 个章节创建 AI 起草任务（新草稿版本；不自动审核 / 不自动生成正式成果）：' % len(tasks)]
    for task in tasks:
        lines.append('- %s %s（任务 #%d）' % (task['section_code'] or '', task['section_title'] or '', task['id']))
    if errors:
        lines.append('未创建：' + '；'.join(errors[:5]))
    msg = _reply(conv, project, '\n'.join(lines), kind='task',
                 meta={'task_ids': [t['id'] for t in tasks], 'sources': [_src('version', '章节：%s' % (s.section_title or ''), s.id) for s in targets]})
    return {'message': msg, 'change_set': None, 'tasks': tasks}


def _rewrite_workflow_available():
    """自由改写工作流是否已显式配置：要求 DIFY_WORKFLOW_API_KEYS 映射中有该工作流专用 Key
    （避免误用通用 DIFY_API_KEY 调错工作流）。"""
    try:
        cfg = current_app.config
        code = (cfg.get('ASSISTANT_REWRITE_WORKFLOW_CODE') or 'wf-13-assistant-rewrite').strip()
        raw = cfg.get('DIFY_WORKFLOW_API_KEYS')
        mapping = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(mapping, dict) or not str(mapping.get(code) or '').strip():
            return False
        from web.services import llm_rewriter
        return llm_rewriter.is_configured(cfg)
    except Exception:
        return False


def _handle_modify(conv, project, user, text, report, section_id=None):
    if report is None:
        return {'content': '当前项目还没有报告。请先创建报告后再让我修改章节。', 'kind': 'text', 'meta': {}}
    # 去掉章节指代后再解析替换，避免把“第4章的X”当作旧内容
    stripped = re.sub(r'第\s*\d+(?:\.\d+)?\s*[章节]\s*(?:中的|里的|的)?\s*[，,、:：]?', '', text)
    stripped = re.sub(r'(把|将)\s*(?:全文|全部章节|所有章节|每一章|整篇|本章|当前章节|这一章)\s*(?:中的|里的|的)?', r'\1', stripped)
    stripped = stripped.replace('修改', '', 1) if '把' not in stripped and '将' not in stripped else stripped
    pair = _parse_replacement(stripped)
    codes = _mentioned_codes(text)
    full = any(k in text for k in ('全文', '全部', '所有章节', '每一章', '整篇'))
    targets = []
    if full:
        targets = version_service.leaf_sections(report.id)
    elif codes:
        targets = _sections_for_codes(report, codes)
    elif section_id:
        sec = ReportSection.query.get(section_id)
        targets = _sections_for_codes(report, [sec.section_code]) if sec and sec.report_id == report.id else []

    # 自由改写：没有明确“把 X 改成 Y”时，若配置了 AI 改写工作流（wf-13）则调用 LLM 生成待确认方案。
    if pair is None:
        from web.services import llm_rewriter
        if _rewrite_workflow_available():
            if not targets:
                return {'content': '请指明要改写的章节（例如“把第 4 章压缩到 800 字以内”），或在左侧选中章节后再说。', 'kind': 'text', 'meta': {}}
            rows = []
            rewrite_errors = []
            no_content = []
            for sec in targets:
                cur = ReportSectionVersion.query.get(sec.current_version_id) if sec.current_version_id else None
                if cur is None or not (cur.content or ''):
                    no_content.append(sec.section_title or sec.section_code)
                    continue
                try:
                    new_content = llm_rewriter.rewrite_section(
                        text, sec.section_code or '', sec.section_title or '', cur.content or '',
                        project_context={'project_name': project.name,
                                         'report_name': report.report_name if report else ''})
                except llm_rewriter.RewriteError as exc:
                    rewrite_errors.append('%s：%s' % (sec.section_title or sec.section_code or sec.id, exc))
                    continue
                if not new_content or new_content.strip() == (cur.content or '').strip():
                    continue
                added, removed, diff_text = version_service._diff_stats(cur.content or '', new_content)
                rows.append({'section': sec, 'cur': cur, 'new_content': new_content,
                             'added': added, 'removed': removed, 'diff_text': diff_text})
            if not rows:
                detail = '；'.join(rewrite_errors[:5]) or (('无正文版本：' + '、'.join(no_content[:5])) if no_content else '模型未产生有效改动')
                return {'content': 'AI 自由改写未生成可应用的修改方案：%s' % detail, 'kind': 'error', 'meta': {}}
            summary = 'AI 按指令改写：%s' % text[:80]
            cs = AssistantChangeSet(
                project_id=project.id, conversation_id=conv.id, report_id=report.id,
                kind='section_modify', status='待确认', reason=text, summary=summary[:300],
                created_by=user.id,
                payload_json=json.dumps({'mode': 'llm_rewrite', 'instruction': text}, ensure_ascii=False))
            db.session.add(cs)
            db.session.flush()
            for row in rows:
                sec, cur = row['section'], row['cur']
                db.session.add(AssistantChangeItem(
                    change_set_id=cs.id, project_id=project.id, report_id=report.id, section_id=sec.id,
                    section_code=sec.section_code or '', section_title=sec.section_title or '',
                    base_version_id=cur.id, base_version_number=cur.version_number,
                    new_content=row['new_content'], new_content_format=cur.content_format or 'markdown',
                    diff_text=row['diff_text'], added_lines=row['added'], removed_lines=row['removed'],
                    reason=text, source_kind='chat', status='待确认'))
            db.session.flush()
            lines = ['AI 已按你的指令改写以下章节（尚未写入），请确认后应用：']
            for row in rows:
                sec = row['section']
                lines.append('- %s %s：当前 V%d → 新版本；增 %d 行 / 删 %d 行' % (
                    sec.section_code or '', sec.section_title or '', row['cur'].version_number, row['added'], row['removed']))
            if rewrite_errors:
                lines.append('未能改写：' + '；'.join(rewrite_errors[:5]))
            lines.append('未涉及的章节不会变化；应用后每章生成新草稿版本并留下修改记录（何时 / 为什么 / 改了什么）。')
            msg = _reply(conv, project, '\n'.join(lines), kind='change_set',
                         meta={'change_set_id': cs.id,
                               'sources': [_src('version', '章节《%s》当前 V%d' % (r['section'].section_title or '', r['cur'].version_number), r['cur'].id) for r in rows]})
            return {'message': msg, 'change_set': cs}
        return {'content': '我目前能执行明确的替换式修改：例如“把第 4 章的‘旧表述’改成‘新表述’”，或“把（选中的章节/全文）的 X 改成 Y”。\n自由改写（压缩 / 扩写 / 润色等）需配置 AI 改写工作流（wf-13）后才能使用；当前尚未配置。', 'kind': 'text', 'meta': {}}
    old, new = pair
    if not targets:
        if not (full or codes or section_id):
            return {'content': '请指明要改哪一章（例如“把第 4 章的 X 改成 Y”），或选择章节后再说。', 'kind': 'text', 'meta': {}}
        return {'content': '没有找到你提到的章节，请确认章节编号（如 4 / 4.2）。', 'kind': 'text', 'meta': {}}
    rows = []
    no_content = []
    for sec in targets:
        cur = ReportSectionVersion.query.get(sec.current_version_id) if sec.current_version_id else None
        if cur is None or not (cur.content or ''):
            no_content.append(sec.section_title or sec.section_code)
            continue
        content = cur.content
        if old not in content:
            continue
        new_content = content.replace(old, new)
        added, removed, diff_text = version_service._diff_stats(content, new_content)
        rows.append({
            'section': sec, 'cur': cur, 'new_content': new_content,
            'added': added, 'removed': removed, 'diff_text': diff_text,
        })
    if not rows:
        extra = ('（无正文版本的章节：%s）' % '、'.join(no_content[:5])) if no_content else ''
        return {'content': '在目标章节的当前正文里没有找到“%s”，未生成修改方案。请核对原文措辞。%s' % (old[:60], extra), 'kind': 'text', 'meta': {}}
    summary = '替换“%s”为“%s”：%d 个章节' % (old[:40], new[:40], len(rows))
    cs = AssistantChangeSet(
        project_id=project.id, conversation_id=conv.id, report_id=report.id,
        kind='section_modify', status='待确认', reason=text, summary=summary[:300], created_by=user.id,
        payload_json=json.dumps({'old': old, 'new': new}, ensure_ascii=False))
    db.session.add(cs)
    db.session.flush()
    for row in rows:
        sec, cur = row['section'], row['cur']
        db.session.add(AssistantChangeItem(
            change_set_id=cs.id, project_id=project.id, report_id=report.id, section_id=sec.id,
            section_code=sec.section_code or '', section_title=sec.section_title or '',
            base_version_id=cur.id, base_version_number=cur.version_number,
            new_content=row['new_content'], new_content_format=cur.content_format or 'markdown',
            diff_text=row['diff_text'], added_lines=row['added'], removed_lines=row['removed'],
            reason=text, source_kind='chat', status='待确认'))
    db.session.flush()
    lines = ['我准备做以下增量修改（先不写入），请确认后应用：']
    for row in rows:
        sec = row['section']
        lines.append('- %s %s：当前 V%d → 新版本；增 %d 行 / 删 %d 行' % (
            sec.section_code or '', sec.section_title or '', row['cur'].version_number, row['added'], row['removed']))
    lines.append('未涉及的章节不会变化；应用后每章生成新草稿版本并留下修改记录（何时 / 为什么 / 改了什么）。')
    msg = _reply(conv, project, '\n'.join(lines), kind='change_set',
                 meta={'change_set_id': cs.id, 'sources': [_src('version', '章节《%s》当前 V%d' % (r['section'].section_title or '', r['cur'].version_number), r['cur'].id) for r in rows]})
    return {'message': msg, 'change_set': cs}


def _analyze(conv, project, user, text, report_id=None, section_id=None):
    report = _resolve_report(project, report_id)

    # 1) 对话里的确认 / 取消（等价于页面按钮）
    low = re.sub(r'[\s，。,.!！]', '', text)
    if low in ('确认', '确认应用', '确认生成', '应用', '同意', '好', '好的', '可以', '是的'):
        pending = AssistantChangeSet.query.filter_by(project_id=project.id, status='待确认').order_by(
            AssistantChangeSet.id.desc()).first()
        if pending is None:
            return {'content': '当前没有待确认的修改或生成计划。', 'kind': 'text', 'meta': {}}
        result = apply_change_set(pending.id, user.id)
        cs = result.get('change_set')
        summary = _format_apply_result(result)
        msg = _reply(conv, project, summary, kind='change_set_result', meta={'change_set_id': pending.id})
        return {'message': msg, 'change_set': cs}
    if low in ('取消', '放弃', '不用了', '算了'):
        pending = AssistantChangeSet.query.filter_by(project_id=project.id, status='待确认').order_by(
            AssistantChangeSet.id.desc()).first()
        if pending is None:
            return {'content': '当前没有待确认的修改或生成计划。', 'kind': 'text', 'meta': {}}
        discard_change_set(pending.id, user.id)
        msg = _reply(conv, project, '已放弃待确认的 %s（未写入任何章节版本）。' % (pending.summary or ('变更集 #%d' % pending.id)), kind='text', meta={'change_set_id': pending.id})
        return {'message': msg, 'change_set': None}

    # 1.4) 修改意见分析（规则拆解 + 定位建议，不改正文）
    if '修改意见' in text or ('意见' in text and any(k in text for k in ('分析', '拆解', '处理'))):
        if any(k in text for k in ('分析', '拆解', '处理', '建议', '意见清单', '有哪些', '列出', '看看')):
            content, sources, cs = _answer_opinions(project, text, user=user, report=report, conv=conv)
            if cs is not None:
                msg = _reply(conv, project, content, kind='change_set',
                             meta={'change_set_id': cs.id, 'sources': sources})
                return {'message': msg, 'change_set': cs}
            return {'content': content, 'kind': 'answer', 'meta': {'sources': sources}}

    # 1.45) 自由改写请求（压缩 / 扩写 / 润色等）：交给 _handle_modify（配置了 wf-13 则走 LLM，否则给明确提示）
    if any(k in text for k in ('改写', '润色', '压缩', '扩写', '精简', '改得', '改一下', '调整一下')) \
            and not any(k in text for k in ('为什么', '为何', '原因')):
        return _handle_modify(conv, project, user, text, report, section_id)

    # 1.5) 明确的“把 X 改成 Y”即使带问号也先按修改指令处理（“为什么改”类追问除外）
    if _explicit_replace_request(text) and not any(k in text for k in ('为什么', '为何', '原因')):
        return _handle_modify(conv, project, user, text, report, section_id)

    # 2) 问答（只读）
    if _is_question(text):
        if any(k in text for k in ('为什么', '为何', '原因')) and any(k in text for k in ('改', '修改', '变', '不同', '不一致', '方案')):
            content, sources = _answer_why(project, text)
        elif any(k in text for k in ('几次', '多少次', '修改次数', '改动次数', '多少版本')):
            content, sources = _answer_counts(project, text)
        elif any(k in text for k in ('时间线', '历史版本', '版本历史', '改动历史', '修改历史', '变更历史')):
            content, sources = _answer_timeline_summary(project, text)
        elif any(k in text for k in ('合同', '签回', '签回来', '签约')):
            content, sources = _answer_contract(project, text)
        elif any(k in text for k in ('结款', '回款', '收款', '付款', '到账', '结算', '开票', '发票')):
            content, sources = _answer_payment(project, text)
        elif any(k in text for k in ('项目单位', '建设单位', '业主', '总投资', '投资额', '建设内容', '建筑面积', '项目概况')):
            content, sources = _answer_facts(project, text)
        else:
            content, sources = _answer_overview(project, text)
        return {'content': content, 'kind': 'answer', 'meta': {'sources': sources}}

    # 3) 整本 / 单章生成
    is_generate = any(k in text for k in ('生成', '起草')) and not any(k in text for k in ('修改', '改成', '改为', '替换'))
    if is_generate:
        return _handle_generate(conv, project, user, text, report, section_id)

    # 4) 修改（明确替换）
    is_modify = any(k in text for k in ('修改', '改成', '改为', '替换', '换成', '变更为'))
    if is_modify:
        return _handle_modify(conv, project, user, text, report, section_id)

    # 5) 兜底
    content, sources = _answer_overview(project, text)
    return {'content': content, 'kind': 'answer', 'meta': {'sources': sources}}


def send_message(project_id, user, content, report_id=None, section_id=None):
    content = (content or '').strip() if isinstance(content, str) else ''
    if not content:
        raise AssistantError('请输入要发送的内容')
    if len(content) > 4000:
        raise AssistantError('单条消息不超过 4000 字')
    project = Project.query.get(project_id)
    if project is None:
        raise AssistantError('项目不存在', 404)
    conv = get_or_create_conversation(project.id, user.id)
    _create_message(conv, project, 'user', content, kind='text', user_id=user.id)
    db.session.flush()
    report_id_int = None
    try:
        report_id_int = int(report_id) if report_id else None
    except (TypeError, ValueError):
        report_id_int = None
    section_id_int = None
    try:
        section_id_int = int(section_id) if section_id else None
    except (TypeError, ValueError):
        section_id_int = None
    result = _analyze(conv, project, user, content, report_id_int, section_id_int)
    final_msg = result.get('message')
    if final_msg is None:
        final_msg = _reply(conv, project, result.get('content', ''), kind=result.get('kind', 'text'), meta=result.get('meta') or {})
    conv.updated_at = _now()
    db.session.commit()
    cs = result.get('change_set')
    if isinstance(cs, dict):
        cs_data = cs
    elif cs is not None:
        cs_data = change_set_to_dict(cs)
    else:
        cs_data = None
    data = {'message': message_to_dict(final_msg), 'change_set': cs_data}
    if result.get('tasks'):
        data['tasks'] = result['tasks']
    return data


# ---------------------------------------------------------------------------
# 变更集应用 / 放弃
# ---------------------------------------------------------------------------

def _format_apply_result(result):
    cs = result.get('change_set') or {}
    parts = []
    if cs.get('kind') == 'report_generation':
        tasks = result.get('tasks') or []
        parts.append('已确认整本生成计划：为 %d 个章节创建了 AI 起草任务（任务队列异步执行，新草稿版本）。' % len(tasks))
        if tasks:
            parts.append('任务：' + '、'.join('#%d' % t.get('id') for t in tasks[:20]))
        if result.get('errors'):
            parts.append('未创建：' + '；'.join(result['errors'][:5]))
        return '\n'.join(parts)
    applied = result.get('applied') or []
    stale = result.get('stale') or []
    if applied:
        parts.append('已应用修改：%d 个章节生成新版本。' % len(applied))
        for row in applied:
            parts.append('- %s %s → V%s' % (row.get('section_code') or '', row.get('section_title') or '', row.get('version_number')))
    if stale:
        parts.append('未应用（方案已过期，请重新生成方案）：')
        for row in stale:
            parts.append('- %s：%s' % (row.get('section_title') or row.get('section_id'), row.get('reason')))
    snap = result.get('snapshot')
    if snap:
        parts.append('已生成报告版本 %s（历史版本仍保留）。' % snap.get('snapshot_code'))
    if not parts:
        parts.append('没有可应用的修改。')
    return '\n'.join(parts)


def apply_change_set(change_set_id, user_id):
    cs = AssistantChangeSet.query.get(change_set_id)
    if cs is None:
        raise AssistantError('变更集不存在', 404)
    if cs.status != '待确认':
        raise AssistantError('该变更集状态为“%s”，不可再次应用' % cs.status, 409)
    project = Project.query.get(cs.project_id)
    report = Report.query.get(cs.report_id) if cs.report_id else None
    if project is None or report is None:
        raise AssistantError('变更集关联的项目或报告不存在', 404)
    conv = AssistantConversation.query.filter_by(project_id=cs.project_id).first()
    now = _now()

    if cs.kind == 'report_generation':
        _active_deliverable_guard(report.id)
        structure = version_service.validate_report_structure(report)
        if not structure['ok']:
            names = '、'.join(row['title'] for row in structure['missing'][:12])
            raise AssistantError('304 大纲必备章节不全，暂不能生成整本（缺少 %d 项：%s）。请先补齐章节结构。' % (
                len(structure['missing']), names), 409)
        claimed = db.session.query(AssistantChangeSet).filter_by(id=cs.id, status='待确认').update({'status': '处理中'})
        if claimed != 1:
            db.session.rollback()
            raise AssistantError('该变更集已被处理或状态已变化，请刷新后重试', 409)
        db.session.flush()
        items = AssistantChangeItem.query.filter_by(change_set_id=cs.id).order_by(AssistantChangeItem.id.asc()).all()
        tasks = []
        errors = []
        payload = _json_loads(cs.payload_json, {})
        for item in items:
            sec = ReportSection.query.get(item.section_id)
            if sec is None or sec.report_id != report.id:
                errors.append('%s：章节不存在' % (item.section_title or item.section_id))
                continue
            try:
                task = _create_task_for_section(project, user_id, report, sec,
                                                 idempotency_key='assistant-plan-%d-section-%d' % (cs.id, sec.id))
                tasks.append({'id': task.id, 'section_id': sec.id, 'section_code': sec.section_code,
                              'section_title': sec.section_title, 'status': task.status})
            except Exception as exc:
                errors.append('%s：%s' % (sec.section_title or sec.id, exc))
        if not tasks:
            raise AssistantError('未能创建任何起草任务：' + '；'.join(errors[:5]), 400)
        payload['tasks'] = tasks
        payload['task_errors'] = errors
        cs.payload_json = json.dumps(payload, ensure_ascii=False)
        cs.status = '已应用' if not errors else '部分应用'
        cs.applied_at = now
        cs.applied_by = user_id
        db.session.commit()
        return {'change_set': change_set_to_dict(cs), 'tasks': tasks, 'errors': errors, 'snapshot': None, 'applied': [], 'stale': []}

    if cs.kind == 'section_modify':
        _active_deliverable_guard(report.id)
        claimed = db.session.query(AssistantChangeSet).filter_by(id=cs.id, status='待确认').update({'status': '处理中'})
        if claimed != 1:
            db.session.rollback()
            raise AssistantError('该变更集已被处理或状态已变化，请刷新后重试', 409)
        db.session.flush()
        items = AssistantChangeItem.query.filter_by(change_set_id=cs.id, status='待确认').order_by(
            AssistantChangeItem.id.asc()).all()
        applied = []
        stale = []
        changed = []
        for item in items:
            section = ReportSection.query.get(item.section_id)
            if section is None or section.report_id != report.id:
                item.status = '已过期'
                item.error_message = '章节不存在'
                stale.append({'item_id': item.id, 'section_id': item.section_id, 'section_title': item.section_title, 'reason': '章节不存在'})
                continue
            if item.base_version_id != section.current_version_id:
                item.status = '已过期'
                item.error_message = '章节在方案生成后已被修改，请重新生成方案'
                stale.append({'item_id': item.id, 'section_id': section.id, 'section_title': section.section_title, 'reason': '章节已发生变化（当前版本与方案基准不一致）'})
                continue
            if section.section_status == '已锁定':
                item.status = '已过期'
                item.error_message = '章节已锁定'
                stale.append({'item_id': item.id, 'section_id': section.id, 'section_title': section.section_title, 'reason': '章节已锁定，不可修改'})
                continue
            try:
                version = report_service.save_section_version(
                    section.id,
                    {
                        'content': item.new_content,
                        'content_format': item.new_content_format or 'markdown',
                        'change_summary': ('编制助手：' + (cs.summary or cs.reason or '') )[:300],
                        'source_change_item_id': item.id,
                    },
                    created_by=user_id,
                    commit=False,
                )
                # 新正文是未审核草稿：原为已审核 / 待人工审核等的章节必须回到 AI 初稿态，
                # 不能保留“已审核”语义让未审核内容通过成果前置检查。
                section.section_status = 'AI初稿完成'
            except Exception as exc:
                db.session.rollback()
                raise AssistantError('应用章节修改失败，已回滚：%s' % exc, 400)
            item.applied_version_id = version.id
            item.applied_at = now
            item.status = '已应用'
            applied.append({'item_id': item.id, 'section_id': section.id, 'section_code': section.section_code,
                            'section_title': section.section_title, 'version_id': version.id,
                            'version_number': version.version_number})
            changed.append({
                'section_id': section.id, 'section_code': section.section_code or '',
                'section_title': section.section_title or '',
                'from_version_id': item.base_version_id, 'from_version_number': item.base_version_number,
                'to_version_id': version.id, 'to_version_number': version.version_number,
                'added': item.added_lines or 0, 'removed': item.removed_lines or 0,
            })
        snapshot = None
        if applied:
            latest = ReportSnapshot.query.filter_by(report_id=report.id).order_by(ReportSnapshot.id.desc()).first()
            snapshot = report_service.create_snapshot(
                report.id, created_by=user_id,
                note=(cs.reason or cs.summary or '编制助手修改')[:300],
                parent_snapshot_id=latest.id if latest else None,
                source_type='assistant_change', source_ref_id=cs.id, changed_sections=changed,
                commit=False)
            cs.snapshot_id = snapshot.id
            cs.status = '已应用' if not stale else '部分应用'
            cs.applied_at = now
            cs.applied_by = user_id
        else:
            cs.status = '已过期'
            cs.applied_at = now
            cs.applied_by = user_id
        db.session.commit()
        if conv is not None:
            result_for_msg = {'change_set': change_set_to_dict(cs), 'applied': applied, 'stale': stale,
                              'snapshot': version_service.enrich_snapshot(snapshot) if snapshot else None}
            _create_message(conv, project, 'assistant', _format_apply_result(result_for_msg), kind='change_set_result',
                            meta={'change_set_id': cs.id})
            conv.updated_at = now
            db.session.commit()
        return {
            'change_set': change_set_to_dict(cs),
            'applied': applied,
            'stale': stale,
            'snapshot': version_service.enrich_snapshot(snapshot) if snapshot else None,
        }

    raise AssistantError('未知的变更集类型：%s' % cs.kind, 400)


def maybe_create_generation_snapshot(task_id):
    """整本生成计划：当计划内全部叶子章节都已由计划任务回写为当前版本时，自动形成一个报告版本快照。

    由 AI 章节回写回调（ai_service_api）在每个章节写回后调用；幂等：已建快照后不再重复。
    非整本计划任务 / 尚有章节未完成时返回 None。
    """
    from web.ai_models import AiTask
    task = AiTask.query.get(task_id)
    if task is None:
        return None
    key = task.idempotency_key or ''
    m = re.match(r'^assistant-plan-(\d+)-section-(\d+)$', key)
    if not m:
        return None
    cs = AssistantChangeSet.query.get(int(m.group(1)))
    if cs is None or cs.kind != 'report_generation' or cs.status not in ('已应用', '部分应用') or cs.snapshot_id:
        return None
    report = Report.query.get(cs.report_id) if cs.report_id else None
    if report is None:
        return None
    payload = _json_loads(cs.payload_json, {})
    plan_tasks = payload.get('tasks') or []
    task_ids = set()
    for row in plan_tasks:
        try:
            task_ids.add(int(row.get('id')))
        except (TypeError, ValueError, AttributeError):
            continue
    if task.id not in task_ids:
        return None
    items = AssistantChangeItem.query.filter_by(change_set_id=cs.id).all()
    if not items:
        return None
    for item in items:
        section = ReportSection.query.get(item.section_id)
        if section is None or not section.current_version_id:
            return None
        version = ReportSectionVersion.query.get(section.current_version_id)
        if version is None or version.generated_by_task_id not in task_ids:
            return None  # 还有章节未由本计划任务回写完成
    latest = ReportSnapshot.query.filter_by(report_id=report.id).order_by(ReportSnapshot.id.desc()).first()
    snapshot = report_service.create_snapshot(
        report.id,
        created_by=cs.applied_by or cs.created_by,
        note=('整本生成完成：%s' % (cs.summary or ''))[:300],
        parent_snapshot_id=latest.id if latest else None,
        source_type='assistant_generation',
        source_ref_id=cs.id,
    )
    cs.snapshot_id = snapshot.id
    db.session.commit()
    conv = AssistantConversation.query.filter_by(project_id=cs.project_id).first()
    if conv is not None:
        project = Project.query.get(cs.project_id)
        if project is not None:
            _create_message(conv, project, 'assistant',
                            '整本生成计划已完成全部 %d 个章节回写，系统自动形成报告版本 %s（历史版本保留）。' % (len(items), snapshot.snapshot_code),
                            kind='text', meta={'change_set_id': cs.id, 'generation_snapshot_id': snapshot.id})
            conv.updated_at = _now()
            db.session.commit()
    return snapshot


def discard_change_set(change_set_id, user_id):
    cs = AssistantChangeSet.query.get(change_set_id)
    if cs is None:
        raise AssistantError('变更集不存在', 404)
    if cs.status != '待确认':
        raise AssistantError('该变更集状态为“%s”，不可放弃' % cs.status, 409)
    cs.status = '已放弃'
    cs.applied_at = _now()
    cs.applied_by = user_id
    for item in AssistantChangeItem.query.filter_by(change_set_id=cs.id, status='待确认').all():
        item.status = '已放弃'
    db.session.commit()
    return change_set_to_dict(cs)

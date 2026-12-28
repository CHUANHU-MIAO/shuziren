"""编制助手 N1：项目改动时间线（读时聚合，只读）。

聚合来源：资料上传、项目事实、计算记录、章节版本、报告版本（快照）、AI 变更集、
章节审核、正式成果。时间线不新建重复的业务事实表，避免双写不一致。
"""

import json

from web.extensions import db
from web.models import Attachment, User
from web.document_models import ProjectFact
from web.report_models import (
    AiReviewRecord,
    Report,
    ReportDeliverable,
    ReportSection,
    ReportSectionVersion,
    ReportSnapshot,
)
from web.assistant_models import AssistantChangeSet

try:
    from web.calc_models import CalculationRecord
except Exception:  # pragma: no cover
    CalculationRecord = None


def _time(dt):
    if dt is None:
        return None
    return dt.strftime('%Y-%m-%dT%H:%M:%S')


def _user_name(uid):
    if not uid:
        return None
    user = User.query.get(uid)
    return user.username if user else None


def _json_list(raw):
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _short(text, limit=240):
    value = str(text or '').replace('\r', ' ').replace('\n', ' ').strip()
    return value if len(value) <= limit else value[:limit - 1] + '…'


def build_project_timeline(project_id, limit=200):
    """返回 {counts, events}；events 按时间倒序（time 为 YYYY-MM-DDTHH:MM:SS）。"""
    try:
        limit = max(1, min(int(limit or 200), 500))
    except (TypeError, ValueError):
        limit = 200
    events = []

    def add(eid, etype, time, title, detail='', actor='', reason='', **extra):
        if time is None:
            return
        row = {'id': eid, 'type': etype, 'time': _time(time), 'title': title,
               'detail': detail or '', 'actor': actor or '', 'reason': reason or ''}
        row.update(extra)
        events.append(row)

    # 1) 资料上传
    attachments = Attachment.query.filter_by(project_id=project_id).order_by(Attachment.id.asc()).all()
    for a in attachments:
        add('att-%d' % a.id, 'attachment', a.upload_time,
            '资料上传：%s' % (a.filename or ''), '资料类型：%s' % (a.file_type or '资料'),
            a.upload_user or '', '负责人上传资料', attachment_id=a.id)

    # 2) 项目事实
    facts = ProjectFact.query.filter_by(project_id=project_id).order_by(ProjectFact.id.asc()).all()
    for f in facts:
        if f.verified_at:
            add('fact-v-%d' % f.id, 'fact', f.verified_at,
                '事实确认：%s' % (f.fact_name or ''), _short('%s %s' % (f.fact_value or '', f.unit or '')),
                _user_name(f.verified_by) or '', '负责人确认事实', fact_id=f.id)
        add('fact-c-%d' % f.id, 'fact', f.created_at,
            '候选事实：%s' % (f.fact_name or ''), '%s %s（状态：%s）' % (
                f.fact_value or '', f.unit or '', f.verification_status or '待确认'),
            '系统', '解析资料生成候选事实', fact_id=f.id)

    # 3) 计算记录
    if CalculationRecord is not None:
        for rec in CalculationRecord.query.filter_by(project_id=project_id).order_by(CalculationRecord.id.asc()).all():
            when = rec.confirmed_at or rec.created_at
            add('calc-%d' % rec.id, 'calculation', when,
                '计算记录：%s / %s' % (rec.engine or '', rec.formula_code or ''),
                '状态：%s；调用方：%s' % (rec.status or '', rec.called_by or ''),
                _user_name(rec.confirmed_by) or '系统', '受控计算记录（只读引用）', calculation_id=rec.id)

    # 4) 报告 / 章节版本
    reports = Report.query.filter_by(project_id=project_id).all()
    report_ids = [r.id for r in reports]
    report_names = {r.id: r.report_name for r in reports}
    section_version_count = 0
    snapshot_count = 0
    if report_ids:
        rows = (db.session.query(ReportSectionVersion, ReportSection)
                .join(ReportSection, ReportSectionVersion.section_id == ReportSection.id)
                .filter(ReportSection.report_id.in_(report_ids))
                .order_by(ReportSectionVersion.id.asc()).all())
        section_version_count = len(rows)
        for ver, sec in rows:
            actor = _user_name(ver.created_by) or ('编制助手' if ver.generated_by_task_id else '系统')
            reason = ver.change_summary or '未记录原因'
            add('sv-%d' % ver.id, 'section_version', ver.created_at,
                '章节版本 V%d · %s %s' % (ver.version_number, sec.section_code or '', sec.section_title or ''),
                '状态：%s；报告：%s' % (ver.review_status or '未审核', report_names.get(sec.report_id, '')),
                actor, reason, report_id=sec.report_id, section_id=sec.id, version_id=ver.id,
                section_code=sec.section_code or '')

        # 报告版本（快照）
        snaps = ReportSnapshot.query.filter(ReportSnapshot.report_id.in_(report_ids)).order_by(ReportSnapshot.id.asc()).all()
        snapshot_count = len(snaps)
        for snap in snaps:
            source_type = getattr(snap, 'source_type', None) or 'manual'
            label = {'assistant_change': '编制助手修改', 'rollback': '回滚', 'deliverable': '成果生成',
                     'manual': '手工保存 / 快照'}.get(source_type, source_type)
            actor = _user_name(snap.created_by) or ('编制助手' if source_type == 'assistant_change' else '系统')
            changed = _json_list(getattr(snap, 'changed_sections', None))
            detail = '来源：%s；变更章节：%d 个' % (label, len(changed))
            add('snap-%d' % snap.id, 'report_version', snap.created_at,
                '报告版本 %s · %s' % (snap.snapshot_code, report_names.get(snap.report_id, '')),
                detail, actor, snap.note or '未记录原因', report_id=snap.report_id, snapshot_id=snap.id)

        # 审核记录
        review_rows = (db.session.query(AiReviewRecord, ReportSectionVersion, ReportSection)
                       .join(ReportSectionVersion, AiReviewRecord.section_version_id == ReportSectionVersion.id)
                       .join(ReportSection, ReportSectionVersion.section_id == ReportSection.id)
                       .filter(ReportSection.report_id.in_(report_ids))
                       .order_by(AiReviewRecord.id.asc()).all())
        for rec, ver, sec in review_rows:
            add('review-%d' % rec.id, 'review', rec.reviewed_at,
                '章节审核：%s %s（V%d）' % (sec.section_code or '', sec.section_title or '', ver.version_number),
                '结果：%s；意见：%s' % (rec.review_result or '', _short(rec.review_comment or '')),
                _user_name(rec.reviewer_user_id) or '', rec.review_comment or '未填写审核意见',
                report_id=sec.report_id, section_id=sec.id, version_id=ver.id, review_id=rec.id)

    # 5) 正式成果
    for d in ReportDeliverable.query.filter_by(project_id=project_id).order_by(ReportDeliverable.id.asc()).all():
        add('deliv-%d' % d.id, 'deliverable', d.created_at,
            '正式成果：%s' % (d.deliverable_code or ''), '状态：%s' % (d.deliverable_status or ''),
            _user_name(d.generated_by) or '系统', '生成正式成果（非 AI 自动发布）',
            report_id=d.report_id, deliverable_id=d.id)

    # 6) AI 变更集（已应用 / 部分应用）
    sets = AssistantChangeSet.query.filter_by(project_id=project_id).order_by(AssistantChangeSet.id.asc()).all()
    for cs in sets:
        if cs.status not in ('已应用', '部分应用'):
            continue
        when = cs.applied_at or cs.created_at
        title = ('AI 生成计划' if cs.kind == 'report_generation' else 'AI 修改') + '：' + (cs.summary or ('变更集 #%d' % cs.id))
        add('cs-%d' % cs.id, 'change_set', when, title,
            '状态：%s；由 %s 确认' % (cs.status, _user_name(cs.applied_by) or '负责人'),
            _user_name(cs.created_by) or '负责人', cs.reason or '未记录原因',
            report_id=cs.report_id, change_set_id=cs.id)

    events.sort(key=lambda row: (row['time'] or '', row['id']), reverse=True)
    counts = {
        'section_versions': section_version_count,
        'report_versions': snapshot_count,
        'change_sets': len([c for c in sets if c.status in ('已应用', '部分应用')]),
        'deliverables': len([e for e in events if e['type'] == 'deliverable']),
    }
    return {'counts': counts, 'events': events[:limit], 'total_events': len(events)}

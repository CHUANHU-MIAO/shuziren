"""阶段 5：章节人工审核与数据依赖索引服务（DATA-001 §3.10、REPORT-001 §6、DEC-001 附录C）。

口径（DEC-001 附录C 定稿）：
- 依赖索引三类：fact（项目事实）/ calculation（计算记录）/ file（资料文件）→ 章节反向索引；
- 数据变更影响：标记"可能受影响"，不自动重新生成任何内容；由项目负责人确认后
  创建重新编制任务（符合 DEV-001 首期"不完全自主发布"边界）；
- 审核结果区分：通过 / 退回修改 / 需要补充资料；审核记录保留历史不覆盖。
"""

import datetime

from web.extensions import db
from web.report_models import (
    AiReviewRecord,
    DEPENDENCY_DATA_TYPES,
    DEPENDENCY_TYPES,
    IMPACT_STATUSES,
    Report,
    ReportSection,
    ReportSectionVersion,
    SectionDataDependency,
)
from web.services.report_service import ReportError, _section_or_error, section_to_dict

REVIEW_RESULTS = ('通过', '退回修改', '需要补充资料')


# ---- 人工审核（DATA-001 §3.10） ----

def review_section_version(section_id, version_id, reviewer_user_id, payload):
    """人工审核某章节版本。

    result:
      通过       → 章节 已审核、版本 review_status=已审核；
      退回修改   → 章节 退回修改、版本 review_status=退回修改；
      需要补充资料 → 章节 待资料、版本 review_status=需要补充资料。
    审核记录写入 ai_review_record，保留全部历史。
    """
    section = _section_or_error(section_id)
    version = ReportSectionVersion.query.get(version_id)
    if version is None or version.section_id != section.id:
        raise ReportError('版本不存在或不属于该章节', 404)
    # 仅允许审核章节当前版本：历史版本已被新版本取代，其审核结果不能再改写章节状态
    if section.current_version_id != version.id:
        raise ReportError('只能审核章节当前版本，该版本已不是当前版本', 409)
    result = payload.get('review_result')
    if result not in REVIEW_RESULTS:
        raise ReportError('审核结果必须是：' + '、'.join(REVIEW_RESULTS))
    if section.section_status not in ('待人工审核', 'AI审查中', '已审核'):
        raise ReportError('章节当前状态为 %s，不允许审核（须先进入待人工审核）'
                          % section.section_status)

    section.section_status = {'通过': '已审核',
                              '退回修改': '退回修改',
                              '需要补充资料': '待资料'}[result]
    version.review_status = result

    record = AiReviewRecord(
        task_id=version.generated_by_task_id,
        section_version_id=version.id,
        reviewer_user_id=reviewer_user_id,
        review_type=payload.get('review_type') or '人工审核',
        review_result=result,
        review_comment=payload.get('review_comment'),
    )
    db.session.add(record)
    db.session.commit()
    # 审核记录/章节状态已提交；通知失败只回滚通知自身，不影响审核主流程（C7）
    _notify_review_result(section, version, reviewer_user_id, result,
                          payload.get('review_comment'))
    return record, section


# ---- 审核结果站内通知（C7：退回修改 / 需要补充资料） ----

REVIEW_NOTIFY_RESULTS = ('退回修改', '需要补充资料')
REVIEW_NOTIFY_TITLES = {
    '退回修改': '章节审核退回',
    '需要补充资料': '章节需补充资料',
}
REVIEW_COMMENT_SUMMARY_LIMIT = 300


def _notify_review_result(section, version, reviewer_user_id, result, review_comment):
    """人工审核退回/需补充资料时通知报告负责人与版本创建者。

    - 仅在审核结果提交成功后调用；'通过' 不通知；
    - 收件人 = {报告负责人, 版本创建者} - {操作人本人}，去重并排除
      None/0/不存在的用户（先查 User，避免无效外键）；
    - 分类固定"审核退回"；link_ref 复用影响通知的章节深链（缺失报告 id 时回退）；
    - 防御性：任何异常仅回滚通知会话，不向审核主流程抛出。
    """
    try:
        if result not in REVIEW_NOTIFY_RESULTS:
            return None
        recipients = set()
        report = Report.query.get(section.report_id) if section.report_id else None
        if report is not None and report.responsible_user_id:
            recipients.add(int(report.responsible_user_id))
        if version.created_by:
            recipients.add(int(version.created_by))
        if reviewer_user_id is not None:
            recipients.discard(int(reviewer_user_id))
        if not recipients:
            return []
        from web.models import User
        from web.notification_models import create_notifications_bulk

        valid_ids = {row.id for row in User.query.filter(User.id.in_(recipients)).all()}
        recipients &= valid_ids
        if not recipients:
            return []
        report_name = (report.report_name if report is not None and report.report_name
                       else '未命名报告')
        comment = str(review_comment).strip() if review_comment else ''
        if len(comment) > REVIEW_COMMENT_SUMMARY_LIMIT:
            comment = comment[:REVIEW_COMMENT_SUMMARY_LIMIT] + '…'
        if not comment:
            comment = '无'
        link_ref = _impact_notification_link(section)
        content = '报告《%s》章节 %s %s（版本 V%s）审核结果：%s；审核意见：%s' % (
            report_name, section.section_code, section.section_title,
            version.version_number if version.version_number is not None else '?',
            result, comment)
        items = [{
            'user_id': uid,
            'project_id': section.project_id,
            'category': '审核退回',
            'title': '%s：%s %s' % (REVIEW_NOTIFY_TITLES[result],
                                    section.section_code, section.section_title),
            'content': content,
            'link_ref': link_ref,
        } for uid in sorted(recipients)]
        return create_notifications_bulk(items)
    except Exception:
        db.session.rollback()
        return None


# ---- 依赖索引（REPORT-001 §6、DEC-001 附录C 口径4） ----

def add_dependency(section_id, payload):
    """登记一条数据依赖：章节 ← 某事实/计算记录/资料文件。"""
    section = _section_or_error(section_id)
    data_type = payload.get('data_type')
    data_ref_id = payload.get('data_ref_id')
    if data_type not in DEPENDENCY_DATA_TYPES:
        raise ReportError('依赖类型必须是：' + '、'.join(DEPENDENCY_DATA_TYPES))
    if data_ref_id is None:
        raise ReportError('data_ref_id 不能为空')
    dependency_type = payload.get('dependency_type') or 'direct'
    if dependency_type not in DEPENDENCY_TYPES:
        raise ReportError('依赖关系类型必须是：' + '、'.join(DEPENDENCY_TYPES))
    exists = SectionDataDependency.query.filter_by(
        section_id=section.id, data_type=data_type, data_ref_id=int(data_ref_id)).first()
    if exists is not None:
        raise ReportError('该依赖已登记（同章节同数据对象）')
    dep = SectionDataDependency(
        section_id=section.id,
        data_type=data_type,
        data_ref_id=int(data_ref_id),
        dependency_type=dependency_type,
        impact_status='无影响',
    )
    db.session.add(dep)
    db.session.commit()
    return dep


def dependency_to_dict(dep):
    return {
        'id': dep.id,
        'section_id': dep.section_id,
        'data_type': dep.data_type,
        'data_ref_id': dep.data_ref_id,
        'dependency_type': dep.dependency_type,
        'impact_status': dep.impact_status,
        'impact_note': dep.impact_note,
        'marked_at': dep.marked_at.isoformat() + 'Z' if dep.marked_at else None,
        'resolved_at': dep.resolved_at.isoformat() + 'Z' if dep.resolved_at else None,
    }


def list_dependencies(section_id):
    rows = SectionDataDependency.query.filter_by(section_id=section_id).order_by(
        SectionDataDependency.id.asc()).all()
    return [dependency_to_dict(d) for d in rows]


def _impact_notification_link(section):
    """章节影响通知深链；历史数据缺少 report_id 时回退旧工作台摘要。"""
    report_id = getattr(section, 'report_id', None)
    if report_id is not None:
        return '/project/%d/report/%d#sec-%d' % (
            section.project_id, report_id, section.id)
    return '/project/detail/%d#reportCard' % section.project_id


def _notify_impact(impacted_sections, note):
    """影响标记站内通知（REPORT-001 §6.3 第6步"通知项目负责人"）。

    收件人 = 项目创建者 + 报告负责人（去重）；C8：先预构筑全部章节×收件人通知行，
    再经 create_notifications_bulk 单事务一次写入（原逐条 commit）。
    防御性——通知失败不影响已提交的依赖标记结果。
    """
    from web.models import Project
    from web.notification_models import create_notifications_bulk

    items = []
    for section_id in impacted_sections:
        try:
            section = ReportSection.query.get(section_id)
            if section is None:
                continue
            project = Project.query.get(section.project_id)
            if project is None:
                continue
            recipients = {project.user_id}
            reports = Report.query.filter_by(project_id=section.project_id).all()
            for report in reports:
                if report.responsible_user_id:
                    recipients.add(report.responsible_user_id)
            recipients.discard(None)
            for uid in recipients:
                items.append({
                    'user_id': uid,
                    'project_id': section.project_id,
                    'category': '依赖影响',
                    'title': '章节「%s %s」标记为可能受影响' % (section.section_code, section.section_title),
                    'content': note or '引用的数据对象发生变化，请核实章节内容是否需要更新',
                    'link_ref': _impact_notification_link(section),
                })
        except Exception:
            db.session.rollback()  # 单章节通知失败不影响其他章节
    if not items:
        return []
    try:
        return create_notifications_bulk(items)
    except Exception:
        db.session.rollback()  # 批量通知失败不影响已提交的依赖变更
        return None


def mark_impacted(data_type, data_ref_ids, note=None):
    """数据变更影响标记入口（供事实更新/计算新记录/文件变化处调用）。

    把引用了这些数据对象的依赖行标记为"可能受影响"，同时把对应章节
    的状态标记动作留给人工（不自动退回、不自动重新生成）。
    返回受影响的章节 id 列表（去重）。
    """
    if data_type not in DEPENDENCY_DATA_TYPES:
        raise ReportError('依赖类型必须是：' + '、'.join(DEPENDENCY_DATA_TYPES))
    if not data_ref_ids:
        return []
    rows = SectionDataDependency.query.filter(
        SectionDataDependency.data_type == data_type,
        SectionDataDependency.data_ref_id.in_([int(i) for i in data_ref_ids]),
        SectionDataDependency.impact_status.in_(('无影响', '已重新审核'))).all()
    impacted_sections = set()
    for dep in rows:
        dep.impact_status = '可能受影响'
        dep.impact_note = note or '数据对象发生变化，请核实本章节内容是否需要更新'
        dep.marked_at = datetime.datetime.utcnow()
        impacted_sections.add(dep.section_id)
    db.session.commit()
    _notify_impact(sorted(impacted_sections), note)
    return sorted(impacted_sections)


def resolve_dependency(dep_id, reviewer_user_id, payload):
    """人工确认影响：确认受影响 / 待重新计算 / 待重新编制 / 排除（无影响）。"""
    dep = SectionDataDependency.query.get(dep_id)
    if dep is None:
        raise ReportError('依赖记录不存在', 404)
    new_status = payload.get('impact_status')
    if new_status not in ('无影响', '确认受影响', '待重新计算', '待重新编制', '已重新审核'):
        raise ReportError('影响状态必须是：' + '、'.join(IMPACT_STATUSES))
    dep.impact_status = new_status
    dep.impact_note = payload.get('impact_note') or dep.impact_note
    dep.resolved_at = datetime.datetime.utcnow() if new_status != '无影响' else None
    db.session.commit()
    return dep

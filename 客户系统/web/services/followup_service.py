"""阶段 6 第二期：报告定时跟进服务（DEV-001 阶段6 第9~12条、REPORT-001 §10）。

职责：
- schedule_followup_for_report：报告状态变为"已完成"（终态）时调度跟进记录，
  scheduled_at = 报告完成时间 + FOLLOWUP_DELAY_DAYS 天（DEV-001"约4—5天"取下限），
  同时站内通知项目创建者"报告已完成，将于X月X日跟进"；
- execute_followup：执行跟进核实——
  (a) 项目目录变化检查（第10条）：列出 UPLOAD_FOLDER/<project_id> 文件清单
      （文件名 + mtime），有历史快照则对比新增/修改/删除，无快照则本次为基线；
  (b) 四类状态只读核实（第11条）：只 SELECT 业务系统正式记录（projects 表的
      合同/应收款/回款字段），绝不写任何业务表；
  (c) 状态流转为已跟进、executed_at 落库，形成可查询跟进记录（第12条）；
  (d) 站内通知项目创建者跟进完成要点摘要（防御性，不影响主流程）。

红线：
- 四类状态核实绝对只读：只 SELECT，不 UPDATE/INSERT 任何业务表
  （notification 与 report_followup 除外）；
- 跟进记录只增不改：已跟进/已取消均为终态。
"""

import datetime
import json
import os

from web.extensions import db
from web.followup_models import (
    FOLLOWUP_DELAY_DAYS,
    FOLLOWUP_STATUS_CANCELLED,
    FOLLOWUP_STATUS_DONE,
    FOLLOWUP_STATUS_PENDING,
    ReportFollowup,
    TRIGGER_SOURCE_SCHEDULED,
)
from web.report_models import Report
from web.services.report_service import ReportError, get_report_or_error


# ---- 调度（DEV-001 阶段6 第9条） ----

def _next_followup_code(project_id):
    """同项目内递增的跟进编号：F1、F2…（便于按项目查询跟进历史）。"""
    last = ReportFollowup.query.filter_by(project_id=project_id).order_by(
        ReportFollowup.id.desc()).first()
    seq = 1
    if last is not None and last.followup_code and last.followup_code[1:].isdigit():
        seq = int(last.followup_code[1:]) + 1
    return 'F%d' % seq


def _followup_notification_link(followup):
    """跟进通知深链；历史数据缺少 report_id 时回退旧工作台摘要。"""
    report_id = getattr(followup, 'report_id', None)
    if report_id is not None:
        return '/project/%d/report/%d#deliverables' % (
            followup.project_id, report_id)
    return '/project/detail/%d#reportCard' % followup.project_id


def _notify_followup_scheduled(followup, report):
    """调度成功后通知项目创建者（防御性：失败不影响状态流转主流程）。"""
    from web.models import Project
    from web.notification_models import create_notification
    try:
        project = Project.query.get(followup.project_id)
        if project is None or not project.user_id:
            return
        scheduled_date = followup.scheduled_at.strftime('%Y年%m月%d日') \
            if followup.scheduled_at else '待定'
        create_notification(
            user_id=project.user_id,
            project_id=followup.project_id,
            category='任务状态',
            title='报告「%s」已完成，将于%s跟进' % (report.report_name, scheduled_date),
            content='报告已完成（DEV-001 阶段6 定时跟进）。系统将于%s自动核实'
                    '项目资料目录变化及审批/合同/应收款/回款状态，结果可在报告跟进记录中查询。'
                    % scheduled_date,
            link_ref=_followup_notification_link(followup),
        )
    except Exception:
        db.session.rollback()  # 通知失败不影响跟进记录创建


def schedule_followup_for_report(report_id, deliverable_id=None,
                                 trigger_source=TRIGGER_SOURCE_SCHEDULED,
                                 created_by=None):
    """报告完成后调度定时跟进（DEV-001 阶段6 第9条）。

    - scheduled_at = 当前时间 + FOLLOWUP_DELAY_DAYS 天（约4—5天取下限）；
    - 同一报告已有待跟进记录时不重复创建（报告"已完成"是终态，正常只触发一次）；
    - 返回 (followup, created)；created=False 表示已有待跟进记录被复用。
    """
    report = get_report_or_error(report_id)
    pending = ReportFollowup.query.filter_by(
        report_id=report.id, status=FOLLOWUP_STATUS_PENDING).first()
    if pending is not None:
        return pending, False
    followup = ReportFollowup(
        report_id=report.id,
        project_id=report.project_id,
        deliverable_id=deliverable_id,
        followup_code=_next_followup_code(report.project_id),
        trigger_source=trigger_source,
        scheduled_at=datetime.datetime.utcnow() + datetime.timedelta(days=FOLLOWUP_DELAY_DAYS),
        status=FOLLOWUP_STATUS_PENDING,
        created_by=created_by,
    )
    db.session.add(followup)
    db.session.commit()
    _notify_followup_scheduled(followup, report)
    return followup, True


# ---- 目录变化检查（DEV-001 阶段6 第10条） ----

def _project_files_dir(project_id):
    """项目资料目录：web/blueprints/files.py 同款约定 UPLOAD_FOLDER/<project_id>。"""
    from web.config import Config
    return os.path.join(Config.UPLOAD_FOLDER, str(project_id))


def _snapshot_project_files(project_id):
    """列出项目目录文件清单：文件名 + mtime（ISO 字符串）+ 大小。目录不存在视为空。"""
    folder = _project_files_dir(project_id)
    files = []
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                try:
                    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path))
                    files.append({'name': name,
                                  'mtime': mtime.isoformat(timespec='seconds'),
                                  'size': os.path.getsize(path)})
                except OSError:
                    continue
    return files


def _check_directory_changes(project_id, checks):
    """目录变化检查：与最近一次已跟进记录的快照对比；无快照则本次为基线。

    结果写入 checks['directory']，本次快照一并落库供下次对比。
    """
    current_files = _snapshot_project_files(project_id)
    previous = ReportFollowup.query.filter_by(
        project_id=project_id, status=FOLLOWUP_STATUS_DONE).order_by(
        ReportFollowup.executed_at.desc()).first()
    previous_files = []
    if previous is not None and previous.checks:
        try:
            directory = json.loads(previous.checks).get('directory') or {}
            previous_files = directory.get('files') or []
        except (TypeError, ValueError):
            previous_files = []

    prev_map = {item.get('name'): item for item in previous_files if item.get('name')}
    curr_map = {item['name']: item for item in current_files}
    added = sorted(set(curr_map) - set(prev_map))
    removed = sorted(set(prev_map) - set(curr_map))
    modified = sorted(
        name for name in set(prev_map) & set(curr_map)
        if prev_map[name].get('mtime') != curr_map[name].get('mtime')
        or prev_map[name].get('size') != curr_map[name].get('size'))

    checks['directory'] = {
        'project_dir': _project_files_dir(project_id),
        'is_baseline': previous is None,
        'file_count': len(current_files),
        'files': current_files,
        'added': added,
        'modified': modified,
        'removed': removed,
        'summary': ('首次跟进，本次文件清单记录为基线（共 %d 个文件）' % len(current_files))
                   if previous is None else
                   ('对比上次跟进：新增 %d、修改 %d、删除 %d，现有 %d 个文件'
                    % (len(added), len(modified), len(removed), len(current_files))),
    }


# ---- 四类状态只读核实（DEV-001 阶段6 第11条） ----

def _check_business_status(project_id, checks):
    """核实审批/合同/应收款/回款当前状态（只 SELECT，绝不写业务表）。

    现有业务系统没有独立的审批/合同/应收款/回款表，正式记录登记在
    projects 表字段上（web/models.py）：
      - 合同：contract_status / contract_amount；
      - 应收款：invoice_status / invoiced_amount（开票口径）；
      - 回款：payment_status / payment_settlement_status / settled_amount；
      - 审批：未找到对应模块（如实登记，不编造）。
    """
    from web.models import Project
    project = Project.query.get(project_id)   # 只读查询
    if project is None:
        checks['business_status'] = {'error': '项目不存在，无法核实业务状态'}
        return

    checks['business_status'] = {
        'source': '业务系统正式记录（projects 表字段，只读取证）',
        'approval': {
            'module': '未找到对应模块',
            'note': '业务库中无独立审批表，无法核实审批状态；如实登记，不编造。',
        },
        'contract': {
            'module': 'projects.contract_status',
            'contract_status': project.contract_status,
            'contract_amount': project.contract_amount,
        },
        'receivable': {
            'module': 'projects.invoice_status（开票/应收口径）',
            'invoice_status': project.invoice_status,
            'invoiced_amount': project.invoiced_amount,
        },
        'payment': {
            'module': 'projects.payment_status / payment_settlement_status',
            'payment_status': project.payment_status,
            'payment_settlement_status': project.payment_settlement_status,
            'settled_amount': project.settled_amount,
        },
    }


# ---- 执行跟进（DEV-001 阶段6 第10~12条） ----

def execute_followup(followup_id):
    """执行一次跟进核实，形成可查询的跟进记录。

    目录变化 + 四类状态核实结果写入 checks JSON；状态流转为已跟进；
    完成后站内通知项目创建者要点摘要（防御性）。
    已取消/已跟进的记录不可再执行。
    """
    followup = ReportFollowup.query.get(followup_id)
    if followup is None:
        raise ReportError('跟进记录不存在', 404)
    if followup.status == FOLLOWUP_STATUS_CANCELLED:
        raise ReportError('该跟进已取消，不能执行')
    if followup.status == FOLLOWUP_STATUS_DONE:
        raise ReportError('该跟进已执行完成，不能重复执行')

    checks = {}
    _check_directory_changes(followup.project_id, checks)
    _check_business_status(followup.project_id, checks)
    checks['checked_at'] = datetime.datetime.utcnow().isoformat() + 'Z'
    checks['read_only_statement'] = '本次四类状态核实只 SELECT 业务系统正式记录，未修改任何业务表'

    followup.checks = json.dumps(checks, ensure_ascii=False)
    followup.status = FOLLOWUP_STATUS_DONE
    followup.executed_at = datetime.datetime.utcnow()
    db.session.commit()
    _notify_followup_done(followup)
    return followup


def _notify_followup_done(followup):
    """跟进完成通知项目创建者（附要点摘要；防御性：失败不影响执行结果）。"""
    from web.models import Project
    from web.notification_models import create_notification
    try:
        project = Project.query.get(followup.project_id)
        if project is None or not project.user_id:
            return
        directory = {}
        try:
            directory = (json.loads(followup.checks) or {}).get('directory') or {}
        except (TypeError, ValueError):
            directory = {}
        create_notification(
            user_id=project.user_id,
            project_id=followup.project_id,
            category='任务状态',
            title='报告「%s」跟进完成（%s）' % (
                Report.query.get(followup.report_id).report_name
                if Report.query.get(followup.report_id) else followup.followup_code,
                followup.followup_code),
            content='跟进核实要点：%s。审批/合同/应收款/回款状态已按业务系统正式记录核实'
                    '（只读取证），详见跟进记录。' % directory.get('summary', '目录已检查'),
            link_ref=_followup_notification_link(followup),
        )
    except Exception:
        db.session.rollback()


# ---- 取消 / 查询 ----

def cancel_followup(followup_id, note=None):
    """取消待跟进记录（已跟进/已取消不可取消）。"""
    followup = ReportFollowup.query.get(followup_id)
    if followup is None:
        raise ReportError('跟进记录不存在', 404)
    if followup.status != FOLLOWUP_STATUS_PENDING:
        raise ReportError('只有待跟进状态可以取消（当前：%s）' % followup.status)
    followup.status = FOLLOWUP_STATUS_CANCELLED
    if note:
        followup.followup_note = note[:300]
    db.session.commit()
    return followup


def followup_to_dict(followup):
    checks = {}
    if followup.checks:
        try:
            checks = json.loads(followup.checks)
        except (TypeError, ValueError):
            checks = {}
    return {
        'id': followup.id,
        'report_id': followup.report_id,
        'project_id': followup.project_id,
        'deliverable_id': followup.deliverable_id,
        'followup_code': followup.followup_code,
        'trigger_source': followup.trigger_source,
        'scheduled_at': followup.scheduled_at.isoformat() + 'Z'
            if followup.scheduled_at else None,
        'executed_at': followup.executed_at.isoformat() + 'Z'
            if followup.executed_at else None,
        'status': followup.status,
        'checks': checks,
        'followup_note': followup.followup_note,
        'created_by': followup.created_by,
        'created_at': followup.created_at.isoformat() + 'Z'
            if followup.created_at else None,
    }


def list_followups(report_id=None, project_id=None):
    """查询跟进记录（可按报告或项目过滤），按创建时间倒序。"""
    query = ReportFollowup.query
    if report_id is not None:
        query = query.filter_by(report_id=report_id)
    if project_id is not None:
        query = query.filter_by(project_id=project_id)
    rows = query.order_by(ReportFollowup.id.desc()).all()
    return [followup_to_dict(row) for row in rows]

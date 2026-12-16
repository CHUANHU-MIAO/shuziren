"""阶段 6 第二期：报告定时跟进 API（DEV-001 阶段6 第9~12条、REPORT-001 §10）。

会话鉴权侧（浏览器登录用户）：
- GET  /api/ai/reports/<id>/followups —— 报告跟进记录列表（可查看该项目报告的用户）；
- POST /api/ai/followups/<id>/execute —— 手动触发跟进核实（限管理员或该项目创建者）；
- POST /api/ai/followups/<id>/cancel —— 取消待跟进记录（限管理员或该项目创建者）。

红线：
- 跟进核实绝对只读业务表：只 SELECT 业务系统正式记录，绝不修改
  审批/合同/应收款/回款状态（DEV-001 附录"不擅自修改正式业务状态"）；
- 已取消/已跟进的记录不可再执行；本蓝图不提供 AI 服务身份端点。
"""

from flask import Blueprint, jsonify
from flask_login import current_user, login_required

from web.extensions import db
from web.followup_models import ReportFollowup
from web.models import Project
from web.security import can_view_project_files
from web.services import followup_service
from web.services.report_service import ReportError, get_report_or_error

ai_followup_bp = Blueprint('ai_followup', __name__, url_prefix='/api/ai')


def _error(message, status=400):
    return jsonify({'success': False, 'error': message}), status


def _guard_error(error):
    db.session.rollback()
    return _error(str(error), getattr(error, 'status', 400))


def _report_for_user(report_id):
    """权限判断：与 ai_reports.py 同款——能查看该项目文件的用户可看跟进记录。"""
    report = get_report_or_error(report_id)
    project = Project.query.get(report.project_id)
    if not can_view_project_files(current_user, project):
        raise ReportError('无权限访问该报告', 403)
    return report, project


def _followup_for_manage(followup_id):
    """取跟进记录并做管理权限判断：限管理员或该项目创建者（项目负责人）。"""
    followup = ReportFollowup.query.get(followup_id)
    if followup is None:
        raise ReportError('跟进记录不存在', 404)
    project = Project.query.get(followup.project_id)
    if not (current_user.role == 'admin' or
            (project is not None and project.user_id == current_user.id)):
        raise ReportError('只有管理员或该项目创建者可操作跟进记录', 403)
    return followup, project


@ai_followup_bp.route('/reports/<int:report_id>/followups', methods=['GET'])
@login_required
def list_followups_api(report_id):
    """报告的定时跟进记录列表（最新在前）。"""
    try:
        _report_for_user(report_id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': followup_service.list_followups(report_id=report_id)})


@ai_followup_bp.route('/followups/<int:followup_id>/execute', methods=['POST'])
@login_required
def execute_followup_api(followup_id):
    """手动触发跟进核实（限管理员或该项目创建者）。"""
    try:
        _followup_for_manage(followup_id)
        followup = followup_service.execute_followup(followup_id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': followup_service.followup_to_dict(followup)})


@ai_followup_bp.route('/followups/<int:followup_id>/cancel', methods=['POST'])
@login_required
def cancel_followup_api(followup_id):
    """取消待跟进记录（限管理员或该项目创建者）。"""
    try:
        _followup_for_manage(followup_id)
        followup = followup_service.cancel_followup(followup_id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': followup_service.followup_to_dict(followup)})

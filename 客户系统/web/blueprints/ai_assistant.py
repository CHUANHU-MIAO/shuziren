"""编制助手 N1 API：项目级对话 / 变更集 / 报告版本历史 / 时间线 / 历史下载。

权限：
- 读：已登录且可查看该项目文件（can_view_project_files）；
- 写：管理员或项目负责人，且具备项目上传权限（can_upload_project_files）。
"""

import json
from urllib.parse import quote

from flask import Blueprint, Response, jsonify, request
from flask_login import current_user, login_required

from web.extensions import db
from web.models import Project
from web.report_models import Report, ReportSection
from web.security import can_upload_project_files, can_view_project_files
from web.services import assistant_service, report_service, timeline_service, version_service
from web.services.assistant_service import AssistantError
from web.services.report_service import ReportError

ai_assistant_bp = Blueprint('ai_assistant', __name__, url_prefix='/api/ai')


def _error(message, status=400):
    return jsonify({'success': False, 'error': message}), status


def _guard(err):
    db.session.rollback()
    return _error(str(err), getattr(err, 'status', 400))


def _project_read_or_error(project_id):
    project = Project.query.get(project_id)
    if project is None:
        return None, _error('项目不存在', 404)
    if not can_view_project_files(current_user, project):
        return None, _error('无权限查看该项目', 403)
    return project, None


def _project_write_or_error(project_id):
    project = Project.query.get(project_id)
    if project is None:
        return None, _error('项目不存在', 404)
    if current_user.role not in ('admin', 'engineer') or not can_upload_project_files(current_user, project):
        return None, _error('仅管理员或项目负责人可操作编制助手', 403)
    return project, None


def _report_read_or_error(report_id):
    report = Report.query.get(report_id)
    if report is None:
        return None, _error('报告不存在', 404)
    project = Project.query.get(report.project_id)
    if project is None or not can_view_project_files(current_user, project):
        return None, _error('无权限查看该报告', 403)
    return report, None


def _section_read_or_error(section_id):
    section = ReportSection.query.get(section_id)
    if section is None:
        return None, _error('章节不存在', 404)
    project = Project.query.get(section.project_id)
    if project is None or not can_view_project_files(current_user, project):
        return None, _error('无权限查看该章节', 403)
    return section, None


def _download_response(filename, content):
    body = content.encode('utf-8') if isinstance(content, str) else content
    quoted = quote(filename)
    headers = {
        'Content-Disposition': "attachment; filename=\"history.md\"; filename*=UTF-8''%s" % quoted,
        'X-Content-Type-Options': 'nosniff',
    }
    return Response(body, mimetype='text/markdown; charset=utf-8', headers=headers)


# ---- 对话 ----

@ai_assistant_bp.route('/projects/<int:project_id>/assistant', methods=['GET'])
@login_required
def get_assistant(project_id):
    project, error = _project_read_or_error(project_id)
    if error:
        return error
    conv, msgs, pending = assistant_service.conversation_history(project_id)
    return jsonify({'success': True, 'data': {
        'conversation': assistant_service.conversation_to_dict(conv) if conv else None,
        'messages': [assistant_service.message_to_dict(m) for m in msgs],
        'pending_change_sets': [assistant_service.change_set_to_dict(cs) for cs in pending],
    }})


@ai_assistant_bp.route('/projects/<int:project_id>/assistant/messages', methods=['POST'])
@login_required
def post_assistant_message(project_id):
    project, error = _project_write_or_error(project_id)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    content = data.get('content')
    if not isinstance(content, str) or not content.strip():
        return _error('请输入要发送的内容')
    try:
        result = assistant_service.send_message(
            project_id, current_user, content,
            report_id=data.get('report_id'), section_id=data.get('section_id'))
    except AssistantError as err:
        return _guard(err)
    return jsonify({'success': True, 'data': result}), 200


@ai_assistant_bp.route('/assistant/change-sets/<int:change_set_id>', methods=['GET'])
@login_required
def get_change_set(change_set_id):
    cs = assistant_service.AssistantChangeSet.query.get(change_set_id)
    if cs is None:
        return _error('变更集不存在', 404)
    project, error = _project_read_or_error(cs.project_id)
    if error:
        return error
    return jsonify({'success': True, 'data': assistant_service.change_set_to_dict(cs)})


@ai_assistant_bp.route('/assistant/change-sets/<int:change_set_id>/apply', methods=['POST'])
@login_required
def apply_change_set(change_set_id):
    cs = assistant_service.AssistantChangeSet.query.get(change_set_id)
    if cs is None:
        return _error('变更集不存在', 404)
    project, error = _project_write_or_error(cs.project_id)
    if error:
        return error
    try:
        result = assistant_service.apply_change_set(change_set_id, current_user.id)
    except (AssistantError, ReportError) as err:
        return _guard(err)
    return jsonify({'success': True, 'data': result}), 200


@ai_assistant_bp.route('/assistant/change-sets/<int:change_set_id>/discard', methods=['POST'])
@login_required
def discard_change_set(change_set_id):
    cs = assistant_service.AssistantChangeSet.query.get(change_set_id)
    if cs is None:
        return _error('变更集不存在', 404)
    project, error = _project_write_or_error(cs.project_id)
    if error:
        return error
    try:
        data = assistant_service.discard_change_set(change_set_id, current_user.id)
    except (AssistantError, ReportError) as err:
        return _guard(err)
    return jsonify({'success': True, 'data': {'change_set': data}}), 200


# ---- 报告版本（类 Git） ----

@ai_assistant_bp.route('/reports/<int:report_id>/versions', methods=['GET'])
@login_required
def list_report_versions(report_id):
    report, error = _report_read_or_error(report_id)
    if error:
        return error
    try:
        versions = version_service.list_versions(report_id)
    except ReportError as err:
        return _guard(err)
    return jsonify({'success': True, 'data': {
        'current_version_code': report.current_version,
        'versions': versions,
    }})


@ai_assistant_bp.route('/reports/<int:report_id>/versions/<int:snapshot_id>', methods=['GET'])
@login_required
def get_report_version(report_id, snapshot_id):
    report, error = _report_read_or_error(report_id)
    if error:
        return error
    try:
        data = version_service.get_version(report_id, snapshot_id, with_contents=True)
    except ReportError as err:
        return _guard(err)
    return jsonify({'success': True, 'data': data})


@ai_assistant_bp.route('/reports/<int:report_id>/versions/<int:snapshot_id>/rollback', methods=['POST'])
@login_required
def rollback_report_version(report_id, snapshot_id):
    report, error = _report_read_or_error(report_id)
    if error:
        return error
    project, w_error = _project_write_or_error(report.project_id)
    if w_error:
        return w_error
    try:
        result = version_service.rollback_to_snapshot(report_id, snapshot_id, current_user.id)
    except ReportError as err:
        return _guard(err)
    return jsonify({'success': True, 'data': result}), 200


@ai_assistant_bp.route('/reports/<int:report_id>/versions/<int:snapshot_id>/download', methods=['GET'])
@login_required
def download_report_version(report_id, snapshot_id):
    report, error = _report_read_or_error(report_id)
    if error:
        return error
    try:
        filename, content = version_service.snapshot_download(report_id, snapshot_id)
    except ReportError as err:
        return _guard(err)
    return _download_response(filename, content)


@ai_assistant_bp.route('/sections/<int:section_id>/versions/<int:version_id>/download', methods=['GET'])
@login_required
def download_section_version(section_id, version_id):
    section, error = _section_read_or_error(section_id)
    if error:
        return error
    try:
        filename, content = version_service.section_version_download(section_id, version_id)
    except ReportError as err:
        return _guard(err)
    return _download_response(filename, content)


# ---- 项目时间线 ----

@ai_assistant_bp.route('/projects/<int:project_id>/timeline', methods=['GET'])
@login_required
def project_timeline(project_id):
    project, error = _project_read_or_error(project_id)
    if error:
        return error
    limit = request.args.get('limit', default=200, type=int)
    data = timeline_service.build_project_timeline(project_id, limit=limit)
    return jsonify({'success': True, 'data': data})

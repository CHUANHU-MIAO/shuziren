"""阶段 1：AI 任务 API（浏览器会话鉴权 + 项目权限校验）。"""

import json

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from web.ai_models import AiTask, AiTaskLog, AiTaskStep, WorkflowRun
from web.extensions import db
from web.models import Project
from web.security import can_upload_project_files, can_view_project_files
from web.services.ai_task_service import (
    TERMINAL_STATUSES,
    cancel_task,
    create_task,
    log_to_dict,
    resume_task,
    retry_task,
    run_to_dict,
    step_to_dict,
    task_to_dict,
)


ai_tasks_bp = Blueprint('ai_tasks', __name__, url_prefix='/api/ai')


def _error(message, status=400):
    return jsonify({'success': False, 'error': message}), status


def _project_or_error(project_id):
    project = Project.query.get(project_id)
    if project is None:
        return None, _error('项目不存在', 404)
    return project, None


def _task_for_user(task_id, manage=False):
    task = AiTask.query.get(task_id)
    if task is None:
        return None, _error('AI 任务不存在', 404)
    project = Project.query.get(task.project_id)
    if project is None:
        return None, _error('任务关联的项目不存在', 404)
    if manage:
        allowed = (
            current_user.role == 'admin'
            or (
                current_user.role == 'engineer'
                and (task.initiator_user_id == current_user.id or project.user_id == current_user.id)
            )
        )
    else:
        allowed = can_view_project_files(current_user, project)
    if not allowed:
        return None, _error('无权限访问该 AI 任务', 403)
    return task, None


def _json_or_none(value):
    if not value:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


@ai_tasks_bp.route('/tasks', methods=['POST'])
@login_required
def create_task_api():
    data = request.get_json(silent=True) or {}
    project_id = data.get('project_id')
    if not project_id:
        return _error('project_id 必填')
    try:
        project_id = int(project_id)
    except (TypeError, ValueError):
        return _error('project_id 格式错误')
    project, error = _project_or_error(project_id)
    if error:
        return error
    if not can_upload_project_files(current_user, project):
        return _error('无权限在该项目创建 AI 任务', 403)
    task_type = (data.get('task_type') or '').strip()
    task_name = (data.get('task_name') or '').strip()
    if not task_type or not task_name:
        return _error('task_type 与 task_name 必填')
    input_payload = data.get('input_payload') or {}
    if not isinstance(input_payload, dict):
        return _error('input_payload 必须是 JSON 对象')
    idempotency_key = data.get('idempotency_key')
    if idempotency_key:
        existing = AiTask.query.filter_by(
            project_id=project_id, idempotency_key=idempotency_key
        ).first()
        if existing is not None:
            return jsonify({'success': True, 'idempotent': True, 'data': task_to_dict(existing)}), 200
    try:
        task = create_task(
            project_id=project_id,
            initiator_user_id=current_user.id,
            task_type=task_type,
            task_name=task_name,
            task_description=data.get('task_description'),
            priority=data.get('priority', '普通'),
            assigned_agent=data.get('assigned_agent'),
            workflow_code=data.get('workflow_code'),
            workflow_version=data.get('workflow_version'),
            input_payload=input_payload,
            input_summary=data.get('input_summary'),
            max_retries=data.get('max_retries'),
            idempotency_key=idempotency_key,
            file_ids=data.get('file_ids'),
            steps=data.get('steps'),
        )
    except ValueError as error:
        db.session.rollback()
        return _error(str(error))
    return jsonify({'success': True, 'data': task_to_dict(task)}), 201


@ai_tasks_bp.route('/tasks', methods=['GET'])
@login_required
def list_tasks_api():
    project_id = request.args.get('project_id', type=int)
    if not project_id:
        return _error('project_id 必填')
    project, error = _project_or_error(project_id)
    if error:
        return error
    if not can_view_project_files(current_user, project):
        return _error('无权限查看该项目的 AI 任务', 403)
    query = AiTask.query.filter_by(project_id=project_id)
    status = request.args.get('status')
    if status:
        query = query.filter_by(status=status)
    limit = min(max(request.args.get('limit', 50, type=int), 1), 200)
    tasks = query.order_by(AiTask.created_at.desc()).limit(limit).all()
    # 列表摘要投影：仅显式传 0/false 时省略 input_summary/result_summary；
    # 缺省、1/true 及其它任意值都保持完整输出，详情端点不受影响。
    include_summary_arg = (request.args.get('include_summary') or '').strip().lower()
    include_summary = include_summary_arg not in ('0', 'false')
    return jsonify({
        'success': True,
        'data': [task_to_dict(task, include_summary=include_summary) for task in tasks],
    })


@ai_tasks_bp.route('/tasks/<int:task_id>', methods=['GET'])
@login_required
def task_detail_api(task_id):
    task, error = _task_for_user(task_id)
    if error:
        return error
    data = task_to_dict(task)
    data['input_payload'] = _json_or_none(task.input_payload)
    data['result_payload'] = _json_or_none(task.result_payload)
    data['steps'] = [
        step_to_dict(step)
        for step in AiTaskStep.query.filter_by(task_id=task.id).order_by(AiTaskStep.step_order.asc()).all()
    ]
    data['workflow_runs'] = [
        run_to_dict(run)
        for run in WorkflowRun.query.filter_by(task_id=task.id).order_by(WorkflowRun.created_at.asc()).all()
    ]
    data['logs'] = [
        log_to_dict(log)
        for log in AiTaskLog.query.filter_by(task_id=task.id).order_by(AiTaskLog.created_at.asc()).all()
    ]
    # 阶段3：引用归一化展示（只取自工作流真实输出，不造假引用）
    from web.services.citation_service import knowledge_base_status, normalize_citations

    outputs = _json_or_none(task.result_payload)
    data['citations'] = normalize_citations(outputs if isinstance(outputs, dict) else None)
    data['knowledge_base'] = knowledge_base_status()
    return jsonify({'success': True, 'data': data})


@ai_tasks_bp.route('/tasks/<int:task_id>/steps', methods=['GET'])
@login_required
def task_steps_api(task_id):
    task, error = _task_for_user(task_id)
    if error:
        return error
    steps = AiTaskStep.query.filter_by(task_id=task.id).order_by(AiTaskStep.step_order.asc()).all()
    return jsonify({'success': True, 'data': [step_to_dict(step) for step in steps]})


@ai_tasks_bp.route('/tasks/<int:task_id>/cancel', methods=['POST'])
@login_required
def task_cancel_api(task_id):
    task, error = _task_for_user(task_id, manage=True)
    if error:
        return error
    try:
        task = cancel_task(task.id, current_user.id)
    except ValueError as error:
        db.session.rollback()
        return _error(str(error))
    return jsonify({'success': True, 'data': task_to_dict(task)})


@ai_tasks_bp.route('/tasks/<int:task_id>/resume', methods=['POST'])
@login_required
def task_resume_api(task_id):
    task, error = _task_for_user(task_id, manage=True)
    if error:
        return error
    try:
        task = resume_task(task.id, current_user.id)
    except ValueError as error:
        db.session.rollback()
        return _error(str(error))
    return jsonify({'success': True, 'data': task_to_dict(task)})


@ai_tasks_bp.route('/tasks/<int:task_id>/retry', methods=['POST'])
@login_required
def task_retry_api(task_id):
    task, error = _task_for_user(task_id, manage=True)
    if error:
        return error
    try:
        new_task = retry_task(task.id, current_user.id)
    except ValueError as error:
        db.session.rollback()
        return _error(str(error))
    return jsonify({'success': True, 'data': task_to_dict(new_task)}), 201

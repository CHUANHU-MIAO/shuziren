"""阶段 2：项目事实 API（事实默认待确认，人工确认后才成为已确认事实）。"""

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from web.document_models import ProjectFact
from web.extensions import db
from web.models import Project
from web.security import can_upload_project_files, can_view_project_files
from web.services.project_fact_service import (
    create_fact,
    fact_to_dict,
    revert_fact,
    update_fact,
    verify_fact,
)


ai_facts_bp = Blueprint('ai_facts', __name__, url_prefix='/api/ai')


def _error(message, status=400):
    return jsonify({'success': False, 'error': message}), status


def _project_or_error(project_id):
    project = Project.query.get(project_id)
    if project is None:
        return None, _error('项目不存在', 404)
    return project, None


def _fact_for_user(fact_id):
    fact = ProjectFact.query.get(fact_id)
    if fact is None:
        return None, None, _error('项目事实不存在', 404)
    project = Project.query.get(fact.project_id)
    if project is None:
        return None, None, _error('事实所属项目不存在', 404)
    if current_user.role not in ('admin', 'engineer') and not can_view_project_files(current_user, project):
        return None, None, _error('无权限访问该事实', 403)
    return fact, project, None


@ai_facts_bp.route('/projects/<int:project_id>/facts', methods=['GET'])
@login_required
def list_facts_api(project_id):
    project, error = _project_or_error(project_id)
    if error:
        return error
    if not can_view_project_files(current_user, project):
        return _error('无权限查看该项目事实', 403)
    facts = ProjectFact.query.filter_by(project_id=project_id).order_by(ProjectFact.updated_at.desc(), ProjectFact.id.desc()).all()
    return jsonify({'success': True, 'data': [fact_to_dict(fact) for fact in facts]})


@ai_facts_bp.route('/projects/<int:project_id>/facts', methods=['POST'])
@login_required
def create_fact_api(project_id):
    project, error = _project_or_error(project_id)
    if error:
        return error
    if not can_upload_project_files(current_user, project):
        return _error('无权限在该项目创建项目事实', 403)
    try:
        fact = create_fact(project_id, request.get_json(silent=True) or {})
    except ValueError as error:
        db.session.rollback()
        return _error(str(error))
    return jsonify({'success': True, 'data': fact_to_dict(fact)}), 201


@ai_facts_bp.route('/facts/<int:fact_id>', methods=['PATCH'])
@login_required
def update_fact_api(fact_id):
    fact, project, error = _fact_for_user(fact_id)
    if error:
        return error
    if not can_upload_project_files(current_user, project):
        return _error('无权限修改项目事实', 403)
    try:
        fact = update_fact(fact, request.get_json(silent=True) or {})
    except ValueError as error:
        db.session.rollback()
        return _error(str(error))
    return jsonify({'success': True, 'data': fact_to_dict(fact)})


@ai_facts_bp.route('/facts/<int:fact_id>/verify', methods=['POST'])
@login_required
def verify_fact_api(fact_id):
    fact, project, error = _fact_for_user(fact_id)
    if error:
        return error
    if current_user.role not in ('admin', 'engineer') or not (
        current_user.role == 'admin' or project.user_id == current_user.id
    ):
        return _error('只有管理员或该项目创建者可以确认项目事实', 403)
    fact = verify_fact(fact, current_user.id)
    return jsonify({'success': True, 'data': fact_to_dict(fact)})


@ai_facts_bp.route('/projects/<int:project_id>/facts/verify-batch', methods=['POST'])
@login_required
def verify_facts_batch_api(project_id):
    """批量确认项目事实（仅"待确认"条目生效，已确认条目跳过）。

    权限口径与单条确认一致：仅管理员或该项目创建者。
    """
    project, error = _project_or_error(project_id)
    if error:
        return error
    if current_user.role not in ('admin', 'engineer') or not (
        current_user.role == 'admin' or project.user_id == current_user.id
    ):
        return _error('只有管理员或该项目创建者可以确认项目事实', 403)
    data = request.get_json(silent=True) or {}
    fact_ids = data.get('fact_ids')
    if not isinstance(fact_ids, list) or not fact_ids:
        return _error('fact_ids 必须是非空数组')
    try:
        fact_ids = [int(value) for value in fact_ids]
    except (TypeError, ValueError):
        return _error('fact_ids 必须是整数数组')
    verified, skipped = 0, 0
    try:
        facts = ProjectFact.query.filter(
            ProjectFact.id.in_(fact_ids),
            ProjectFact.project_id == project_id,
        ).all()
        for fact in facts:
            if fact.verification_status == '已确认':
                skipped += 1
                continue
            verify_fact(fact, current_user.id)
            verified += 1
        db.session.commit()
    except ValueError as err:
        db.session.rollback()
        return _error(str(err))
    return jsonify({'success': True, 'data': {'verified': verified, 'skipped': skipped}})


@ai_facts_bp.route('/facts/<int:fact_id>/revert', methods=['POST'])
@login_required
def revert_fact_api(fact_id):
    """已确认事实退回待确认；仅管理员或该项目创建者可执行。"""
    fact, project, error = _fact_for_user(fact_id)
    if error:
        return error
    if current_user.role not in ('admin', 'engineer') or not (
        current_user.role == 'admin' or project.user_id == current_user.id
    ):
        return _error('只有管理员或该项目创建者可以退回项目事实', 403)
    fact = revert_fact(fact)
    return jsonify({'success': True, 'data': fact_to_dict(fact)})

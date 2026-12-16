"""阶段 2：项目资料解析与索引 API（登录 + 项目权限）。"""

from flask import Blueprint, jsonify
from flask_login import current_user, login_required

from web.document_models import ProjectDocumentIndex
from web.extensions import db
from web.models import Attachment, Project
from web.security import can_upload_project_files, can_view_project_files
from web.services.document_service import (
    get_latest_document_index,
    get_latest_parse_task,
    load_parse_result,
    parse_attachment,
)


ai_documents_bp = Blueprint('ai_documents', __name__, url_prefix='/api/ai')


def _error(message, status=400):
    return jsonify({'success': False, 'error': message}), status


def task_to_dict(task):
    if task is None:
        return None
    return {
        'id': task.id,
        'project_id': task.project_id,
        'file_id': task.file_id,
        'file_version': task.file_version,
        'parser_type': task.parser_type,
        'parser_version': task.parser_version,
        'status': task.status,
        'extracted_content_reference': task.extracted_content_reference,
        'structured_result_reference': task.structured_result_reference,
        'page_count': task.page_count,
        'error_message': task.error_message,
        'created_at': task.created_at.isoformat() if task.created_at else None,
        'started_at': task.started_at.isoformat() if task.started_at else None,
        'completed_at': task.completed_at.isoformat() if task.completed_at else None,
    }


def index_to_dict(index):
    if index is None:
        return None
    ocr_confidence_avg = None
    ocr_confidence_min = None
    error_message = None
    if index.parse_task_id:
        from web.document_models import FileParseTask

        parse_task = FileParseTask.query.get(index.parse_task_id)
        if parse_task is not None:
            error_message = parse_task.error_message
            parsed = load_parse_result(parse_task)
            if parsed:
                ocr_confidence_avg = parsed.get('ocr_confidence_avg')
                ocr_confidence_min = parsed.get('ocr_confidence_min')
                error_message = error_message or parsed.get('error_message')
    return {
        'id': index.id,
        'project_id': index.project_id,
        'file_id': index.file_id,
        'file_version': index.file_version,
        'parse_task_id': index.parse_task_id,
        'file_category': index.file_category,
        'file_title': index.file_title,
        'summary': index.summary,
        'keywords': index.keywords,
        'parse_status': index.parse_status,
        'source_location': index.source_location,
        'index_version': index.index_version,
        'ocr_confidence_avg': ocr_confidence_avg,
        'ocr_confidence_min': ocr_confidence_min,
        'error_message': error_message,
        'updated_at': index.updated_at.isoformat() if index.updated_at else None,
    }


def _attachment_and_project(file_id):
    attachment = Attachment.query.get(file_id)
    if attachment is None:
        return None, None, _error('文件不存在', 404)
    project = Project.query.get(attachment.project_id)
    if project is None:
        return None, None, _error('文件所属项目不存在', 404)
    return attachment, project, None


@ai_documents_bp.route('/files/<int:file_id>/parse', methods=['POST'])
@login_required
def parse_file_api(file_id):
    attachment, project, error = _attachment_and_project(file_id)
    if error:
        return error
    if not can_upload_project_files(current_user, project):
        return _error('无权限解析该项目文件', 403)
    try:
        task = parse_attachment(file_id, current_user.username)
    except ValueError as error:
        db.session.rollback()
        return _error(str(error), 400)
    return jsonify({'success': True, 'data': task_to_dict(task)}), 201


@ai_documents_bp.route('/files/<int:file_id>/parse-status', methods=['GET'])
@login_required
def parse_status_api(file_id):
    attachment, project, error = _attachment_and_project(file_id)
    if error:
        return error
    if not can_view_project_files(current_user, project):
        return _error('无权限查看该文件解析状态', 403)
    return jsonify({
        'success': True,
        'data': {
            'task': task_to_dict(get_latest_parse_task(file_id)),
            'index': index_to_dict(get_latest_document_index(file_id)),
        },
    })


@ai_documents_bp.route('/files/<int:file_id>/index', methods=['GET'])
@login_required
def file_index_api(file_id):
    attachment, project, error = _attachment_and_project(file_id)
    if error:
        return error
    if not can_view_project_files(current_user, project):
        return _error('无权限查看该文件资料索引', 403)
    return jsonify({'success': True, 'data': index_to_dict(get_latest_document_index(file_id))})


@ai_documents_bp.route('/projects/<int:project_id>/documents', methods=['GET'])
@login_required
def project_documents_api(project_id):
    project = Project.query.get(project_id)
    if project is None:
        return _error('项目不存在', 404)
    if not can_view_project_files(current_user, project):
        return _error('无权限查看该项目资料索引', 403)
    rows = ProjectDocumentIndex.query.filter_by(project_id=project_id).order_by(
        ProjectDocumentIndex.updated_at.desc(), ProjectDocumentIndex.id.desc()
    ).limit(200).all()
    return jsonify({'success': True, 'data': [index_to_dict(row) for row in rows]})

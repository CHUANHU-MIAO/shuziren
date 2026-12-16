import os
import datetime
import re
from flask import Blueprint, render_template, request, redirect, url_for, flash, send_from_directory, current_app, abort
from flask_login import login_required, current_user
from web.models import Project, Attachment, Log
from web.extensions import db
from web.security import (
    can_delete_project_files,
    can_upload_project_files,
    can_view_project_files,
)


def safe_filename(filename):
    filename = filename.replace('\\', '/')
    filename = os.path.basename(filename)
    filename = filename.strip('. ')
    filename = re.sub(r'[<>:"|?*]', '_', filename)
    return filename


files_bp = Blueprint('files', __name__, url_prefix='/files')


def _project_or_403(project_id, permission_check):
    project = Project.query.get_or_404(project_id)
    if not permission_check(current_user, project):
        abort(403)
    return project


@files_bp.route('/<int:project_id>')
@login_required
def file_viewer(project_id):
    project = _project_or_403(project_id, can_view_project_files)
    upload_folder = current_app.config['UPLOAD_FOLDER']
    project_folder = os.path.join(upload_folder, str(project_id))
    files_list = []
    if os.path.exists(project_folder):
        for f in os.listdir(project_folder):
            filepath = os.path.join(project_folder, f)
            if os.path.isfile(filepath):
                files_list.append({
                    'name': f,
                    'size': os.path.getsize(filepath),
                    'mtime': os.path.getmtime(filepath)
                })
    return render_template('file_viewer.html', project=project, files=files_list, role=current_user.role)


@files_bp.route('/upload/<int:project_id>', methods=['POST'])
@login_required
def upload(project_id):
    project = _project_or_403(project_id, can_upload_project_files)
    if 'files' not in request.files and 'file' not in request.files:
        flash('没有选择文件')
        return redirect(url_for('files.file_viewer', project_id=project_id))

    upload_folder = current_app.config['UPLOAD_FOLDER']
    project_folder = os.path.join(upload_folder, str(project_id))
    os.makedirs(project_folder, exist_ok=True)

    file_list = request.files.getlist('files')
    if not file_list:
        file_list = request.files.getlist('file')

    uploaded_count = 0
    for file in file_list:
        if file.filename == '':
            continue
        filename = safe_filename(file.filename)
        save_path = os.path.join(project_folder, filename)
        file.save(save_path)

        _, ext = os.path.splitext(filename)
        # 使用用户选择的文件类型（合同文件/成果文件），未选择时回退到扩展名
        selected_file_type = request.form.get('file_type')
        attachment = Attachment(
            project_id=project_id,
            filename=filename,
            save_name=filename,
            file_type=selected_file_type if selected_file_type else (ext.lstrip('.') if ext else 'report'),
            upload_time=datetime.datetime.utcnow(),
            upload_user=current_user.username
        )
        db.session.add(attachment)

        log = Log(
            project_id=project_id,
            user=current_user.username,
            content=f'上传了文件: {filename}',
            time=datetime.datetime.utcnow()
        )
        db.session.add(log)
        uploaded_count += 1

    db.session.commit()
    if uploaded_count > 0:
        flash(f'成功上传 {uploaded_count} 个文件')
    else:
        flash('没有选择文件')
    return redirect(url_for('projects.project_detail', project_id=project_id))


@files_bp.route('/download/<int:project_id>/<filename>')
@login_required
def download(project_id, filename):
    _project_or_403(project_id, can_view_project_files)
    upload_folder = current_app.config['UPLOAD_FOLDER']
    project_folder = os.path.join(upload_folder, str(project_id))
    log = Log(
        project_id=project_id,
        user=current_user.username,
        content=f'下载了文件: {filename}',
        time=datetime.datetime.utcnow()
    )
    db.session.add(log)
    db.session.commit()
    return send_from_directory(project_folder, filename, as_attachment=True)


@files_bp.route('/delete/<int:project_id>/<filename>', methods=['POST'])
@login_required
def delete(project_id, filename):
    _project_or_403(project_id, can_delete_project_files)
    upload_folder = current_app.config['UPLOAD_FOLDER']
    project_folder = os.path.join(upload_folder, str(project_id))
    filepath = os.path.join(project_folder, filename)

    if os.path.exists(filepath):
        os.remove(filepath)

    # 阶段5挂钩：文件删除前收集依赖引用，删除后标记受影响章节（防御性，不影响删除流程）
    impacted_file_ids = [row.id for row in Attachment.query.filter_by(
        project_id=project_id, filename=filename).all()]
    Attachment.query.filter_by(project_id=project_id, filename=filename).delete()

    log = Log(
        project_id=project_id,
        user=current_user.username,
        content=f'删除了文件: {filename}',
        time=datetime.datetime.utcnow()
    )
    db.session.add(log)
    db.session.commit()

    if impacted_file_ids:
        try:
            from web.services.report_review_service import mark_impacted
            mark_impacted('file', impacted_file_ids, note='资料文件已删除：%s' % filename)
        except Exception:
            current_app.logger.exception('标记报告章节依赖受影响失败：file %s', filename)

    flash('文件已删除')
    return redirect(url_for('projects.project_detail', project_id=project_id))

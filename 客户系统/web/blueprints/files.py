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


# 文件查看页允许本地内联预览的扩展名（其余类型只提供下载，不内联返回）
_INLINE_PREVIEW_EXTENSIONS = {
    '.pdf', '.png', '.jpg', '.jpeg', '.gif', '.txt', '.html', '.htm',
}


def _format_file_size(size):
    if size < 1024:
        return '%d B' % size
    if size < 1024 * 1024:
        return '%.1f KB' % (size / 1024.0)
    return '%.1f MB' % (size / 1024.0 / 1024.0)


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
        for f in sorted(os.listdir(project_folder)):
            filepath = os.path.join(project_folder, f)
            if os.path.isfile(filepath):
                size = os.path.getsize(filepath)
                mtime = os.path.getmtime(filepath)
                files_list.append({
                    'name': f,
                    'size': size,
                    'size_text': _format_file_size(size),
                    'mtime': mtime,
                    'mtime_text': datetime.datetime.fromtimestamp(mtime).strftime('%Y-%m-%d %H:%M'),
                    'ext': os.path.splitext(f)[1].lower(),
                })
    selected_file = None
    selected_name = request.args.get('file')
    if selected_name:
        selected_file = next((item for item in files_list if item['name'] == selected_name), None)
        if selected_file is None:
            abort(404)
    return render_template('file_viewer.html', project=project, files=files_list,
                           role=current_user.role, selected_file=selected_file)


@files_bp.route('/raw/<int:project_id>/<filename>')
@login_required
def raw(project_id, filename):
    """项目文件本地内联预览（权限口径与下载一致：登录 + 项目文件查看权限）。"""
    _project_or_403(project_id, can_view_project_files)
    ext = os.path.splitext(filename)[1].lower()
    if ext not in _INLINE_PREVIEW_EXTENSIONS:
        abort(404)
    upload_folder = current_app.config['UPLOAD_FOLDER']
    project_folder = os.path.join(upload_folder, str(project_id))
    response = send_from_directory(project_folder, filename, as_attachment=False)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    if ext in ('.html', '.htm'):
        # 上传的 HTML 只做本地静态查看：禁止脚本执行与同源访问
        response.headers['Content-Security-Policy'] = 'sandbox'
    return response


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
    # 阶段5 C9-2：按文件名收集本次上传/替换的 Attachment id（旧同名 + 新落库），commit 后触发
    impacted_uploads = {}
    for file in file_list:
        if file.filename == '':
            continue
        filename = safe_filename(file.filename)
        # 上传/保存前收集同名既有 Attachment id（同名视为替换）
        with db.session.no_autoflush:
            replaced_ids = [row.id for row in Attachment.query.filter_by(
                project_id=project_id, filename=filename).all()]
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
        upload_entry = impacted_uploads.setdefault(
            filename, {'replaced_ids': [], 'attachments': []})
        upload_entry['replaced_ids'].extend(replaced_ids)
        upload_entry['attachments'].append(attachment)

    db.session.commit()
    # 阶段5 C9-2 挂钩：commit 后逐文件标记可能受影响（防御性，不影响上传成功/flash/redirect）
    if impacted_uploads:
        try:
            from web.services.impact_trigger_service import notify_project_file_uploaded
            for filename, upload_entry in impacted_uploads.items():
                new_ids = [att.id for att in upload_entry['attachments'] if att.id is not None]
                notify_project_file_uploaded(filename, upload_entry['replaced_ids'], new_ids)
        except Exception:
            current_app.logger.exception('标记报告章节依赖受影响失败：资料文件上传/替换')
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

"""阶段 5：报告与章节编制 API（DATA-001 §3.8–3.9、REPORT-001、DEC-001 附录C）。

会话鉴权侧（浏览器登录用户）：
- POST /api/ai/projects/<id>/reports —— 创建报告并按 304号大纲初始化章节树（限管理员/项目负责人）；
- GET  /api/ai/projects/<id>/reports —— 报告列表；
- GET  /api/ai/reports/<id> —— 报告详情（含章节树）；
- PATCH /api/ai/reports/<id>/status —— 报告整体状态流转（限管理员/项目负责人）；
- POST /api/ai/reports/<id>/sections —— 新增章节；
- PATCH /api/ai/sections/<sid> —— 编辑章节标题/顺序/所需输入；
- POST /api/ai/sections/<sid>/status —— 章节状态流转；
- DELETE /api/ai/sections/<sid> —— 删除叶子章节；
- POST /api/ai/sections/<sid>/versions —— 保存内容落新版本（Markdown，每次保存均落版本）；
- GET  /api/ai/sections/<sid>/versions —— 版本列表；
- POST /api/ai/sections/<sid>/versions/<vid>/restore —— 恢复历史版本为新工作版本；
- GET  /api/ai/notifications —— 我的通知列表（可 ?unread_only=1）；
- POST /api/ai/notifications/<id>/read —— 标记通知已读（仅本人）。

红线：
- AI 任务产出的章节内容一律为草稿，人工审核通过前不得成为已审核状态；
- AI 服务身份不提供本蓝图任何端点（报告状态由业务系统用户管理；
  AI 服务级读写走 /api/service/*，见 ai_service_api.py）。
"""

import datetime
import re

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from web.extensions import db
from web.models import Project
from web.security import can_delete_project_files, can_upload_project_files, can_view_project_files
from web.services import report_service
from web.services.report_service import ReportError

ai_reports_bp = Blueprint('ai_reports', __name__, url_prefix='/api/ai')


def _error(message, status=400):
    return jsonify({'success': False, 'error': message}), status


def _guard_error(error):
    db.session.rollback()
    return _error(str(error), getattr(error, 'status', 400))


def _project_with_write_or_error(project_id):
    """报告编制写操作：限管理员/项目负责人，且具备项目上传权限。"""
    project = Project.query.get(project_id)
    if project is None:
        return None, _error('项目不存在', 404)
    if current_user.role not in ('admin', 'engineer') or not can_upload_project_files(current_user, project):
        return None, _error('仅管理员或项目负责人可操作报告编制', 403)
    return project, None


def _report_for_user(report_id):
    report = report_service.get_report_or_error(report_id)
    project = Project.query.get(report.project_id)
    if not can_view_project_files(current_user, project):
        raise ReportError('无权限访问该报告', 403)
    return report, project


_DOWNLOAD_UNSAFE_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')


def _download_name_part(value):
    """清理下载文件名片段：替换文件系统/Content-Disposition 不安全字符与控制字符。"""
    return _DOWNLOAD_UNSAFE_RE.sub('_', str(value or '').strip()).strip().strip('.')


def _deliverable_download_name(report, project, extension):
    """正式成果下载名：YYYYMMDD-HHMM + 项目名称 + 报告类型 + 扩展名。

    不含报告/成果内部编号或版本号；项目名取报告所属 Project.name，
    报告类型取 Report.report_type；字段缺失时回退到报告名/可行性研究报告。
    """
    project_name = ''
    if project is not None:
        project_name = _download_name_part(getattr(project, 'name', ''))
    if not project_name:
        project_name = _download_name_part(getattr(report, 'report_name', '')) or '项目'
    report_type = _download_name_part(getattr(report, 'report_type', '')) or '可行性研究报告'
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M')
    return '%s%s%s.%s' % (stamp, project_name, report_type, extension)


@ai_reports_bp.route('/projects/<int:project_id>/reports', methods=['POST'])
@login_required
def create_report_api(project_id):
    project, error = _project_with_write_or_error(project_id)
    if error:
        return error
    try:
        report, _ = report_service.create_report(project_id, request.get_json(silent=True) or {},
                                                 created_by=current_user.id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': report_service.report_to_dict(report)}), 201


@ai_reports_bp.route('/projects/<int:project_id>/reports', methods=['GET'])
@login_required
def list_reports_api(project_id):
    from web.report_models import Report
    project = Project.query.get(project_id)
    if project is None:
        return _error('项目不存在', 404)
    if not can_view_project_files(current_user, project):
        return _error('无权限查看该项目报告', 403)
    rows = Report.query.filter_by(project_id=project_id).order_by(Report.id.desc()).all()
    return jsonify({'success': True, 'data': [report_service.report_to_dict(r) for r in rows]})


@ai_reports_bp.route('/reports/<int:report_id>', methods=['GET'])
@login_required
def report_detail_api(report_id):
    try:
        report, _ = _report_for_user(report_id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': {
        'report': report_service.report_to_dict(report),
        'sections': report_service.section_tree(report.id),
    }})


@ai_reports_bp.route('/reports/<int:report_id>/status', methods=['PATCH'])
@login_required
def report_status_api(report_id):
    try:
        report, project = _report_for_user(report_id)
    except ReportError as err:
        return _guard_error(err)
    if current_user.role not in ('admin', 'engineer') or not can_upload_project_files(current_user, project):
        return _error('仅管理员或项目负责人可变更报告状态', 403)
    payload = request.get_json(silent=True) or {}
    try:
        report = report_service.change_report_status(report_id, payload.get('report_status'))
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': report_service.report_to_dict(report)})


@ai_reports_bp.route('/reports/<int:report_id>/sections', methods=['POST'])
@login_required
def create_section_api(report_id):
    try:
        report, project = _report_for_user(report_id)
    except ReportError as err:
        return _guard_error(err)
    if current_user.role not in ('admin', 'engineer') or not can_upload_project_files(current_user, project):
        return _error('仅管理员或项目负责人可编辑章节结构', 403)
    try:
        section = report_service.create_section(report_id, request.get_json(silent=True) or {})
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': report_service.section_to_dict(section)}), 201


@ai_reports_bp.route('/sections/<int:section_id>', methods=['PATCH'])
@login_required
def update_section_api(section_id):
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if not can_upload_project_files(current_user, project):
            raise ReportError('仅管理员或项目负责人可编辑章节', 403)
        section = report_service.update_section(section_id, request.get_json(silent=True) or {})
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': report_service.section_to_dict(section)})


@ai_reports_bp.route('/sections/<int:section_id>/status', methods=['POST'])
@login_required
def section_status_api(section_id):
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if current_user.role not in ('admin', 'engineer') or not can_upload_project_files(current_user, project):
            raise ReportError('仅管理员或项目负责人可变更章节状态', 403)
        payload = request.get_json(silent=True) or {}
        section = report_service.change_section_status(section_id, payload.get('section_status'))
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': report_service.section_to_dict(section)})


@ai_reports_bp.route('/sections/<int:section_id>', methods=['DELETE'])
@login_required
def delete_section_api(section_id):
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if current_user.role not in ('admin', 'engineer') or not can_upload_project_files(current_user, project):
            raise ReportError('仅管理员或项目负责人可删除章节', 403)
        section_id = report_service.delete_section(section_id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': {'deleted_section_id': section_id}})


@ai_reports_bp.route('/sections/<int:section_id>/versions', methods=['POST'])
@login_required
def save_section_version_api(section_id):
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if current_user.role not in ('admin', 'engineer') or not can_upload_project_files(current_user, project):
            raise ReportError('仅管理员或项目负责人可保存章节内容', 403)
        if section.section_status == '已锁定':
            raise ReportError('已锁定章节不可编辑')
        version = report_service.save_section_version(
            section_id, request.get_json(silent=True) or {}, created_by=current_user.id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': report_service.version_to_dict(version)}), 201


@ai_reports_bp.route('/sections/<int:section_id>/versions', methods=['GET'])
@login_required
def list_versions_api(section_id):
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if not can_view_project_files(current_user, project):
            raise ReportError('无权限查看该章节', 403)
        rows = report_service.list_section_versions(section_id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': rows})


@ai_reports_bp.route('/sections/<int:section_id>/versions/<int:version_id>/restore', methods=['POST'])
@login_required
def restore_version_api(section_id, version_id):
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if current_user.role not in ('admin', 'engineer') or not can_upload_project_files(current_user, project):
            raise ReportError('仅管理员或项目负责人可恢复版本', 403)
        version = report_service.restore_section_version(section_id, version_id,
                                                         created_by=current_user.id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': report_service.version_to_dict(version)}), 201


@ai_reports_bp.route('/sections/<int:section_id>/versions/<int:version_a>/diff/<int:version_b>', methods=['GET'])
@login_required
def diff_versions_api(section_id, version_a, version_b):
    """版本差异比较（REPORT-001 §7.3）：unified diff 行列表 + 变更行数。"""
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if not can_view_project_files(current_user, project):
            raise ReportError('无权限查看该章节', 403)
        result = report_service.diff_versions(section_id, version_a, version_b)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': result})


# ---- 人工审核（DATA-001 §3.10：审核记录保留历史） ----

@ai_reports_bp.route('/sections/<int:section_id>/versions/<int:version_id>/review', methods=['POST'])
@login_required
def review_version_api(section_id, version_id):
    """人工审核章节版本：通过 / 退回修改 / 需要补充资料。限管理员或该项目创建者。"""
    from web.services import report_review_service
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if not (current_user.role == 'admin' or project.user_id == current_user.id):
            raise ReportError('只有管理员或该项目创建者可以审核章节', 403)
        record, section = report_review_service.review_section_version(
            section_id, version_id, current_user.id, request.get_json(silent=True) or {})
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': {
        'review_record_id': record.id,
        'section': report_service.section_to_dict(section),
    }})


# ---- 数据依赖索引与影响标记（REPORT-001 §6、DEC-001 附录C 口径4） ----

@ai_reports_bp.route('/sections/<int:section_id>/dependencies', methods=['GET'])
@login_required
def list_dependencies_api(section_id):
    from web.services import report_review_service
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if not can_view_project_files(current_user, project):
            raise ReportError('无权限查看该章节', 403)
        rows = report_review_service.list_dependencies(section_id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': rows})


@ai_reports_bp.route('/sections/<int:section_id>/dependencies', methods=['POST'])
@login_required
def add_dependency_api(section_id):
    from web.services import report_review_service
    try:
        section = report_service._section_or_error(section_id)
        project = Project.query.get(section.project_id)
        if current_user.role not in ('admin', 'engineer') or not can_upload_project_files(current_user, project):
            raise ReportError('仅管理员或项目负责人可登记依赖', 403)
        dep = report_review_service.add_dependency(section_id, request.get_json(silent=True) or {})
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': report_review_service.dependency_to_dict(dep)}), 201


@ai_reports_bp.route('/dependencies/<int:dep_id>/resolve', methods=['POST'])
@login_required
def resolve_dependency_api(dep_id):
    """人工确认影响状态（确认受影响/待重新计算/待重新编制/排除/已重新审核）。"""
    from web.services import report_review_service
    try:
        dep = report_review_service.SectionDataDependency.query.get(dep_id)  # noqa
        if dep is None:
            raise ReportError('依赖记录不存在', 404)
        section = report_service._section_or_error(dep.section_id)
        project = Project.query.get(section.project_id)
        if not (current_user.role == 'admin' or project.user_id == current_user.id):
            raise ReportError('只有管理员或该项目创建者可以确认影响', 403)
        dep = report_review_service.resolve_dependency(dep_id, current_user.id,
                                                       request.get_json(silent=True) or {})
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': report_review_service.dependency_to_dict(dep)})


# ---- 站内通知（REPORT-001 §6.3 第6步） ----

@ai_reports_bp.route('/notifications', methods=['GET'])
@login_required
def my_notifications_api():
    """当前用户的通知列表；?unread_only=1 只看未读。"""
    from web.notification_models import Notification, notification_to_dict
    query = Notification.query.filter_by(user_id=current_user.id)
    if request.args.get('unread_only') in ('1', 'true'):
        query = query.filter_by(is_read=False)
    rows = query.order_by(Notification.id.desc()).limit(100).all()
    unread = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
    return jsonify({'success': True, 'data': {
        'unread_count': unread,
        'notifications': [notification_to_dict(row) for row in rows],
    }})


@ai_reports_bp.route('/notifications/<int:notification_id>/read', methods=['POST'])
@login_required
def mark_notification_read_api(notification_id):
    """标记通知已读；只能操作本人通知。"""
    from web.notification_models import Notification, notification_to_dict
    row = Notification.query.get(notification_id)
    if row is None or row.user_id != current_user.id:
        return _error('通知不存在', 404)
    row.is_read = True
    db.session.commit()
    return jsonify({'success': True, 'data': notification_to_dict(row)})


# ---- 报告工作版本快照（REPORT-001 §7.1）与一致性检查（§8.3 规则版） ----

@ai_reports_bp.route('/reports/<int:report_id>/snapshots', methods=['GET'])
@login_required
def snapshots_api(report_id):
    """快照列表（最新在前）。"""
    try:
        _report_for_user(report_id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': report_service.list_snapshots(report_id)})


@ai_reports_bp.route('/reports/<int:report_id>/snapshots', methods=['POST'])
@login_required
def create_snapshot_api(report_id):
    """创建工作版本快照（限管理员/项目负责人）；报告 current_version 同步推进 Rn。"""
    try:
        report, _project = _report_for_user(report_id)
        if current_user.role not in ('admin', 'engineer') or \
                not can_upload_project_files(current_user, _project):
            raise ReportError('仅管理员或项目负责人可创建快照', 403)
        snapshot = report_service.create_snapshot(
            report_id, created_by=current_user.id,
            note=(request.get_json(silent=True) or {}).get('note'))
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': report_service.snapshot_to_dict(snapshot)}), 201


@ai_reports_bp.route('/reports/<int:report_id>/snapshots/<int:snapshot_a>/diff/<int:snapshot_b>',
                     methods=['GET'])
@login_required
def snapshot_diff_api(report_id, snapshot_a, snapshot_b):
    """两个工作版本快照对比：章节版本推进/状态变化/章节增删。"""
    try:
        _report_for_user(report_id)
        result = report_service.diff_snapshots(report_id, snapshot_a, snapshot_b)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': result})


@ai_reports_bp.route('/reports/<int:report_id>/consistency', methods=['GET'])
@login_required
def consistency_check_api(report_id):
    """报告级规则检查（§8.3 前置清单，只读）：审核齐备性/引用空缺/依赖未处理/状态汇总。"""
    try:
        _report_for_user(report_id)
        result = report_service.check_report_consistency(report_id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'data': result})


# ---- 正式成果生成与版本管理（阶段6，REPORT-001 §8.3/§9/§10） ----

@ai_reports_bp.route('/reports/<int:report_id>/deliverables', methods=['GET'])
@login_required
def deliverables_api(report_id):
    """正式成果列表（最新在前）。"""
    try:
        _report_for_user(report_id)
    except ReportError as err:
        return _guard_error(err)
    from web.services import deliverable_service
    return jsonify({'success': True,
                    'data': deliverable_service.list_deliverables(report_id)})


@ai_reports_bp.route('/reports/<int:report_id>/deliverables', methods=['POST'])
@login_required
def generate_deliverable_api(report_id):
    """生成正式成果（§8.3/§9.3 前置检查不过即 409，问题清单随响应返回）。

    限管理员/项目负责人（成果生成属正式业务动作）；生成即自动创建
    工作版本快照并落 §9.6 生成记录；正式成果存在后 AI 任务回写被拒。
    """
    try:
        report, _project = _report_for_user(report_id)
        if current_user.role not in ('admin', 'engineer') or \
                not can_upload_project_files(current_user, _project):
            raise ReportError('仅管理员或项目负责人可生成正式成果', 403)
        from web.services import deliverable_service
        deliverable = deliverable_service.generate_report_deliverable(
            report_id, created_by=current_user.id,
            note=(request.get_json(silent=True) or {}).get('note'))
    except ReportError as err:
        body = {'success': False, 'error': str(err)}
        if getattr(err, 'payload', None):
            body.update(err.payload)
        return jsonify(body), getattr(err, 'status', 400)
    return jsonify({'success': True,
                    'data': deliverable_service.deliverable_to_dict(deliverable)}), 201


@ai_reports_bp.route('/reports/<int:report_id>/deliverables/<int:deliverable_id>/download',
                     methods=['GET'])
@login_required
def download_deliverable_api(report_id, deliverable_id):
    """下载正式成果 Word 文件（send_file，附件下载）。"""
    try:
        report, project = _report_for_user(report_id)
        from web.services import deliverable_service
        deliverable, absolute_path = deliverable_service.get_deliverable_file(
            report_id, deliverable_id)
    except ReportError as err:
        return _guard_error(err)
    from flask import send_file
    return send_file(
        absolute_path,
        as_attachment=True,
        download_name=_deliverable_download_name(report, project, 'docx'),
    )


@ai_reports_bp.route('/reports/<int:report_id>/deliverables/<int:deliverable_id>/pdf/download',
                     methods=['GET'])
@login_required
def download_deliverable_pdf_api(report_id, deliverable_id):
    """下载正式成果 PDF 文件（send_file，附件下载；须已转换 PDF）。"""
    try:
        report, project = _report_for_user(report_id)
        from web.services import deliverable_service
        deliverable, absolute_path = deliverable_service.get_deliverable_pdf_file(
            report_id, deliverable_id)
    except ReportError as err:
        return _guard_error(err)
    from flask import send_file
    return send_file(
        absolute_path,
        as_attachment=True,
        download_name=_deliverable_download_name(report, project, 'pdf'),
    )


@ai_reports_bp.route('/reports/<int:report_id>/deliverables/<int:deliverable_id>/void',
                     methods=['POST'])
@login_required
def void_deliverable_api(report_id, deliverable_id):
    """废止正式成果（REPORT-001 §10.3 修订前置）。

    权限与成果文件删除一致：仅管理员或项目创建者。废止解除成果保护
    （AI 可回写章节修订），文件与记录保留，操作记入 generation_log。
    """
    try:
        _report, project = _report_for_user(report_id)
        if not can_delete_project_files(current_user, project):
            raise ReportError('仅管理员或项目创建者可废止正式成果', 403)
        from web.services import deliverable_service
        deliverable = deliverable_service.void_deliverable(
            report_id, deliverable_id,
            voided_by=current_user.id,
            note=(request.get_json(silent=True) or {}).get('note'),
        )
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': deliverable_service.deliverable_to_dict(deliverable)})


@ai_reports_bp.route('/reports/<int:report_id>/deliverables/<int:deliverable_id>/pdf',
                     methods=['POST'])
@login_required
def generate_deliverable_pdf_api(report_id, deliverable_id):
    """从正式成果 Word 转换 PDF（REPORT-001 §9.5）。

    限管理员/项目负责人（正式业务动作，同成果生成口径）；复用
    seal_engine.docx_to_pdf（LibreOffice 无头）。LibreOffice 不可用时
    返回明确错误（503）；转换后程序化基础检查结果记入生成记录。
    """
    try:
        report, _project = _report_for_user(report_id)
        if current_user.role not in ('admin', 'engineer') or \
                not can_upload_project_files(current_user, _project):
            raise ReportError('仅管理员或项目负责人可生成 PDF 成果', 403)
        from web.services import deliverable_service
        deliverable = deliverable_service.generate_deliverable_pdf(
            report_id, deliverable_id, operated_by=current_user.id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': deliverable_service.deliverable_to_dict(deliverable)})


@ai_reports_bp.route('/reports/<int:report_id>/deliverables/<int:deliverable_id>/archive',
                     methods=['PATCH'])
@login_required
def archive_deliverable_api(report_id, deliverable_id):
    """正式成果归档登记（REPORT-001 §10.2 系统内部分）。

    状态流转：已生成 → 已归档；重复归档拒绝（400）。归档时间/操作人
    记入 generation_log（§10.3）。只做成果级归档，不改报告整体状态。
    """
    try:
        report, _project = _report_for_user(report_id)
        if current_user.role not in ('admin', 'engineer') or \
                not can_upload_project_files(current_user, _project):
            raise ReportError('仅管理员或项目负责人可归档正式成果', 403)
        from web.services import deliverable_service
        deliverable = deliverable_service.archive_deliverable(
            report_id, deliverable_id, operated_by=current_user.id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True,
                    'data': deliverable_service.deliverable_to_dict(deliverable)})


@ai_reports_bp.route('/reports/<int:report_id>/deliverables/<int:deliverable_id>/knowledge/sync',
                     methods=['POST'])
@login_required
def sync_deliverable_knowledge_api(report_id, deliverable_id):
    """C13 Phase 1：管理员手动将已归档正式成果同步到 Dify 专用知识库（异步派生副本）。

    - 仅管理员可触发（含项目负责人在内的其它角色 403）；查看权限沿用报告访问口径；
    - 开关 DIFY_DELIVERABLE_SYNC_ENABLED != 1 或配置缺失：503（不触达 Dify）；
    - 成果不属于该报告 404；非“已归档”409；
    - 入队写 generation_log.dify_sync.status=待同步（202）；已有待同步/同步中/
      索引中/已同步且源文件未变时幂等返回 200，不重复入队/不重复上传；
    - 不改成果/报告状态、不创建 AiTask、不返回任何密钥或内部错误全文。
    """
    try:
        _report_for_user(report_id)
        if current_user.role != 'admin':
            raise ReportError('仅管理员可手动同步正式成果到知识库', 403)
        from web.services import deliverable_knowledge_service, deliverable_service
        deliverable, queued = deliverable_knowledge_service.queue_deliverable_sync(
            report_id, deliverable_id, requested_by=current_user.id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'queued': bool(queued),
                    'data': deliverable_service.deliverable_to_dict(deliverable)}), \
        (202 if queued else 200)


@ai_reports_bp.route('/reports/<int:report_id>/deliverables/<int:deliverable_id>/knowledge/remove-retry',
                     methods=['POST'])
@login_required
def retry_deliverable_knowledge_removal_api(report_id, deliverable_id):
    """C13 Phase 2：管理员重试移除 Dify 派生知识库文档（仅重置待移除状态）。

    - 仅管理员可触发（其它角色 403）；查看范围沿用报告访问口径；
    - 同步开关未开启 503；成果不属于该报告 404；
    - 仅已有 dify_sync.document_id 且状态为“移除失败/待移除”时允许：
      “移除失败”重置为“待移除”（202 queued=true），“待移除”幂等 200 queued=false；
    - 其它状态（已同步/已移除/已取消/无文档标识等）一律 409，不能对有效成果随意移除；
    - 只改 generation_log.dify_sync，不直接调用 Dify、不删除业务记录/成果文件、
      不返回密钥或内部错误全文。
    """
    try:
        _report_for_user(report_id)
        if current_user.role != 'admin':
            raise ReportError('仅管理员可重试移除知识库派生文档', 403)
        from web.services import deliverable_knowledge_service, deliverable_service
        deliverable, queued = deliverable_knowledge_service.retry_deliverable_removal(
            report_id, deliverable_id, requested_by=current_user.id)
    except ReportError as err:
        return _guard_error(err)
    return jsonify({'success': True, 'queued': bool(queued),
                    'data': deliverable_service.deliverable_to_dict(deliverable)}), \
        (202 if queued else 200)

"""阶段1/2：AI 任务看板（按项目查看跨项目任务状态总览）。"""

from flask import Blueprint, abort, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import func

from web.ai_models import AiTask
from web.extensions import db
from web.models import Project
from web.services.ai_task_service import PRIORITY_LABELS


ai_dashboard_bp = Blueprint('ai_dashboard', __name__, url_prefix='/ai')

TASK_STATUSES = ['待执行', '排队中', '执行中', '等待人工', '已完成', '失败', '已取消']


@ai_dashboard_bp.route('/tasks')
@login_required
def ai_tasks_dashboard():
    if current_user.role not in ('admin', 'engineer'):
        abort(403)
    project_id = request.args.get('project_id', type=int)
    status = (request.args.get('status') or '').strip()
    base_query = db.session.query(AiTask, Project.name).join(Project, AiTask.project_id == Project.id)
    count_query = db.session.query(AiTask.status, func.count(AiTask.id)).join(
        Project, AiTask.project_id == Project.id
    )
    if project_id:
        base_query = base_query.filter(AiTask.project_id == project_id)
        count_query = count_query.filter(AiTask.project_id == project_id)
    counts = {status_name: 0 for status_name in TASK_STATUSES}
    for row_status, count in count_query.group_by(AiTask.status).all():
        counts[row_status] = count
    if status:
        base_query = base_query.filter(AiTask.status == status)
    rows = base_query.order_by(AiTask.created_at.desc()).limit(200).all()
    projects = Project.query.filter_by(is_valid=1).order_by(Project.name.asc()).all()
    return render_template(
        'ai_tasks_dashboard.html',
        rows=rows,
        counts=counts,
        projects=projects,
        selected_project_id=project_id,
        selected_status=status,
        priority_labels=PRIORITY_LABELS,
        active_page='ai_tasks',
    )

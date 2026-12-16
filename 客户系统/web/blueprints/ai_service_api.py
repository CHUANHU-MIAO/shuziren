"""阶段 1：AI 服务身份受控 API。

与 /api/ai/* 的浏览器会话鉴权不同，本蓝图用服务级 Bearer 凭据鉴权，
供 Dify 工作流等外部系统以独立服务身份读取「被授权的任务上下文」。
凭据只从服务端环境变量读取，未配置时全部拒绝，不借用任何个人账号。

当前只开放只读的 read_task_context 操作；正式业务状态、计算工具等
留待对应阶段评审后按白名单扩展，本蓝图不提供任何写业务状态的能力。
"""

from flask import Blueprint, jsonify, g

from web.ai_models import AiTask
from web.services.service_auth import build_task_context, require_service_action

ai_service_bp = Blueprint('ai_service', __name__, url_prefix='/api/service')


def _error(message, status=400):
    return jsonify({'success': False, 'error': message}), status


@ai_service_bp.route('/tasks/<int:task_id>/context', methods=['GET'])
@require_service_action('read_task_context')
def task_context_api(task_id):
    """服务身份读取指定任务被授权的上下文（DATA-001 §6.2 八项）。

    只返回任务自身的授权范围；任务不存在返回 404；不触碰正式业务数据。
    """
    task = AiTask.query.get(task_id)
    if task is None:
        return _error('AI 任务不存在', 404)
    context = build_task_context(task)
    return jsonify({
        'success': True,
        'service_id': g.service_identity.get('service_id'),
        'data': context,
    })

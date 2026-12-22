"""阶段 1：AI 服务身份与服务级鉴权。

设计依据：AUTH-001 §3.6、DATA-001 §6.2、AUDIT-000（有内部 JSON API，无服务级鉴权）。
红线：
- AI 服务身份是独立身份，不借用 admin/engineer/visitor 任何个人账号；
- 服务凭据只从服务端环境变量读取，未配置时一律拒绝，绝不回落默认口令；
- 令牌用恒定时间比较，鉴权失败消息与日志不含令牌明文；
- 每次调用携带的任务上下文严格限定在该任务被授权的项目与文件范围内。
"""

import functools
import hmac
import json

from flask import current_app, g, jsonify, request

# 服务身份允许执行的操作白名单。阶段 4 接入计算工具时在此按评审结论扩展。
SERVICE_ALLOWED_ACTIONS = frozenset({
    'read_task_context',
    'run_investment_calculation',   # 阶段4：投资估算受控计算（DATA-001 附录A）
    'read_calculation_record',      # 阶段4：查询计算记录
    'read_formula_versions',        # 阶段4：查询公式口径版本
    'run_finance_calculation',      # 阶段4：财务测算受控计算（确认项2/3定稿口径）
    'run_energy_calculation',       # 阶段4：能耗测算受控计算（确认项4/5定稿口径）
    'read_calculation_records',     # 阶段4：计算记录列表（project_id/engine 过滤）
    'explain_calculation_record',   # 阶段4：AI 解释计算结果（只能引用，不得编造）
    'read_report_context',          # 阶段5：读取报告章节树与草稿（须 task_id 且同项目）
    'write_section_content',        # 阶段5：AI 回写章节草稿版本（不改报告整体状态）
})
AI_SERVICE_ID_DEFAULT = 'xmglxtv5-ai-service'
BEARER_PREFIX = 'Bearer '
# 任务上下文中项目事实的数量上限：控制 prompt 体积，防止超长资料拖垮工作流
MAX_CONTEXT_FACTS = 200
MAX_CONTEXT_FACT_VALUE_CHARS = 200


class ServiceAuthError(Exception):
    """服务鉴权失败。message 不含令牌明文。"""

    def __init__(self, message, status=403):
        super().__init__(message)
        self.status = status


def get_service_token(config=None):
    config = config if config is not None else current_app.config
    return config.get('AI_SERVICE_TOKEN')


def authenticate_service_request(headers):
    """校验服务级请求，成功返回服务身份信息，失败抛 ServiceAuthError。

    不依赖 Flask-Login 会话，不接受/不读取任何个人账号或口令。
    """
    token = get_service_token()
    if not token:
        raise ServiceAuthError('AI 服务身份未配置，服务级请求一律拒绝', status=503)
    auth = headers.get('Authorization', '') or ''
    if not auth.startswith(BEARER_PREFIX):
        raise ServiceAuthError('缺少服务身份凭据')
    provided = auth[len(BEARER_PREFIX):].strip()
    if not provided or not hmac.compare_digest(provided, token):
        raise ServiceAuthError('服务身份凭据无效')
    service_id = current_app.config.get('AI_SERVICE_ID') or AI_SERVICE_ID_DEFAULT
    return {'service_id': service_id, 'auth_type': 'service'}


def require_service_action(action):
    """装饰器：服务身份鉴权 + 操作白名单校验（独立于浏览器会话）。"""

    def decorator(view):
        @functools.wraps(view)
        def wrapper(*args, **kwargs):
            try:
                identity = authenticate_service_request(request.headers)
            except ServiceAuthError as error:
                return jsonify({'success': False, 'error': str(error)}), error.status
            if action not in SERVICE_ALLOWED_ACTIONS:
                return jsonify({'success': False, 'error': '该操作未对服务身份授权'}), 403
            g.service_identity = identity
            return view(*args, **kwargs)

        return wrapper

    return decorator


def _project_facts_for_context(project_id):
    """读取本项目事实（已确认优先），供 AI 工作流起草/分析使用。

    红线口径（DEV-001 §9.3）：每条事实携带 verification_status 与来源定位，
    未确认事实必须由 AI 明确标记，不得当作已核实信息引用。
    """
    from web.document_models import ProjectFact

    facts = (
        ProjectFact.query.filter_by(project_id=project_id)
        .order_by(ProjectFact.id.asc())
        .limit(MAX_CONTEXT_FACTS)
        .all()
    )
    facts.sort(key=lambda f: (0 if f.verification_status == '已确认' else 1, f.id))
    items = []
    for fact in facts:
        value = (fact.fact_value or '').strip()
        if len(value) > MAX_CONTEXT_FACT_VALUE_CHARS:
            value = value[:MAX_CONTEXT_FACT_VALUE_CHARS] + '…[截断]'
        items.append({
            'fact_id': fact.id,
            'fact_name': fact.fact_name,
            'fact_value': value,
            'unit': fact.unit or '',
            'verification_status': fact.verification_status,
            'source_location': fact.source_location or '',
        })
    return items


def _section_for_task(task):
    """解析任务绑定的章节：优先按 assigned_task_id 反查。

    查不到时读取 task.input_payload（JSON 字符串或已解析字典）中的 section_id
    作为兜底；仅接受同项目章节，跨项目/不存在/无 section_id 一律返回 None，
    不向任务上下文泄露其他项目的章节信息。
    """
    from web.report_models import ReportSection

    section = ReportSection.query.filter_by(assigned_task_id=task.id).first()
    if section is not None:
        return section
    payload = task.input_payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload) if payload.strip() else None
        except (TypeError, ValueError):
            payload = None
    if not isinstance(payload, dict):
        return None
    raw_section_id = payload.get('section_id')
    if raw_section_id is None or isinstance(raw_section_id, bool):
        return None
    try:
        section_id = int(raw_section_id)
    except (TypeError, ValueError):
        return None
    section = ReportSection.query.get(section_id)
    if section is None or section.project_id != task.project_id:
        return None
    return section


def build_task_context(task):
    """按 DATA-001 §6.2 生成任务授权上下文。

    仅包含该任务自身被授权的项目与文件，不返回其他任务/项目的信息。
    阶段5 增补：附带项目名称与本项目事实（已确认优先、来源随行），
    供 WF-04~09/11 等工作流起草时引用真实项目信息而非通用内容。
    """
    from web.ai_models import AiTaskFile, AiTaskStep
    from web.models import Attachment, Project
    from web.report_models import ReportSection

    files = []
    links = AiTaskFile.query.filter_by(task_id=task.id).order_by(AiTaskFile.id.asc()).all()
    for link in links:
        attachment = Attachment.query.get(link.file_id)
        if attachment is None or attachment.project_id != task.project_id:
            continue
        files.append({
            'file_id': attachment.id,
            'file_name': attachment.filename,
            'project_id': attachment.project_id,
            'file_role': link.file_role,
            'access_scope': link.access_scope,
        })

    waiting_step = AiTaskStep.query.filter_by(task_id=task.id, status='等待人工').first()
    requires_human = task.status == '等待人工' or waiting_step is not None

    project = Project.query.get(task.project_id)

    # 阶段7：附上绑定本任务的章节信息（编号/标题/父章节），
    # 供 WF-04~09 等章节体例 prompt 直接使用编号与标题，避免自拟编号。
    section_info = None
    section = _section_for_task(task)
    if section is not None:
        parent_title = None
        if section.parent_section_id is not None:
            parent = ReportSection.query.get(section.parent_section_id)
            parent_title = parent.section_title if parent is not None else None
        section_info = {
            'section_id': section.id,
            'section_code': section.section_code,
            'section_title': section.section_title,
            'parent_section_title': parent_title,
        }

    return {
        'task_id': task.id,
        'project_id': task.project_id,
        'initiator_user_id': task.initiator_user_id,
        'task_type': task.task_type,
        'task_name': task.task_name,
        'workflow_code': task.workflow_code,
        'status': task.status,
        'project': {
            'project_id': task.project_id,
            'project_name': project.name if project is not None else '',
        },
        'project_facts': _project_facts_for_context(task.project_id),
        'section': section_info,
        'authorized_scope': {
            'project_ids': [task.project_id],
            'files': files,
        },
        'allowed_actions': sorted(SERVICE_ALLOWED_ACTIONS),
        'requires_human_confirmation': bool(requires_human),
    }

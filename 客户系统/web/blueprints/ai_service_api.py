"""阶段 1/5：AI 服务身份受控 API。

与 /api/ai/* 的浏览器会话鉴权不同，本蓝图用服务级 Bearer 凭据鉴权，
供 Dify 工作流等外部系统以独立服务身份读取「被授权的任务上下文」、
调用受控计算工具（阶段4）与回写报告章节草稿（阶段5）。
凭据只从服务端环境变量读取，未配置时全部拒绝，不借用任何个人账号。

白名单（web/services/service_auth.py SERVICE_ALLOWED_ACTIONS）：
- 只读：read_task_context、read_calculation_record(s)、read_formula_versions、
  explain_calculation_record、read_report_context；
- 受控写：run_*_calculation（计算记录，不写业务状态）、write_section_content
  （只写章节版本草稿，不改报告整体状态、不动已审核/已锁定章节）。
"""

import json

from flask import Blueprint, Response, current_app, jsonify, g, request

from web.ai_models import AiTask
from web.report_models import Report, ReportSection
from web.services.deliverable_service import has_active_deliverable
from web.services.report_service import (
    ReportError,
    get_report_or_error,
    report_to_dict,
    save_section_version,
    section_tree,
    _section_or_error,
)
from web.services.service_auth import build_task_context, require_service_action

ai_service_bp = Blueprint('ai_service', __name__, url_prefix='/api/service')

# AI 可写入章节内容的状态（草稿态）；已审核/已锁定/待人工审核等人工环状态拒绝
AI_WRITABLE_SECTION_STATUSES = ('待编制', '待资料', '编制中', '退回修改')


def _error(message, status=400):
    return jsonify({'success': False, 'error': message}), status


def _task_scoped(task_id, project_id):
    """校验任务存在且属于该项目（服务身份读写都不得超出任务项目范围）。"""
    task = AiTask.query.get(int(task_id)) if task_id else None
    if task is None:
        raise ReportError('任务不存在或未提供 task_id', 404)
    if int(task.project_id) != int(project_id):
        raise ReportError('任务与报告不属于同一项目，拒绝访问', 403)
    return task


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


# ---- 阶段5：报告章节草稿读写（WF-05/06 联调接口） ----

@ai_service_bp.route('/reports/<int:report_id>/context', methods=['GET'])
@require_service_action('read_report_context')
def report_context_api(report_id):
    """服务身份读取报告章节树与各章节当前草稿内容。

    须携带 ?task_id=<AI任务id>，且任务必须属于报告所在项目（授权范围隔离）。
    只读，不返回其他项目任何数据。
    """
    try:
        report = get_report_or_error(report_id)
        task = _task_scoped(request.args.get('task_id'), report.project_id)
    except ReportError as err:
        return _error(str(err), err.status)
    # 章节正文按参数开关：WF-12 质量审查传 with_content=1（内容级检查需要正文）；
    # WF-11 等只需章节树的工作流保持默认不带——全量正文 JSON 转义后可超 Dify 节点 1MB 变量上限
    with_content = request.args.get('with_content') in ('1', 'true', 'True')
    sections = section_tree(report_id, with_content=with_content)
    payload = {
        'success': True,
        'service_id': g.service_identity.get('service_id'),
        'data': {
            'task_id': task.id,
            'report': report_to_dict(report),
            'sections': sections,
        },
    }
    # with_content 时正文体量大：UTF-8 直出（中文 3 字节/字）而非 jsonify 默认 \uXXXX 转义
    # （6 字节/字），避免全量报告上下文超 Dify HTTP 节点 1MB 变量上限
    if with_content:
        return Response(json.dumps(payload, ensure_ascii=False),
                        mimetype='application/json')
    return jsonify(payload)


@ai_service_bp.route('/sections/<int:section_id>/content', methods=['POST'])
@require_service_action('write_section_content')
def write_section_content_api(section_id):
    """AI 工作流回写章节草稿：落新版本 + 绑定任务 + 状态流转（草稿态 → AI初稿完成）。

    约束（REPORT-001、DEV-001 首期边界）：
    - 只写章节版本（AI 草稿），不改报告整体状态、不改审批/正式成果；
    - 已审核 / 已锁定 / 待人工审核 / AI审查中 / AI初稿完成 状态拒绝写入
      （避免覆盖人工在环内容；退回修改的章节须先由人工转入编制中）；
    - source_reference 原样落库，AI 须提供来源引用；无引用时记录提示。
    """
    try:
        section = _section_or_error(section_id)
        payload = request.get_json(silent=True)
        if payload is None:
            raise ReportError('请求体必须是 JSON')
        task = _task_scoped(payload.get('task_id'), section.project_id)
        if has_active_deliverable(section.report_id):
            # 成果保护（REPORT-001 §10.3）：正式成果已生成/已归档时，
            # 普通 AI 任务不得覆盖来源章节；修订须走人工修订流程
            raise ReportError(
                '该报告已存在正式成果，AI 任务不可回写章节（成果保护）；'
                '如需修订请走人工修订流程后重新生成修订版', 409)
        if section.section_status not in AI_WRITABLE_SECTION_STATUSES:
            raise ReportError(
                '章节当前状态为 %s，不允许 AI 写入（草稿态：%s）'
                % (section.section_status, '、'.join(AI_WRITABLE_SECTION_STATUSES)))
        if not (payload.get('content') or '').strip():
            raise ReportError('章节内容不能为空')
        refs = payload.get('source_reference') or []
        # 退回修改 → 编制中 → AI初稿完成：两步均为状态机允许流转，等效一跳
        version = save_section_version(
            section_id,
            {
                'content': payload.get('content'),
                'content_format': payload.get('content_format') or 'markdown',
                'source_reference': refs,
                'change_summary': payload.get('change_summary')
                    or ('AI 生成（任务 #%d）' % task.id),
            },
            created_by=None,
            generated_by_task_id=task.id,
        )
        section.assigned_task_id = task.id
        from web.extensions import db
        db.session.commit()
        # 整本生成计划：当所有章节都已由计划任务回写完成时自动形成报告版本快照（失败不影响回写）
        try:
            from web.services import assistant_service
            assistant_service.maybe_create_generation_snapshot(task.id)
        except Exception as exc:  # pragma: no cover - 防御性
            db.session.rollback()
            try:
                current_app.logger.warning('整本生成完成后自动快照失败（task_id=%s）：%s', task.id, type(exc).__name__)
            except Exception:
                pass
    except ReportError as err:
        return _error(str(err), err.status)
    return jsonify({
        'success': True,
        'data': {
            'version_id': version.id,
            'version_number': version.version_number,
            'section_id': section.id,
            'section_status': section.section_status,
        },
    }), 201

"""阶段 4：受控计算 API（DATA-001 附录 A 契约实现）。

服务级（Bearer 服务身份，复用阶段 1 service_auth）：
- POST /api/service/calculations/<engine> —— 投资估算/财务/能耗受控计算；
- GET  /api/service/calculations —— 计算记录列表（project_id/engine 过滤）；
- GET  /api/service/calculations/<record_id> —— 查询计算记录；
- GET  /api/service/calculations/<record_id>/explanation —— AI 解释（只能引用，不得编造）；
- GET  /api/service/formulas/<engine>/versions —— 查询公式口径版本。

会话级（浏览器登录用户）：
- POST /api/service/calculations/<engine>/preview —— 试算（限管理员/项目负责人）；
- GET  /api/service/projects/<project_id>/calculations —— 项目计算记录列表（项目权限）；
- POST /api/service/calculations/<record_id>/confirm —— 人工确认（管理员或项目创建者）。
"""

import json

from flask import Blueprint, current_app, g, jsonify, request
from flask_login import current_user, login_required

from web.services.energy_calc_service import (
    ENGINE_ENERGY,
    run_energy_calculation,
    seed_formula_version as seed_energy_version,
)
from web.services.finance_calc_service import (
    ENGINE_FINANCE,
    run_finance_calculation,
    seed_formula_version as seed_finance_version,
)
from web.services.investment_calc_service import (
    ENGINE_INVESTMENT,
    calculation_record_to_dict,
    run_investment_calculation,
    seed_formula_version as seed_investment_version,
)
from web.services.service_auth import require_service_action
from web.security import can_view_project_files

ai_calc_bp = Blueprint('ai_calc', __name__, url_prefix='/api/service')

_ENGINE_SEEDS = {
    ENGINE_INVESTMENT: seed_investment_version,
    ENGINE_FINANCE: seed_finance_version,
    ENGINE_ENERGY: seed_energy_version,
}

_ENGINE_RUNNERS = {
    ENGINE_INVESTMENT: run_investment_calculation,
    ENGINE_FINANCE: run_finance_calculation,
    ENGINE_ENERGY: run_energy_calculation,
}

_ENGINE_ACTIONS = {
    ENGINE_INVESTMENT: 'run_investment_calculation',
    ENGINE_FINANCE: 'run_finance_calculation',
    ENGINE_ENERGY: 'run_energy_calculation',
}


@ai_calc_bp.route('/formulas/<engine>/versions', methods=['GET'])
@require_service_action('read_formula_versions')
def formula_versions(engine):
    if engine not in _ENGINE_SEEDS:
        return jsonify({'success': False, 'error': '未知计算引擎: %s' % engine}), 404
    from web.calc_models import CalcFormulaVersion
    rows = CalcFormulaVersion.query.filter_by(engine=engine).order_by(
        CalcFormulaVersion.id.asc()).all()
    return jsonify({'success': True, 'data': [
        {
            'id': row.id,
            'engine': row.engine,
            'formula_code': row.formula_code,
            'version': row.version,
            'source_type': row.source_type,
            'source_ref': row.source_ref,
            'effective_from': row.effective_from.isoformat() + 'Z' if row.effective_from else None,
            'effective_to': row.effective_to.isoformat() + 'Z' if row.effective_to else None,
        }
        for row in rows
    ]})


def _run_service_calculation(engine):
    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify({'success': False, 'error_code': 'PARAM_MISSING', 'error': '请求体必须是 JSON'}), 400
    service_id = g.service_identity['service_id'] if hasattr(g, 'service_identity') else 'service'

    _ENGINE_SEEDS[engine]()  # 幂等：确保口径版本存在
    runner = _ENGINE_RUNNERS[engine]
    record, is_idempotent_hit = runner(
        payload,
        called_by='service',
        caller_ref=service_id,
        project_id=payload.get('project_id'),
        task_id=payload.get('task_id'),
        idempotency_key=payload.get('idempotency_key'),
    )
    # 阶段5 C9-2 挂钩：仅新落库且成功的记录触发影响标记（幂等命中不重复触发；防御性）
    if not is_idempotent_hit:
        try:
            from web.services.impact_trigger_service import notify_calculation_created
            notify_calculation_created(record, engine)
        except Exception:
            current_app.logger.exception('标记报告章节依赖受影响失败：计算记录新增 %s', engine)
    status_code = 200 if (is_idempotent_hit or record['status'] == '成功') else 422
    return jsonify({'success': record['status'] == '成功', 'data': record}), status_code


@ai_calc_bp.route('/calculations/investment', methods=['POST'])
@require_service_action('run_investment_calculation')
def investment_calculation():
    return _run_service_calculation(ENGINE_INVESTMENT)


@ai_calc_bp.route('/calculations/finance', methods=['POST'])
@require_service_action('run_finance_calculation')
def finance_calculation():
    return _run_service_calculation(ENGINE_FINANCE)


@ai_calc_bp.route('/calculations/energy', methods=['POST'])
@require_service_action('run_energy_calculation')
def energy_calculation():
    return _run_service_calculation(ENGINE_ENERGY)


@ai_calc_bp.route('/calculations/<int:record_id>', methods=['GET'])
@require_service_action('read_calculation_record')
def calculation_record(record_id):
    from web.calc_models import CalculationRecord
    record = CalculationRecord.query.get(record_id)
    if record is None:
        return jsonify({'success': False, 'error': '计算记录不存在'}), 404
    return jsonify({'success': True, 'data': calculation_record_to_dict(record)})


@ai_calc_bp.route('/calculations', methods=['GET'])
@require_service_action('read_calculation_records')
def calculation_records():
    """计算记录列表：project_id / engine / needs_human_confirm 过滤，最多 100 条。"""
    from web.calc_models import CalculationRecord
    query = CalculationRecord.query
    project_id = request.args.get('project_id', type=int)
    engine = request.args.get('engine')
    needs_confirm = request.args.get('needs_human_confirm')
    if project_id is not None:
        query = query.filter(CalculationRecord.project_id == project_id)
    if engine:
        query = query.filter(CalculationRecord.engine == engine)
    if needs_confirm is not None and needs_confirm != '':
        query = query.filter(CalculationRecord.needs_human_confirm.is_(needs_confirm in ('1', 'true', 'True')))
    rows = query.order_by(CalculationRecord.id.desc()).limit(100).all()
    return jsonify({'success': True, 'data': [calculation_record_to_dict(r) for r in rows]})


_ERROR_CODE_MEANING = {
    'PARAM_MISSING': '必填参数缺失（不静默补零，需补充后重新计算）',
    'UNIT_REQUIRED': '金额/数量单位未显式声明（需声明单位后重新计算）',
    'ENUM_UNKNOWN': '枚举取值不在口径允许范围内（需核对枚举名称）',
    'VALUE_OUT_OF_RANGE': '数值超出合理范围或负值不允许（需核实输入数据）',
}


def build_explanation(record):
    """DEV-001 §阶段4 第10项：AI 对计算结果的解释。

    解释只基于计算记录本身（display_result + 公式版本），不含任何模型推测；
    数值一律取自 display_result，缺失项留空，不编造。
    """
    data = calculation_record_to_dict(record)
    lines = []
    engine_name = {'investment': '投资估算', 'finance': '财务测算', 'energy': '能耗测算'}.get(
        record.engine, record.engine)
    version = None
    if record.formula_version_id:
        from web.calc_models import CalcFormulaVersion
        fv = CalcFormulaVersion.query.get(record.formula_version_id)
        version = fv.version if fv else None
    if record.status == '成功':
        display = data.get('display_result') or {}
        if record.engine == ENGINE_INVESTMENT:
            lines.append('按口径版本 %s 计算的投资估算结果：' % (version or '未知'))
            for key, label in [
                ('management_fee_wan', '建设单位管理费'),
                ('design_fee_wan', '工程设计费'),
                ('supervision_fee_wan', '工程监理费'),
                ('consultation_fee_wan', '前期工作咨询费'),
                ('tender_agent_fee_wan', '招标代理服务费'),
            ]:
                if display.get(key) is not None:
                    lines.append('- %s：%s 万元' % (label, display[key]))
            if display.get('fees_total_wan') is not None:
                lines.append('- 工程建设其他费用五项合计：%s 万元' % display['fees_total_wan'])
            if display.get('rounding_delta_wan'):
                lines.append('- 取整调节差额（计入已市场化费用）：%s 万元' % display['rounding_delta_wan'])
            lines.append('- 说明：本引擎首期只覆盖工程建设其他费用五项，'
                         '不含工程费用/预备费的全口径总投资')
        elif record.engine == ENGINE_FINANCE:
            lines.append('按口径版本 %s 计算的财务测算结果：' % (version or '未知'))
            if display.get('npv') is not None:
                lines.append('- 财务净现值 NPV：%s 万元' % display['npv'])
            lines.append('- 财务内部收益率 IRR：%s' % (display.get('irr_display') or ''))
            lines.append('- 投资回收期：%s' % (display.get('payback_display') or ''))
            if display.get('irr_pct') is None:
                lines.append('- 说明：现金流中途未再次变号，IRR 无解（不取任意根）')
        elif record.engine == ENGINE_ENERGY:
            lines.append('按口径版本 %s 计算的能耗测算结果：' % (version or '未知'))
            if display.get('total_eq_tce') is not None:
                lines.append('- 当量值能耗合计：%s tce（不含 include_in_total=false 的耗能工质）' % display['total_eq_tce'])
            if display.get('total_ev_tce') is not None:
                lines.append('- 等价值能耗合计：%s tce（不含 include_in_total=false 的耗能工质）' % display['total_ev_tce'])
            if display.get('total_cost_wan') is not None:
                lines.append('- 年能源费用合计：%s 万元' % display['total_cost_wan'])
        else:
            lines.append('计算完成（引擎 %s，口径版本 %s）' % (record.engine, version or '未知'))
    else:
        meaning = _ERROR_CODE_MEANING.get(record.error_code, record.error_message or '计算失败')
        lines.append('%s计算未完成：%s' % (engine_name, meaning))
        lines.append('- 错误码：%s' % (record.error_code or 'UNKNOWN'))
        if record.error_message:
            lines.append('- 详情：%s' % record.error_message)
        if record.needs_human_confirm:
            lines.append('- 该记录已标记需人工确认：请项目负责人核实输入参数后重新发起计算')
    lines.append('')
    lines.append('来源声明：本数值由受控计算引擎按口径版本 %s 生成并留痕（记录 #%s），'
                 'AI 只能引用本记录数值并注明来源，不得修改数值或另行编造计算结果。' % (version or '未知', record.id))
    return '\n'.join(lines)


@ai_calc_bp.route('/calculations/<int:record_id>/explanation', methods=['GET'])
@require_service_action('explain_calculation_record')
def calculation_explanation(record_id):
    from web.calc_models import CalculationRecord
    record = CalculationRecord.query.get(record_id)
    if record is None:
        return jsonify({'success': False, 'error': '计算记录不存在'}), 404
    return jsonify({'success': True, 'data': {
        'record_id': record.id,
        'engine': record.engine,
        'status': record.status,
        'explanation': build_explanation(record),
    }})


# ---- 会话鉴权侧（浏览器用户，项目负责人/管理员可用） ----

def _run_session_preview(engine):
    from flask_login import current_user
    if not current_user.is_authenticated:
        return jsonify({'success': False, 'error': '未登录'}), 401
    if current_user.role not in ('admin', 'engineer'):
        return jsonify({'success': False, 'error': '仅管理员或项目负责人可执行受控计算'}), 403
    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify({'success': False, 'error_code': 'PARAM_MISSING', 'error': '请求体必须是 JSON'}), 400
    _ENGINE_SEEDS[engine]()
    record, is_idempotent_hit = _ENGINE_RUNNERS[engine](
        payload,
        called_by='user',
        caller_ref=str(current_user.id),
        project_id=payload.get('project_id'),
        idempotency_key=payload.get('idempotency_key'),
    )
    # 阶段5 C9-2 挂钩：试算落库的新记录同样触发影响标记（幂等命中不重复触发；防御性）
    if not is_idempotent_hit:
        try:
            from web.services.impact_trigger_service import notify_calculation_created
            notify_calculation_created(record, engine)
        except Exception:
            current_app.logger.exception('标记报告章节依赖受影响失败：计算记录新增 %s', engine)
    return jsonify({'success': record['status'] == '成功', 'data': record}), \
        (200 if record['status'] == '成功' else 422)


@ai_calc_bp.route('/calculations/investment/preview', methods=['POST'])
def investment_calculation_preview():
    """登录用户试算：计算并落库，关联项目（可选）。不走服务身份。"""
    return _run_session_preview(ENGINE_INVESTMENT)


@ai_calc_bp.route('/calculations/finance/preview', methods=['POST'])
def finance_calculation_preview():
    return _run_session_preview(ENGINE_FINANCE)


@ai_calc_bp.route('/calculations/energy/preview', methods=['POST'])
def energy_calculation_preview():
    return _run_session_preview(ENGINE_ENERGY)


# ---- 会话侧：计算记录列表与人工确认（DEV-001 阶段4 第9项） ----

def _calculation_to_row(record):
    """列表行：不含 input_snapshot/raw_result 大字段，保持轻量。"""
    version = None
    if record.formula_version_id:
        from web.calc_models import CalcFormulaVersion
        fv = CalcFormulaVersion.query.get(record.formula_version_id)
        version = fv.version if fv else None
    return {
        'id': record.id,
        'project_id': record.project_id,
        'task_id': record.task_id,
        'engine': record.engine,
        'formula_version': version,
        'unit_system': record.unit_system,
        'display_result': json.loads(record.display_result) if record.display_result else None,
        'status': record.status,
        'error_code': record.error_code,
        'error_message': record.error_message,
        'needs_human_confirm': bool(record.needs_human_confirm),
        'confirmed_by': record.confirmed_by,
        'confirmed_at': record.confirmed_at.isoformat() + 'Z' if record.confirmed_at else None,
        'created_at': record.created_at.isoformat() + 'Z' if record.created_at else None,
    }


@ai_calc_bp.route('/projects/<int:project_id>/calculations', methods=['GET'])
@login_required
def project_calculations(project_id):
    from web.calc_models import CalculationRecord
    from web.models import Project
    project = Project.query.get(project_id)
    if project is None:
        return jsonify({'success': False, 'error': '项目不存在'}), 404
    if not can_view_project_files(current_user, project):
        return jsonify({'success': False, 'error': '无权限查看该项目计算记录'}), 403
    rows = CalculationRecord.query.filter_by(project_id=project_id).order_by(
        CalculationRecord.id.desc()).limit(100).all()
    return jsonify({'success': True, 'data': [_calculation_to_row(r) for r in rows]})


@ai_calc_bp.route('/calculations/<int:record_id>/confirm', methods=['POST'])
@login_required
def confirm_calculation(record_id):
    """人工确认一条「需人工确认」的计算记录（DEV-001 阶段4 第9项）。

    确认含义：人工已核实该记录的参数缺口/异常，作为待办闭环；
    修正后的真实数值以重新发起计算产生的新记录为准，本确认不改变任何数值。
    权限：管理员或该项目创建者（与项目事实 verify 口径一致）。
    """
    from web.calc_models import CalculationRecord
    from web.extensions import db
    from web.models import Project
    record = CalculationRecord.query.get(record_id)
    if record is None:
        return jsonify({'success': False, 'error': '计算记录不存在'}), 404
    if not record.needs_human_confirm:
        return jsonify({'success': False, 'error': '该记录不需要人工确认'}), 400
    if record.confirmed_at is not None:
        return jsonify({'success': False, 'error': '该记录已人工确认，无需重复确认'}), 400
    project = Project.query.get(record.project_id) if record.project_id else None
    if current_user.role != 'admin' and not (
        project is not None and project.user_id == current_user.id
    ):
        return jsonify({'success': False, 'error': '只有管理员或该项目创建者可以确认计算记录'}), 403
    record.confirmed_by = current_user.id
    record.confirmed_at = __import__('datetime').datetime.utcnow()
    confirmed_record_id = record.id
    confirmed_record_engine = record.engine
    db.session.commit()
    # 阶段5 C9-2 挂钩：确认成功落库后标记引用该计算记录的依赖（防御性，不影响确认响应）
    try:
        from web.services.impact_trigger_service import notify_calculation_confirmed
        notify_calculation_confirmed(confirmed_record_id, confirmed_record_engine)
    except Exception:
        current_app.logger.exception('标记报告章节依赖受影响失败：计算记录确认 #%s', confirmed_record_id)
    return jsonify({'success': True, 'data': _calculation_to_row(record)})

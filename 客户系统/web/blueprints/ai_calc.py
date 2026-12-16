"""阶段 4：服务级受控计算 API（DATA-001 附录 A 契约实现）。

- 鉴权：复用阶段 1 service_auth（Bearer 服务身份，凭据仅环境变量，无默认回落），
  独立于浏览器会话；
- POST /api/service/calculations/investment —— 投资估算计算（首引擎）；
- POST /api/service/calculations/finance —— 财务测算计算（NPV/IRR/回收期）；
- POST /api/service/calculations/energy —— 能耗测算计算（tce/年费用合计）；
- GET  /api/service/calculations/<record_id> —— 查询计算记录；
- GET  /api/service/formulas/<engine>/versions —— 查询公式口径版本。
"""

import json

from flask import Blueprint, g, jsonify, request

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
    record, _ = _ENGINE_RUNNERS[engine](
        payload,
        called_by='user',
        caller_ref=str(current_user.id),
        project_id=payload.get('project_id'),
        idempotency_key=payload.get('idempotency_key'),
    )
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

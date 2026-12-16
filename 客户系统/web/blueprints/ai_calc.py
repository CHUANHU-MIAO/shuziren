"""阶段 4：服务级受控计算 API（DATA-001 附录 A 契约实现）。

- 鉴权：复用阶段 1 service_auth（Bearer 服务身份，凭据仅环境变量，无默认回落），
  独立于浏览器会话；
- POST /api/service/calculations/investment —— 投资估算计算（首引擎）；
- GET  /api/service/calculations/<record_id> —— 查询计算记录；
- GET  /api/service/formulas/investment/versions —— 查询公式口径版本。
"""

import json

from flask import Blueprint, g, jsonify, request

from web.services.investment_calc_service import (
    ENGINE_INVESTMENT,
    calculation_record_to_dict,
    run_investment_calculation,
    seed_formula_version,
)
from web.services.service_auth import require_service_action

ai_calc_bp = Blueprint('ai_calc', __name__, url_prefix='/api/service')


@ai_calc_bp.route('/formulas/investment/versions', methods=['GET'])
@require_service_action('read_formula_versions')
def formula_versions():
    from web.calc_models import CalcFormulaVersion
    rows = CalcFormulaVersion.query.filter_by(engine=ENGINE_INVESTMENT).order_by(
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


@ai_calc_bp.route('/calculations/investment', methods=['POST'])
@require_service_action('run_investment_calculation')
def investment_calculation():
    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify({'success': False, 'error_code': 'PARAM_MISSING', 'error': '请求体必须是 JSON'}), 400
    # 服务身份从 g 上下文取（require_service_action 已写入）
    service_id = g.service_identity['service_id'] if hasattr(g, 'service_identity') else 'service'

    seed_formula_version()  # 幂等：确保口径版本存在
    record, is_idempotent_hit = run_investment_calculation(
        payload,
        called_by='service',
        caller_ref=service_id,
        project_id=payload.get('project_id'),
        task_id=payload.get('task_id'),
        idempotency_key=payload.get('idempotency_key'),
    )
    status_code = 200 if is_idempotent_hit else (200 if record['status'] == '成功' else 422)
    return jsonify({'success': record['status'] == '成功', 'data': record}), status_code


@ai_calc_bp.route('/calculations/<int:record_id>', methods=['GET'])
@require_service_action('read_calculation_record')
def calculation_record(record_id):
    from web.calc_models import CalculationRecord
    record = CalculationRecord.query.get(record_id)
    if record is None:
        return jsonify({'success': False, 'error': '计算记录不存在'}), 404
    return jsonify({'success': True, 'data': calculation_record_to_dict(record)})


# ---- 会话鉴权侧（浏览器用户，项目负责人/管理员可用） ----

@ai_calc_bp.route('/calculations/investment/preview', methods=['POST'])
def investment_calculation_preview():
    """登录用户试算：计算并落库，关联项目（可选）。不走服务身份。"""
    from flask_login import current_user
    if not current_user.is_authenticated:
        return jsonify({'success': False, 'error': '未登录'}), 401
    if current_user.role not in ('admin', 'engineer'):
        return jsonify({'success': False, 'error': '仅管理员或项目负责人可执行受控计算'}), 403
    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify({'success': False, 'error_code': 'PARAM_MISSING', 'error': '请求体必须是 JSON'}), 400
    seed_formula_version()
    record, _ = run_investment_calculation(
        payload,
        called_by='user',
        caller_ref=str(current_user.id),
        project_id=payload.get('project_id'),
        idempotency_key=payload.get('idempotency_key'),
    )
    return jsonify({'success': record['status'] == '成功', 'data': record}), \
        (200 if record['status'] == '成功' else 422)

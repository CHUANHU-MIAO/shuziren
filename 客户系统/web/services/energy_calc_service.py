"""阶段 4：服务端受控能耗测算计算服务（第三引擎）。

口径依据（2026-12-16 用户确认，见 DEC-001 附录 B 确认项 4/5/6 定稿）：
- tce 合计（等价值/当量值）按 include_in_total 过滤（!== false 语义，缺省计入），
  与前端 energy_estimate.html computeTotals 及 core 一致（确认项 4 定稿修正后口径）；
- 年费用合计不过滤（耗能工质费用仍计入成本，与前端一致）；
- 折标系数权威来源 = GB/T 2589-2020《综合能耗计算通则》（确认项 5 定稿，
  已入库 Dify 知识库），运行时系数随输入行提供（生产 EnergyFactor 表可编辑）；
- 容差（确认项 6）：万元显示 ≤0.01；
- 本服务不依赖、不引用 core（R4 红线）；与生产 JS 12 组样本逐字段对拍见
  tests/test_stage4_finance_energy_calc.py。
"""

import datetime
import json
import math

ENGINE_ENERGY = 'energy'
FORMULA_VERSION = 'energy-gbt2589-2026.1'
UNIT_SYSTEM = 'tce-wan-yuan'

ERROR_PARAM_MISSING = 'PARAM_MISSING'
ERROR_VALUE_OUT_OF_RANGE = 'VALUE_OUT_OF_RANGE'
ERROR_ENUM_UNKNOWN = 'ENUM_UNKNOWN'
ERROR_CALC_INTERNAL = 'CALC_INTERNAL_ERROR'


def round2(value):
    """与生产 JS round2（Math.round(n*100)/100）逐位一致：半值向上（toward +∞）。

    不能用 Python round()（银行家舍入）；floor(v+0.5) 与 Math.round 等价。
    """
    v = (value if value is not None else 0) * 100
    return math.floor(v + 0.5) / 100


def compute_energy_totals(rows):
    """能耗合计（与生产 JS computeTotals 逐行一致）：

    - tce 合计按 include_in_total !== false 过滤；
    - 年费用合计不过滤（工质费用仍计入成本）。
    返回全精度 (total_eq, total_ev, total_cost)。
    """
    total_eq = 0.0
    total_ev = 0.0
    total_cost = 0.0
    for r in rows:
        qty = float(r.get('annual_qty') or 0)
        eq_coef = float(r.get('equivalent_coef') or 0)
        ev_coef = float(r.get('equivalent_coef_val') or 0)
        price = float(r.get('unit_price') or 0)
        if r.get('include_in_total') is not False:
            total_eq += qty * eq_coef
            total_ev += qty * ev_coef
        total_cost += qty * price / 10000
    return total_eq, total_ev, total_cost


def compute_energy(payload):
    """纯计算（不落库）：返回 (result_dict, error_code, message)。"""
    rows, error_code, message = _validate_input(payload)
    if error_code:
        return None, error_code, message
    try:
        total_eq, total_ev, total_cost = compute_energy_totals(rows)
        counted = [r for r in rows if r.get('include_in_total') is not False]
        raw = {
            'total_eq_tce': total_eq,
            'total_ev_tce': total_ev,
            'total_cost_wan': total_cost,
            'row_count': len(rows),
            'counted_row_count': len(counted),
        }
        display = {
            'total_eq_tce': round2(total_eq),
            'total_ev_tce': round2(total_ev),
            'total_cost_wan': round2(total_cost),
        }
        return {
            'engine': ENGINE_ENERGY,
            'formula_version': FORMULA_VERSION,
            'unit_system': UNIT_SYSTEM,
            'raw_result': raw,
            'display_result': display,
        }, None, None
    except Exception as error:  # noqa: BLE001 - 记录后统一转内部错误
        return None, ERROR_CALC_INTERNAL, '计算内部错误: %s' % error


def _validate_input(payload):
    """返回 (rows, error_code, message)。"""
    if payload is None or not isinstance(payload, dict):
        return None, ERROR_PARAM_MISSING, '请求体缺失或不是对象'
    rows = payload.get('rows')
    if rows is None:
        return None, ERROR_PARAM_MISSING, 'rows 必填（缺失转人工，不静默补零）'
    if not isinstance(rows, list) or len(rows) == 0:
        return None, ERROR_VALUE_OUT_OF_RANGE, 'rows 必须是非空对象数组'
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            return None, ERROR_VALUE_OUT_OF_RANGE, 'rows[%d] 不是对象' % i
        for key in ('annual_qty', 'equivalent_coef', 'equivalent_coef_val', 'unit_price'):
            value = r.get(key)
            if value is None:
                continue  # 与前端 r.annual_qty || 0 一致：缺省按 0
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None, ERROR_VALUE_OUT_OF_RANGE, 'rows[%d].%s 不是有效数值' % (i, key)
            if math.isnan(value) or math.isinf(value):
                return None, ERROR_VALUE_OUT_OF_RANGE, 'rows[%d].%s 非法（NaN/Inf）' % (i, key)
        qty = r.get('annual_qty')
        if qty is not None and float(qty) < 0:
            return None, ERROR_VALUE_OUT_OF_RANGE, 'rows[%d].annual_qty 不允许负值' % i
        if 'include_in_total' in r and not isinstance(r['include_in_total'], bool):
            return None, ERROR_ENUM_UNKNOWN, 'rows[%d].include_in_total 必须是布尔值' % i
    return rows, None, None


def _formula_version_record():
    from web.calc_models import CalcFormulaVersion
    return CalcFormulaVersion.query.filter_by(
        engine=ENGINE_ENERGY, version=FORMULA_VERSION,
    ).order_by(CalcFormulaVersion.id.desc()).first()


def seed_formula_version(force=False):
    """写入能耗公式口径版本种子（幂等）。返回是否新写入。"""
    from web.calc_models import CalcFormulaVersion
    if not force and _formula_version_record() is not None:
        return False
    rule = {
        'totals': {
            'total_eq_tce': 'sum(annual_qty * equivalent_coef) where include_in_total !== false',
            'total_ev_tce': 'sum(annual_qty * equivalent_coef_val) where include_in_total !== false',
            'total_cost_wan': 'sum(annual_qty * unit_price / 10000) over all rows (not filtered)',
        },
        'include_semantics': '缺省视为计入（与前端 !== false 一致）',
        'factor_source': 'GB/T 2589-2020 综合能耗计算通则（Dify知识库:工程定额与技术标准依据）；运行时系数随输入行提供',
        'display_rounding': 'round2_half_up',
        'tolerance': {'wan_display': 0.01},
    }
    version = CalcFormulaVersion(
        engine=ENGINE_ENERGY,
        formula_code='energy_totals',
        version=FORMULA_VERSION,
        rule_json=json.dumps(rule, ensure_ascii=False),
        source_type='生产页面JS口径+权威因子文件+用户确认定稿',
        source_ref='生产页面energy_estimate.html computeTotals口径一致;DEC-001附录B确认项4/5/6(2026-12-16定稿:导出按include过滤;因子源=GB/T 2589-2020)',
        effective_from=datetime.datetime.utcnow(),
        confirmed_by=None,
        confirmed_at=datetime.datetime.utcnow(),
    )
    from web.extensions import db
    db.session.add(version)
    db.session.commit()
    return True


def run_energy_calculation(payload, called_by='service', caller_ref=None,
                           project_id=None, task_id=None, step_id=None,
                           idempotency_key=None):
    """受控计算入口：校验 → 计算 → 落库 → 返回记录字典。"""
    from web.calc_models import CalculationRecord

    if idempotency_key:
        existing = CalculationRecord.query.filter_by(
            engine=ENGINE_ENERGY, idempotency_key=idempotency_key,
        ).order_by(CalculationRecord.id.desc()).first()
        if existing is not None:
            return calculation_record_to_dict(existing), True

    result, error_code, message = compute_energy(payload)
    version_row = _formula_version_record()
    record = CalculationRecord(
        project_id=project_id,
        task_id=task_id,
        step_id=step_id,
        engine=ENGINE_ENERGY,
        formula_code='energy_totals',
        formula_version_id=version_row.id if version_row else None,
        input_snapshot=json.dumps(payload or {}, ensure_ascii=False, default=str),
        unit_system=UNIT_SYSTEM,
        factor_source_version=FORMULA_VERSION,
        raw_result=json.dumps(result['raw_result'], ensure_ascii=False) if result else None,
        display_result=json.dumps(result['display_result'], ensure_ascii=False) if result else None,
        status='成功' if result else '失败',
        error_code=error_code,
        error_message=message,
        called_by=called_by,
        caller_ref=caller_ref,
        needs_human_confirm=bool(error_code),
        idempotency_key=idempotency_key,
    )
    from web.extensions import db
    db.session.add(record)
    db.session.commit()
    return calculation_record_to_dict(record), False


def calculation_record_to_dict(record):
    from web.services.investment_calc_service import calculation_record_to_dict as base_to_dict
    return base_to_dict(record)

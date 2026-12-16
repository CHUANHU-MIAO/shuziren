"""阶段 4：服务端受控财务测算计算服务（第二引擎）。

口径依据（2026-12-16 用户确认，见 DEC-001 附录 B 确认项 2/3/6 定稿）：
- NPV：与生产 JS calcNPV 一致（现金流第 0 期不折现，t 从 0 起）；
- IRR：二分法（区间 [-0.5, 5.0]，200 次迭代），量纲百分数保留两位；
  非常规现金流（变号 >1 次）标注无解（返回 None），不取任意根（确认项 3）；
  区间外（< -50% 或 > 1000%）同样视为无解；
- 回收期：T-1+|上年累计净现金流|/当年净现金流（0 基索引 t-1，与 core
  calculate_payback_period 及页面文字说明一致，确认项 2 定稿修正后口径）；
- 容差（确认项 6）：金额 ≤1 元、IRR ≤0.01 个百分点、回收期 ≤0.01 年；
- 本服务不依赖、不引用 core（R4 红线）；与生产 JS 12 组样本逐字段对拍见
  tests/test_stage4_finance_energy_calc.py。
"""

import datetime
import json
import math

ENGINE_FINANCE = 'finance'
FORMULA_VERSION = 'finance-prodjs-2026.1'
UNIT_SYSTEM = 'wan-yuan'  # 由输入 cash_flows_unit 声明；记录口径一致

ERROR_PARAM_MISSING = 'PARAM_MISSING'
ERROR_UNIT_REQUIRED = 'UNIT_REQUIRED'
ERROR_VALUE_OUT_OF_RANGE = 'VALUE_OUT_OF_RANGE'
ERROR_ENUM_UNKNOWN = 'ENUM_UNKNOWN'
ERROR_CALC_INTERNAL = 'CALC_INTERNAL_ERROR'

IRR_LO = -0.5
IRR_HI = 5.0
IRR_MAX_ITER = 200
IRR_PRECISION = 1e-8


def round2(value):
    """与生产 JS round2（Math.round(n*100)/100）逐位一致：半值向上（toward +∞）。

    不能用 Python round()（银行家舍入，3.625→3.62，JS 得 3.63）。
    """
    v = (value if value is not None else 0) * 100
    return math.floor(v + 0.5) / 100


def calc_npv(rate, cash_flows):
    """净现值：现金流第 0 期不折现（与生产 JS calcNPV 逐行一致）。"""
    npv = 0.0
    for t, cf in enumerate(cash_flows):
        npv += cf / math.pow(1 + rate, t)
    return npv


def cash_flow_sign_changes(cash_flows):
    """现金流变号次数（忽略 0）。与生产 JS cashFlowSignChanges 一致。"""
    changes = 0
    last_sign = 0
    for cf in cash_flows:
        s = 1 if cf > 0 else (-1 if cf < 0 else 0)
        if s != 0:
            if last_sign != 0 and s != last_sign:
                changes += 1
            last_sign = s
    return changes


def calc_irr(cash_flows):
    """内部收益率（百分数两位）；非常规现金流/区间外无解返回 None。

    与生产 JS calcIRR 逐行一致（确认项 3 定稿口径）。
    """
    if cash_flow_sign_changes(cash_flows) > 1:
        return None
    lo, hi = IRR_LO, IRR_HI
    for _ in range(IRR_MAX_ITER):
        mid = (lo + hi) / 2
        npv = calc_npv(mid, cash_flows)
        if npv > 0:
            lo = mid
        else:
            hi = mid
        if abs(hi - lo) < IRR_PRECISION:
            break
    irr = (lo + hi) / 2
    if irr < IRR_LO or irr > 10:
        return None
    return round2(irr * 100)


def calc_payback_period(cash_flows):
    """静态投资回收期（年）；无法回收返回 None。

    权威公式 = T-1+|上年累计|/当年净现金流（0 基索引 t-1，确认项 2 定稿），
    与 core calculate_payback_period 一致；首年即转正返回 0。
    """
    cum = 0.0
    for t, cf in enumerate(cash_flows):
        cum += cf
        if cum >= 0:
            if t == 0:
                return 0
            prev = cum - cf
            if cf != 0:
                return round2(t - 1 + (-prev) / cf)
            return t
    return None


def compute_finance(payload):
    """纯计算（不落库）：返回 (result_dict, error_code, message)。"""
    result, error_code, message = _validate_input(payload)
    if error_code:
        return None, error_code, message
    try:
        flows = result['cash_flows']
        rate = result['discount_rate']
        irr = calc_irr(flows)
        payback = calc_payback_period(flows)
        raw = {
            'npv': calc_npv(rate, flows),
            'irr_pct_raw': irr,
            'payback_years_raw': payback,
            'sign_changes': cash_flow_sign_changes(flows),
        }
        display = {
            'npv': round2(raw['npv']),
            'irr_pct': irr if irr is not None else None,
            'irr_display': ('%.2f%%' % irr) if irr is not None else '无解',
            'payback_years': payback if payback is not None else None,
            'payback_display': ('%.2f年' % payback) if payback is not None else '无法回收',
        }
        return {
            'engine': ENGINE_FINANCE,
            'formula_version': FORMULA_VERSION,
            'unit_system': UNIT_SYSTEM,
            'raw_result': raw,
            'display_result': display,
        }, None, None
    except Exception as error:  # noqa: BLE001 - 记录后统一转内部错误
        return None, ERROR_CALC_INTERNAL, '计算内部错误: %s' % error


def _validate_input(payload):
    """返回 (validated_dict, error_code, message)。单位必须显式声明。"""
    if payload is None or not isinstance(payload, dict):
        return None, ERROR_PARAM_MISSING, '请求体缺失或不是对象'
    flows = payload.get('cash_flows')
    if flows is None:
        return None, ERROR_PARAM_MISSING, 'cash_flows 必填（缺失转人工，不静默补零）'
    if not isinstance(flows, list) or len(flows) == 0:
        return None, ERROR_VALUE_OUT_OF_RANGE, 'cash_flows 必须是非空数值数组'
    parsed = []
    for i, cf in enumerate(flows):
        if isinstance(cf, bool) or not isinstance(cf, (int, float)):
            return None, ERROR_VALUE_OUT_OF_RANGE, 'cash_flows[%d] 不是有效数值' % i
        if math.isnan(cf) or math.isinf(cf):
            return None, ERROR_VALUE_OUT_OF_RANGE, 'cash_flows[%d] 非法（NaN/Inf）' % i
        parsed.append(float(cf))
    unit = payload.get('cash_flows_unit')
    if not unit:
        return None, ERROR_UNIT_REQUIRED, 'cash_flows_unit 必填（yuan/wan），禁止隐式推断'
    if unit not in ('yuan', 'wan'):
        return None, ERROR_ENUM_UNKNOWN, 'cash_flows_unit 仅支持 yuan/wan'
    rate = payload.get('discount_rate')
    if rate is None:
        return None, ERROR_PARAM_MISSING, 'discount_rate 必填（小数，如 0.06；缺失转人工）'
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        return None, ERROR_VALUE_OUT_OF_RANGE, 'discount_rate 不是有效数值'
    rate = float(rate)
    if math.isnan(rate) or math.isinf(rate) or rate < -0.5 or rate > 5:
        return None, ERROR_VALUE_OUT_OF_RANGE, 'discount_rate 超出支持范围 [-0.5, 5]'
    return {'cash_flows': parsed, 'discount_rate': rate,
            'cash_flows_unit': unit}, None, None


def _formula_version_record():
    from web.calc_models import CalcFormulaVersion
    return CalcFormulaVersion.query.filter_by(
        engine=ENGINE_FINANCE, version=FORMULA_VERSION,
    ).order_by(CalcFormulaVersion.id.desc()).first()


def seed_formula_version(force=False):
    """写入财务公式口径版本种子（幂等）。返回是否新写入。"""
    from web.calc_models import CalcFormulaVersion
    if not force and _formula_version_record() is not None:
        return False
    rule = {
        'npv_convention': 'cash_flows[0] undiscounted, t starts at 0',
        'irr': {
            'algorithm': 'bisection',
            'search_bounds': [IRR_LO, IRR_HI],
            'max_iterations': IRR_MAX_ITER,
            'precision': IRR_PRECISION,
            'quantity': 'percent_2dp',
            'non_conventional_handling': 'mark_no_solution (sign_changes > 1), never take arbitrary root',
            'out_of_range_handling': 'mark_no_solution',
        },
        'payback': {
            'formula': 'T-1+|prev_cumulative|/current_cf (0-based index)',
            'first_year_positive': 'return 0',
            'unrecoverable': 'return null',
        },
        'display_rounding': 'round2_half_up',
        'tolerance': {'amount_yuan': 1, 'irr_pp': 0.01, 'payback_year': 0.01},
    }
    version = CalcFormulaVersion(
        engine=ENGINE_FINANCE,
        formula_code='finance_npv_irr_payback',
        version=FORMULA_VERSION,
        rule_json=json.dumps(rule, ensure_ascii=False),
        source_type='生产页面JS口径+用户确认定稿',
        source_ref='生产页面_finance_shared_js.html口径一致(2026-12-16修正后);DEC-001附录B确认项2/3/6(2026-12-16定稿:回收期=T-1+|累计负值|/当年净现金流;IRR=二分+百分数+无解标注)',
        effective_from=datetime.datetime.utcnow(),
        confirmed_by=None,
        confirmed_at=datetime.datetime.utcnow(),
    )
    from web.extensions import db
    db.session.add(version)
    db.session.commit()
    return True


def run_finance_calculation(payload, called_by='service', caller_ref=None,
                            project_id=None, task_id=None, step_id=None,
                            idempotency_key=None):
    """受控计算入口：校验 → 计算 → 落库 → 返回记录字典。"""
    from web.calc_models import CalculationRecord

    if idempotency_key:
        existing = CalculationRecord.query.filter_by(
            engine=ENGINE_FINANCE, idempotency_key=idempotency_key,
        ).order_by(CalculationRecord.id.desc()).first()
        if existing is not None:
            return calculation_record_to_dict(existing), True

    result, error_code, message = compute_finance(payload)
    version_row = _formula_version_record()
    record = CalculationRecord(
        project_id=project_id,
        task_id=task_id,
        step_id=step_id,
        engine=ENGINE_FINANCE,
        formula_code='finance_npv_irr_payback',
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

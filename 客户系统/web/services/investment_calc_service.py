"""阶段 4：服务端受控投资估算计算服务（首引擎）。

口径依据（2026-12-16 用户确认，见 DEC-001 附录 B 确认项 1 定稿）：
- 权威口径 = 生产页面 JS = 河北 2018 其他费定额（差额定率累进、直线内插法）；
- 超出定额最高档时延续最后一档直线外推（与生产 JS 现状一致）；
- 展示值默认四舍五入保留两位（round2）；取整选项（向上/向下取整到整数/整十/整百）
  仅作用总投资合计，差额由已市场化费用承载（生产页面行为，服务端只返回目标值与差额）；
- core/ 的旧分档表与口径不一致，本服务不依赖、不引用 core（R4 红线）。

校验与缺失处理（DATA-001 附录 A §3.4/§3.5）：
- 必填缺失/单位未声明 → 转人工（needs_human_confirm），不静默补零；
- 负值/越界 → 拒绝并返回错误码；未知枚举 → 转人工；
- 幂等：同一 idempotency_key 返回既有计算记录。
"""

import datetime
import json
import math

from web.extensions import db

ENGINE_INVESTMENT = 'investment'
FORMULA_VERSION = 'investment-hb2018-2026.1'
UNIT_SYSTEM = 'wan-yuan'

WAN_PER_YUAN = 10000.0

ERROR_PARAM_MISSING = 'PARAM_MISSING'
ERROR_UNIT_REQUIRED = 'UNIT_REQUIRED'
ERROR_VALUE_OUT_OF_RANGE = 'VALUE_OUT_OF_RANGE'
ERROR_ENUM_UNKNOWN = 'ENUM_UNKNOWN'
ERROR_FORMULA_VERSION_MISSING = 'FORMULA_VERSION_MISSING'
ERROR_CALC_INTERNAL = 'CALC_INTERNAL_ERROR'

TOLERANCE = 1e-9

# ---- 生产 JS 口径快照（investment_estimate.html 真实提取，勿手改） ----

CONSULTATION_TIERS = [
    {'min': 0, 'max': 1000, 'min_fee': 4.5, 'max_fee': 7.5},
    {'min': 1000, 'max': 3000, 'min_fee': 7.5, 'max_fee': 18},
    {'min': 3000, 'max': 10000, 'min_fee': 18, 'max_fee': 42},
    {'min': 10000, 'max': 50000, 'min_fee': 42, 'max_fee': 112},
    {'min': 50000, 'max': 100000, 'min_fee': 112, 'max_fee': 165},
]

DESIGN_BRACKETS = [
    (200, 9.0), (500, 20.9), (1000, 38.8), (3000, 103.8), (5000, 163.9),
    (8000, 249.6), (10000, 304.8), (20000, 566.8), (40000, 1054.0),
    (60000, 1515.2), (80000, 1960.1), (100000, 2393.4),
]

MANAGEMENT_BRACKETS = [
    (1000, 2.0, 0.0),      # (上限万元, 费率%, 累进起点费用)
    (5000, 1.5, 20.0),
    (10000, 1.2, 80.0),
    (50000, 1.0, 140.0),
    (100000, 0.8, 540.0),
    (None, 0.4, 940.0),
]

SUPERVISION_BRACKETS = [
    (500, 16.5), (1000, 30.1), (3000, 78.1), (5000, 120.8), (8000, 181.0),
    (10000, 218.6), (20000, 393.4), (40000, 708.2), (60000, 991.4),
    (80000, 1255.8), (100000, 1507.0), (200000, 2712.5), (400000, 4882.6),
    (600000, 6835.6),
]

TENDER_TIERS = [
    (100, 0.010), (500, 0.007), (1000, 0.0055), (5000, 0.0035),
    (10000, 0.002), (100000, 0.0005), (None, 0.0001),
]


def round2(value):
    """与生产 JS round2（Math.round(n*100)/100）逐位一致：半值向上（toward +∞）。

    不能用 Python round()（银行家舍入，3.625→3.62，JS 得 3.63）；
    floor(v+0.5) 与 Math.round 等价（2026-12-16 财务引擎对拍 FIN-11 揭示后统一修正）。
    """
    v = (value or 0) * 100
    return math.floor(v + 0.5) / 100


def calc_rounding_target(total, mode):
    """投资估算取整（用户 2026-12-16 确认口径）。

    mode: none / ceil1 / floor1 / ceil10 / floor10 / ceil100 / floor100。
    返回 (target, delta)；none 时 target=round2(total)、delta=0。
    与生产 JS calcRoundingTarget 行为一致（含 1200.00 不跳档、1200.01→1300 边界）。
    """
    total = total or 0
    if not mode or mode == 'none':
        return round2(total), 0.0
    if mode.startswith('ceil'):
        direction, suffix = 'ceil', mode[len('ceil'):]
    elif mode.startswith('floor'):
        direction, suffix = 'floor', mode[len('floor'):]
    else:
        raise ValueError('未知取整方式: %s' % mode)
    if suffix == '1':
        step = 1
    elif suffix == '10':
        step = 10
    elif suffix == '100':
        step = 100
    else:
        raise ValueError('未知取整步长: %s' % mode)
    quotient = total / step
    if direction == 'ceil':
        target = math.ceil(quotient - TOLERANCE) * step
    else:
        target = math.floor(quotient + TOLERANCE) * step
    delta = round2(target - round2(total))
    return float(target), delta


def calculate_consultation_fee(eng_total_wan):
    """前期工作咨询费：分档直线内插，超表沿最后一档外推。"""
    if eng_total_wan <= 0:
        return 0.0
    for tier in CONSULTATION_TIERS:
        if eng_total_wan > tier['min'] and eng_total_wan <= tier['max']:
            ratio = (eng_total_wan - tier['min']) / (tier['max'] - tier['min'])
            return tier['min_fee'] + ratio * (tier['max_fee'] - tier['min_fee'])
    last = CONSULTATION_TIERS[-1]
    ratio = (eng_total_wan - last['min']) / (last['max'] - last['min'])
    return last['min_fee'] + ratio * (last['max_fee'] - last['min_fee'])


def _interpolate_brackets(brackets, value):
    """通用分档内插：小于等于首档按比例，档间直线内插，超表用最后两档外推。"""
    if value <= 0:
        return 0.0
    if value <= brackets[0][0]:
        return value * brackets[0][1] / brackets[0][0]
    if value >= brackets[-1][0]:
        last_x, last_y = brackets[-1]
        prev_x, prev_y = brackets[-2]
        return last_y + (value - last_x) / (last_x - prev_x) * (last_y - prev_y)
    for i in range(len(brackets) - 1):
        x1, y1 = brackets[i]
        x2, y2 = brackets[i + 1]
        if value > x1 and value <= x2:
            return y1 + (value - x1) / (x2 - x1) * (y2 - y1)
    return 0.0


def calculate_design_fee(eng_total_wan):
    """工程设计费：定额内插表（200–100000 万），超表外推。"""
    return _interpolate_brackets(DESIGN_BRACKETS, eng_total_wan)


def calculate_supervision_fee(eng_total_wan):
    """工程监理费：定额内插表（500–600000 万），超表外推。"""
    return _interpolate_brackets(SUPERVISION_BRACKETS, eng_total_wan)


def calculate_management_fee(eng_total_wan):
    """项目建设管理费：分档费率（base 为该档下界累计费用），返回 (base_fee, rate_pct)。

    与生产 JS 逐行一致：<=1000 按 2%；1000–5000 为 20+(x-1000)*1.5%；依此类推，
    超 100000 用 940+(x-100000)*0.4% 延续计算。x=0 时 JS 命中首档返回 (0, 2.0)。
    """
    lower = 0.0
    for cap, rate, base in MANAGEMENT_BRACKETS:
        if cap is None or eng_total_wan <= cap:
            return base + (eng_total_wan - lower) * rate / 100.0, rate
        lower = cap
    return 0.0, 0.0


def calculate_tender_agent_fee(eng_total_wan):
    """招标代理服务费：差额定率累进。"""
    if eng_total_wan <= 0:
        return 0.0
    fee = 0.0
    lower = 0.0
    for cap, rate in TENDER_TIERS:
        if cap is None or eng_total_wan <= cap:
            fee += (eng_total_wan - lower) * rate
            return fee
        fee += (cap - lower) * rate
        lower = cap
    return fee


# ---- 输入校验与记录 ----

def _validate_input(payload):
    """返回 (eng_total_wan, error_code, message)。金额单位必须显式声明。"""
    if payload is None or not isinstance(payload, dict):
        return None, ERROR_PARAM_MISSING, '请求体缺失或不是对象'
    if 'engineering_total' not in payload or payload.get('engineering_total') is None:
        return None, ERROR_PARAM_MISSING, 'engineering_total 必填（缺失转人工，不静默补零）'
    unit = payload.get('engineering_total_unit')
    if not unit:
        return None, ERROR_UNIT_REQUIRED, 'engineering_total_unit 必填（yuan/wan），禁止隐式推断'
    if unit not in ('yuan', 'wan'):
        return None, ERROR_ENUM_UNKNOWN, 'engineering_total_unit 仅支持 yuan/wan'
    try:
        value = float(payload['engineering_total'])
    except (TypeError, ValueError):
        return None, ERROR_VALUE_OUT_OF_RANGE, 'engineering_total 不是有效数值'
    if value < 0:
        return None, ERROR_VALUE_OUT_OF_RANGE, 'engineering_total 不允许负值'
    eng_wan = value / WAN_PER_YUAN if unit == 'yuan' else value
    rounding_mode = payload.get('rounding_mode', 'none')
    if rounding_mode not in ('none', 'ceil1', 'floor1', 'ceil10', 'floor10', 'ceil100', 'floor100'):
        return None, ERROR_ENUM_UNKNOWN, 'rounding_mode 枚举未知: %s' % rounding_mode
    return eng_wan, None, None


def compute_investment(payload):
    """纯计算（不落库）：返回 (result_dict, error_code, message)。"""
    eng_wan, error_code, message = _validate_input(payload)
    if error_code:
        return None, error_code, message
    try:
        mgmt_fee, mgmt_rate = calculate_management_fee(eng_wan)
        raw = {
            'engineering_total_wan': eng_wan,
            'management_fee_wan': mgmt_fee,
            'management_rate_pct': mgmt_rate,
            'design_fee_wan': calculate_design_fee(eng_wan),
            'supervision_fee_wan': calculate_supervision_fee(eng_wan),
            'consultation_fee_wan': calculate_consultation_fee(eng_wan),
            'tender_agent_fee_wan': calculate_tender_agent_fee(eng_wan),
        }
        fees_sum = (
            raw['design_fee_wan'] + raw['supervision_fee_wan']
            + raw['consultation_fee_wan'] + raw['tender_agent_fee_wan']
        )
        raw['other_fees_subtotal_wan'] = fees_sum
        display = {key: round2(val) for key, val in raw.items()}
        # 本服务首期只覆盖"工程建设其他费用"5 项（见 DEC-001 附录A §1 边界）。
        # 取整作用对象为该费用合计；含工程费用/预备费的全口径总投资取整
        # 待服务覆盖完整估算表后在同一机制下开放。
        fees_total_raw = fees_sum + raw['management_fee_wan']
        rounding_mode = payload.get('rounding_mode', 'none') or 'none'
        target, delta = calc_rounding_target(fees_total_raw, rounding_mode)
        display['fees_total_wan'] = target
        display['rounding_delta_wan'] = delta
        return {
            'engine': ENGINE_INVESTMENT,
            'formula_version': FORMULA_VERSION,
            'unit_system': UNIT_SYSTEM,
            'raw_result': raw,
            'display_result': display,
            'rounding_mode': rounding_mode,
        }, None, None
    except Exception as error:  # noqa: BLE001 - 记录后统一转内部错误
        return None, ERROR_CALC_INTERNAL, '计算内部错误: %s' % error


def _formula_version_record():
    from web.calc_models import CalcFormulaVersion
    return CalcFormulaVersion.query.filter_by(
        engine=ENGINE_INVESTMENT, version=FORMULA_VERSION,
    ).order_by(CalcFormulaVersion.id.desc()).first()


def seed_formula_version(force=False):
    """写入投资公式口径版本种子（幂等）。返回是否新写入。"""
    from web.calc_models import CalcFormulaVersion
    if not force and _formula_version_record() is not None:
        return False
    rule = {
        'consultation_tiers': CONSULTATION_TIERS,
        'design_brackets': DESIGN_BRACKETS,
        'management_brackets': [
            {'cap_wan': cap, 'rate_pct': rate, 'base_fee_wan': base}
            for cap, rate, base in MANAGEMENT_BRACKETS
        ],
        'supervision_brackets': SUPERVISION_BRACKETS,
        'tender_tiers': TENDER_TIERS,
        'beyond_table_strategy': 'last_tier_linear_extrapolation',
        'display_rounding': 'round2_half_up',
        'rounding_modes': ['none', 'ceil1', 'floor1', 'ceil10', 'floor10', 'ceil100', 'floor100'],
    }
    version = CalcFormulaVersion(
        engine=ENGINE_INVESTMENT,
        formula_code='investment_standard_fees',
        version=FORMULA_VERSION,
        rule_json=json.dumps(rule, ensure_ascii=False),
        source_type='权威依据文件+用户确认',
        source_ref='2018版河北省其他费定额(Dify知识库:工程定额与技术标准依据);生产页面investment_estimate.html口径一致;DEC-001附录B确认项1(2026-12-16定稿:超表延续内插外推)',
        effective_from=datetime.datetime.utcnow(),
        confirmed_by=None,
        confirmed_at=datetime.datetime.utcnow(),
    )
    db.session.add(version)
    db.session.commit()
    return True


def run_investment_calculation(payload, called_by='service', caller_ref=None,
                               project_id=None, task_id=None, step_id=None,
                               idempotency_key=None):
    """受控计算入口：校验 → 计算 → 落库 → 返回记录字典。"""
    from web.calc_models import CalculationRecord

    if idempotency_key:
        existing = CalculationRecord.query.filter_by(
            engine=ENGINE_INVESTMENT, idempotency_key=idempotency_key,
        ).order_by(CalculationRecord.id.desc()).first()
        if existing is not None:
            return calculation_record_to_dict(existing), True

    result, error_code, message = compute_investment(payload)
    version_row = _formula_version_record()
    record = CalculationRecord(
        project_id=project_id,
        task_id=task_id,
        step_id=step_id,
        engine=ENGINE_INVESTMENT,
        formula_code='investment_standard_fees',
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
    db.session.add(record)
    db.session.commit()
    return calculation_record_to_dict(record), False


def calculation_record_to_dict(record):
    return {
        'id': record.id,
        'project_id': record.project_id,
        'task_id': record.task_id,
        'engine': record.engine,
        'formula_code': record.formula_code,
        'formula_version_id': record.formula_version_id,
        'input_snapshot': json.loads(record.input_snapshot) if record.input_snapshot else None,
        'unit_system': record.unit_system,
        'factor_source_version': record.factor_source_version,
        'raw_result': json.loads(record.raw_result) if record.raw_result else None,
        'display_result': json.loads(record.display_result) if record.display_result else None,
        'status': record.status,
        'error_code': record.error_code,
        'error_message': record.error_message,
        'called_by': record.called_by,
        'caller_ref': record.caller_ref,
        'needs_human_confirm': bool(record.needs_human_confirm),
        'created_at': record.created_at.isoformat() + 'Z' if record.created_at else None,
    }

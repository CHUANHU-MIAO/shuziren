"""R4 对拍工具：直接调用 core/ 三类计算函数，输出结构化结果。

用法：python reconciliation/run_core.py <investment|finance|energy> < samples/xxx.json
不修改任何 core 公式；输入为合成样本。
"""
import json
import os
import sys

# 允许从 reconciliation/ 目录运行时导入 客户系统/core/
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.energy.calculator import calculate_total_energy
from core.finance.calculator import (
    calculate_irr,
    calculate_npv,
    calculate_payback_period,
)
from core.investment.calculator import (
    calculate_bidding_agent_fee,
    calculate_consultation_fee,
    calculate_design_fee,
    calculate_project_management_fee,
    calculate_supervision_fee,
)


def run_investment(samples):
    results = []
    for s in samples:
        eng_wan = s['engineering_total_wan']
        eng_yuan = eng_wan * 10000
        mgmt = calculate_project_management_fee(eng_yuan)
        results.append({
            'sample_id': s['sample_id'],
            # core 金额按元返回，转成万元与生产页面同量纲便于对比
            'project_management_fee_wan': round(mgmt / 10000, 6),
            'project_management_rate_pct': round(mgmt / eng_yuan * 100, 6) if eng_yuan else None,
            'design_fee_wan': round(calculate_design_fee(eng_yuan) / 10000, 6),
            'supervision_fee_wan': round(calculate_supervision_fee(eng_yuan) / 10000, 6),
            'consultation_fee_wan': round(calculate_consultation_fee(eng_yuan) / 10000, 6),
            'bidding_agent_fee_wan': round(calculate_bidding_agent_fee(eng_yuan) / 10000, 6),
        })
    return {'engine': 'investment', 'source': 'core/investment/calculator.py', 'results': results}


def run_finance(samples):
    results = []
    for s in samples:
        flows = s['cash_flows']
        npv = calculate_npv(flows, s['discount_rate'])
        try:
            irr = calculate_irr(flows)
        except (ValueError, ZeroDivisionError, OverflowError):
            irr = None
        payback = calculate_payback_period(flows)
        results.append({
            'sample_id': s['sample_id'],
            'npv': npv,
            # core IRR 返回小数，转百分数与生产同量纲
            'irr_pct': round(irr * 100, 6) if irr is not None else None,
            'payback_years': payback,
        })
    return {'engine': 'finance', 'source': 'core/finance/calculator.py', 'results': results}


def run_energy(samples):
    results = []
    for s in samples:
        items = []
        for r in s['rows']:
            items.append({
                'name': r.get('name', ''),
                'annual_qty': r.get('annual_qty', 0),
                'equivalent_coef': r.get('equivalent_coef', 0),
                'equivalent_coef_val': r.get('equivalent_coef_val', 0),
                'unit_price': r.get('unit_price', 0),
                'include_in_total': r.get('include_in_total', True),
            })
        eq, ev, cost = calculate_total_energy(items)
        results.append({
            'sample_id': s['sample_id'],
            'totalEq': eq,
            'totalEv': ev,
            'totalCost': cost,
        })
    return {'engine': 'energy', 'source': 'core/energy/calculator.py', 'results': results}


def main():
    engine = sys.argv[1]
    samples = json.load(sys.stdin)
    if engine == 'investment':
        out = run_investment(samples)
    elif engine == 'finance':
        out = run_finance(samples)
    elif engine == 'energy':
        out = run_energy(samples)
    else:
        raise SystemExit('未知引擎: ' + engine)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

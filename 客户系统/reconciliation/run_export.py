"""R4 对拍工具：复现后端导出（estimation.py）中的独立重算逻辑。

用法：python reconciliation/run_export.py energy < samples/xxx.json

口径说明（与 estimation.py 导出代码一致，逐行对照）：
- 能耗导出合计：2026-12-16 按 DEC-001 附录B 确认项4定稿修复 estimation.py
  导出缺陷（原 508-510 无条件累加、不按 include_in_total 过滤），现复现
  修复后口径 = 按 include_in_total 过滤（与前端 computeTotals 一致）。
- 投资导出：estimation.py 读取已保存 JSON，仅按行内费用输出，不重新执行费率公式
  （审计 §3.3），因此不存在独立的"导出计算值"，标记为 not_recomputed。
- 财务 export-all：estimation.py 只把前端已计算的 sheets 写入工作簿，不重算
  （审计 §3.3），同样标记为 not_recomputed。
本工具不修改任何生产代码，只复现导出计算口径用于对拍。
"""
import json
import sys


def run_energy(samples):
    results = []
    for s in samples:
        # 复现修复后 estimation.py 导出口径：tce 合计按 include_in_total 过滤（!== false），
        # 年费用合计与前端一致不过滤（工质费用仍计入成本）
        counted = [r for r in s['rows'] if r.get('include_in_total') is not False]
        total_eq = sum(float(r.get('annual_qty', 0)) * float(r.get('equivalent_coef', 0)) for r in counted)
        total_ev = sum(float(r.get('annual_qty', 0)) * float(r.get('equivalent_coef_val', 0)) for r in counted)
        total_cost = sum(float(r.get('annual_qty', 0)) * float(r.get('unit_price', 0)) / 10000 for r in s['rows'])
        results.append({
            'sample_id': s['sample_id'],
            'totalEq': round(total_eq, 2),
            'totalEv': round(total_ev, 2),
            'totalCost': round(total_cost, 2),
        })
    return {
        'engine': 'energy',
        'source': 'estimation.py (导出重算，已按 DEC-001 附录B 确认项4修复include过滤)',
        'results': results,
    }


def not_recomputed(engine, samples):
    return {
        'engine': engine,
        'source': 'estimation.py (读取已保存JSON/前端sheets，不重算)',
        'status': 'not_recomputed',
        'note': '后端导出不重新执行计算公式，无独立导出计算值可与前端/core对比',
        'sample_ids': [s['sample_id'] for s in samples],
    }


def main():
    engine = sys.argv[1]
    samples = json.load(sys.stdin)
    if engine == 'energy':
        out = run_energy(samples)
    else:
        out = not_recomputed(engine, samples)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

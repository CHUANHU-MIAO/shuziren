"""R4 对拍对比器：合并生产JS/core/后端导出三方结果，逐字段算差异并归因。

用法：python reconciliation/compare.py <engine>
读取 reconciliation/results/<eng>_{js,core,export}.json，输出对照表 CSV 到 results/。
不修改任何公式；差异归因按审计《现有专业计算模块调用评估》§5.5 的 D01–D08。
"""
import csv
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(HERE, 'results')

# 容差（审计 §5.6 建议，金额万元 0.01；比率百分点 0.01；年数 0.01）
TOL = {'fee_wan': 0.01, 'rate_pct': 0.01, 'irr_pct': 0.01, 'payback_years': 0.01,
       'npv': 0.01, 'tce': 0.01, 'cost': 0.01}

FIELD_TOL = {
    'project_management_fee_wan': 'fee_wan',
    'project_management_rate_pct': 'rate_pct',
    'design_fee_wan': 'fee_wan',
    'supervision_fee_wan': 'fee_wan',
    'consultation_fee_wan': 'fee_wan',
    'bidding_agent_fee_wan': 'fee_wan',
    'npv': 'npv',
    'irr_pct': 'irr_pct',
    'payback_years': 'payback_years',
    'totalEq': 'tce',
    'totalEv': 'tce',
    'totalCost': 'cost',
}


def load(name):
    p = os.path.join(RESULTS, name)
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def index_by_id(data):
    return {r['sample_id']: r for r in data.get('results', [])}


def num(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def diff(js_v, core_v, tol):
    a, b = num(js_v), num(core_v)
    if a is None or b is None:
        # 一方无值：若两方都无值视为一致；否则为不可比（D08 或 D07）
        if a is None and b is None:
            return 0.0, '一致(均无值)'
        return None, '一方无值'
    d = abs(a - b)
    return d, ('一致' if d <= tol else '差异')


def infer_attribution(engine, field, js_v, core_v, scene):
    """基于审计已识别差异给出归因候选；最终以业务确认为准。"""
    a, b = num(js_v), num(core_v)
    if a is None or b is None:
        return 'D08'
    if engine == 'investment':
        if 'project_management' in field or 'bidding_agent' in field or 'consultation' in field:
            return 'D02'  # 分档累进 vs 全额插值，费率表不同
        if 'design' in field or 'supervision' in field:
            if '超表' in scene or '60000' in scene or '100000' in scene:
                return 'D03'  # 外推 vs 截断
            return 'D02'
        if 'rate' in field:
            return 'D02'
        return 'D02'
    if engine == 'finance':
        if field == 'payback_years':
            return 'D07'  # 已识别回收期差1年，生产口径缺陷候选
        if field == 'irr_pct':
            return 'D01'  # 百分数 vs 小数已换算；残余为算法/边界差异
        return 'D08'
    if engine == 'energy':
        if field in ('totalEq', 'totalEv') and core_v is not None:
            return 'D08'  # 前端按include过滤，core同型，需看导出对比
        return 'D08'
    return 'D08'


def main():
    engine = sys.argv[1]
    js = index_by_id(load(f'{engine[:3]}_js.json'))
    core = index_by_id(load(f'{engine[:3]}_core.json'))
    export = load(f'{engine[:3]}_export.json')
    export_by_id = index_by_id(export)

    fields = {
        'investment': ['project_management_fee_wan', 'project_management_rate_pct',
                       'design_fee_wan', 'supervision_fee_wan', 'consultation_fee_wan',
                       'bidding_agent_fee_wan'],
        'finance': ['npv', 'irr_pct', 'payback_years'],
        'energy': ['totalEq', 'totalEv', 'totalCost'],
    }[engine]

    rows = []
    scenes = {s['sample_id']: s.get('scene', '') for s in load(f'../samples/{engine}.json')}
    for sid, jr in js.items():
        cr = core.get(sid, {})
        er = export_by_id.get(sid, {})
        scene = scenes.get(sid, '')
        for field in fields:
            jv = jr.get(field)
            cv = cr.get(field)
            ev = er.get(field)
            tol = TOL[FIELD_TOL[field]]
            d, verdict = diff(jv, cv, tol)
            # 导出侧差异（仅能耗重算，其它标记 not_recomputed）
            export_verdict = ''
            export_d = ''
            if export.get('status') == 'not_recomputed':
                export_verdict = '导出不重算'
            elif field in er:
                ed, evd = diff(jv, ev, tol)
                export_d = '' if ed is None else round(ed, 6)
                export_verdict = evd
            attr = infer_attribution(engine, field, jv, cv, scene) if verdict == '差异' else ''
            rows.append({
                'sample_id': sid,
                'scene': scene,
                'field': field,
                'prod_js': jv,
                'core': cv,
                'js_core_absdiff': '' if d is None else round(d, 6),
                'tol': tol,
                'verdict': verdict,
                'attribution': attr,
                'backend_export': ev,
                'js_export_absdiff': export_d,
                'export_verdict': export_verdict,
            })

    out_csv = os.path.join(RESULTS, f'{engine[:3]}_compare.csv')
    with open(out_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    n_diff = sum(1 for r in rows if r['verdict'] == '差异')
    print(f'{engine}: 样本{len(js)}组, 对比字段{len(fields)}项, 共{len(rows)}条; JS-core差异 {n_diff} 条')
    print(f'对照表: {out_csv}')
    for r in rows:
        if r['verdict'] == '差异':
            print(f"  {r['sample_id']} {r['field']}: JS={r['prod_js']} core={r['core']} "
                  f"差={r['js_core_absdiff']} 归因={r['attribution']} [{r['scene']}]")


if __name__ == '__main__':
    main()

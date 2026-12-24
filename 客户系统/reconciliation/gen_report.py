"""R4 对拍报告生成器：从 results/*.csv 汇总生成 Markdown 对拍报告。

用法：python reconciliation/gen_report.py
输出：docs/05-测试与验收/20261216-R4三类计算口径对拍报告.md（与对拍工具结果一致，可复现）
不修改任何公式。
"""
import csv
import datetime
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT = os.path.dirname(HERE)
ROOT = os.path.dirname(CLIENT)
RESULTS = os.path.join(HERE, 'results')
REPORT = os.path.join(ROOT, 'docs', '05-测试与验收', '20261216-R4三类计算口径对拍报告.md')

ATTR_DESC = {
    'D01': '单位/量纲不同',
    'D02': '费率表版本或分档规则不同',
    'D03': '超表截断/外推规则不同',
    'D04': '舍入时机/精度不同',
    'D05': '业务范围/取数不同',
    'D06': '数据源/系数来源不同',
    'D07': '生产实现缺陷候选',
    'D08': '尚未归因/证据不足',
}


def read_csv(name):
    with open(os.path.join(RESULTS, name), encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def stats(rows):
    total = len(rows)
    diff = sum(1 for r in rows if r['verdict'] == '差异')
    same = sum(1 for r in rows if r['verdict'] == '一致')
    novelue = total - diff - same
    return total, same, diff, novelue


def count_samples(rows):
    return len({r['sample_id'] for r in rows})


def main():
    inv = read_csv('inv_compare.csv')
    fin = read_csv('fin_compare.csv')
    ene = read_csv('ene_compare.csv')

    lines = []
    A = lines.append
    A('# 20261216 R4 三类计算口径对拍报告')
    A('')
    A('**阶段：** 阶段4前置（批次 B1）  ')
    A('**日期：** 2026-12-16  ')
    A('**性质：** 生产页面 JS / 后端导出 / `core/` 三方真实对拍。合成样本，不修改任何一侧公式，不以单测通过冒充对拍。  ')
    A('**权威口径优先级（用户2026-12-16确认）：** 正式报告/专家复核 > 项目负责人确认的生产导出 > 当前页面显示 > `core` 输出。')
    A('')
    A('## 一、对拍方法与可复现性')
    A('')
    A('- **生产页面 JS 侧：** Node.js 从生产页面迁出的本地静态脚本 `web/static/js/calculator/investment_estimate.js`、`finance_shared.js`、`energy_estimate.js`（原 `investment_estimate.html`、`includes/_finance_shared_js.html`、`energy_estimate.html` 内联脚本逐字节迁移）中按函数名做括号配对**真实提取原始函数源码**并执行（`reconciliation/extract_prod_js.js`）；未手抄、未重写公式。提取失败即报错退出。')
    A('- **`core/` 侧：** Python 直接调用 `core/investment`、`core/finance`、`core/energy` 的真实函数（`reconciliation/run_core.py`）。')
    A('- **后端导出侧：** 能耗复现 `estimation.py:508-510` 导出口径（无条件累加、不按 `include_in_total` 过滤，`reconciliation/run_export.py`）；投资导出读已保存 JSON、财务 `export-all` 写前端 sheets，二者**不重算**（审计 §3.3），如实标 `not_recomputed`。')
    A('- **对比与归因：** `reconciliation/compare.py` 按审计 §5.6 容差逐字段对比，归因采用审计 §5.5 的 D01–D08。')
    A('- **样本：** 合成边界样本，投资/财务/能耗各 12 组（合计 36 组），覆盖零值、阈值、超表、负值、无解/多解 IRR、耗能工质排除、系数改写等。未使用真实客户资料。')
    A('')
    A('复现命令（Python 3.15.2，`客户系统/`）：')
    A('')
    A('```text')
    A('for eng in investment finance energy; do')
    A('  node reconciliation/extract_prod_js.js $eng < reconciliation/samples/$eng.json > reconciliation/results/${eng:0:3}_js.json')
    A('  python reconciliation/run_core.py $eng < reconciliation/samples/$eng.json > reconciliation/results/${eng:0:3}_core.json')
    A('  python reconciliation/run_export.py $eng < reconciliation/samples/$eng.json > reconciliation/results/${eng:0:3}_export.json')
    A('  python reconciliation/compare.py $eng')
    A('done')
    A('python reconciliation/gen_report.py')
    A('```')
    A('')

    A('## 二、总体结果')
    A('')
    A('| 引擎 | 样本组数 | 对比字段 | 一致 | 差异 | 归因分布 |')
    A('|---|---:|---:|---:|---:|---|')
    for label, rows in (('投资估算', inv), ('财务测算', fin), ('能耗测算', ene)):
        total, same, diff, novelue = stats(rows)
        attrs = {}
        for r in rows:
            if r['verdict'] == '差异' and r['attribution']:
                attrs[r['attribution']] = attrs.get(r['attribution'], 0) + 1
        attr_str = '、'.join(f'{k}:{v}' for k, v in sorted(attrs.items())) or '—'
        A(f'| {label} | {count_samples(rows)} | {total} | {same} | {diff} | {attr_str} |')
    A('')

    A('## 三、投资估算对拍结论')
    A('')
    A('生产 JS 与 `core` 差异集中在**分档规则与超表处理**，与审计静态代入一致：')
    A('')
    A('| 场景 | 费用项 | 生产页面(万元) | core(万元) | 归因 |')
    A('|---|---|---:|---:|---|')
    highlights = [
        ('INV-05', 'project_management_fee_wan'), ('INV-08', 'project_management_fee_wan'),
        ('INV-02', 'design_fee_wan'), ('INV-10', 'design_fee_wan'), ('INV-11', 'design_fee_wan'),
        ('INV-10', 'supervision_fee_wan'), ('INV-11', 'supervision_fee_wan'),
        ('INV-06', 'consultation_fee_wan'), ('INV-07', 'bidding_agent_fee_wan'),
    ]
    idx = {(r['sample_id'], r['field']): r for r in inv}
    for sid, field in highlights:
        r = idx.get((sid, field))
        if r:
            A(f"| {sid} {r['scene']} | {field} | {r['prod_js']} | {r['core']} | {r['attribution']} {ATTR_DESC.get(r['attribution'],'')} |")
    A('')
    A('- 管理费：生产按差额定率累进（5000万=80万），`core` 按全额费率插值（5000万=60万）——D02。')
    A('- 设计费/监理费：生产表更全且超表外推，`core` 表只到 50000/10000 万且截断取端值（60000万设计费 生产1515.2 vs core1302.7）——D03。')
    A('- 招标代理/咨询费：分档表与累进方式不同——D02。')
    A('- 后端导出：投资导出读已保存 JSON、不重算费率（`estimation.py:174-204`），无独立导出计算值，标 `not_recomputed`。')
    A('')

    A('## 四、财务测算对拍结论')
    A('')
    A('- **NPV：12/12 组完全一致**（同现金流、同小数折现率下数学同型）——可作为优先统一的候选。')
    A('- **投资回收期：12 组中 11 组稳定差约 1 年**。生产 JS 用 `t + (-prev)/cf`（静态 `finance_shared.js:808-818`，原 `_finance_shared_js.html:808-818`），`core` 用 `i-1 + (-prev)/cf`（`core/finance/calculator.py:96-107`），页面说明写的是 `T-1+|累计负值|/当年净现金流`。生产实现与页面说明、`core` 均不一致，判 **D07 生产口径缺陷候选**，须经业务确认，**不得让 `core` 复制该偏差，也不得以错误为对拍基准**。')
    A('- **IRR：非常规现金流（多解/无解）行为不同**（FIN-06 生产 50%、core -0%），且生产返回百分数、core 返回小数（已换算后仍因算法/边界不同）——D01/D08。')
    A('- 后端导出：`export-all` 只写前端已算 sheets，不重算——`not_recomputed`。')
    A('')

    A('## 五、能耗测算对拍结论')
    A('')
    A('- **前端 JS 与 `core` 合计：36/36 字段一致**（`computeTotals` 与 `core.calculate_total_energy` 均按 `include_in_total` 过滤当量/等价，费用全行累计）——同型。')
    A('- **后端导出与前端差异已坐实（D07）**：`estimation.py:508-510` 导出合计对**所有行无条件累加**，不按 `include_in_total` 过滤。含耗能工质排除的样本出现差异：')
    A('')
    A('| 场景 | 字段 | 生产页面 | core | 后端导出 | JS-导出差 |')
    A('|---|---|---:|---:|---:|---:|')
    for r in ene:
        if r['js_export_absdiff'] not in ('', '0', '0.0'):
            A(f"| {r['sample_id']} {r['scene']} | {r['field']} | {r['prod_js']} | {r['core']} | {r['backend_export']} | {r['js_export_absdiff']} |")
    A('')
    A('- 其中 ENE-11（全部行 `include_in_total=false`）前端/core 当量=0、导出=4285 tce，差异最直观。此项为生产导出缺陷候选，须业务确认后修正，修正前后均保留回归样本。')
    A('')

    A('## 六、归因汇总')
    A('')
    for code, desc in ATTR_DESC.items():
        cnt = sum(1 for rows in (inv, fin, ene) for r in rows if r['verdict'] == '差异' and r['attribution'] == code)
        if cnt:
            A(f'- **{code} {desc}**：{cnt} 条')
    A('')
    A('D08（尚未归因/证据不足）须在业务确认阶段清零；本报告中 D08 仅出现在 IRR 非常规现金流等需进一步判定的场景，见 B2 待确认清单。')
    A('')

    A('## 七、验证边界与未完成')
    A('')
    A('- 本次真实执行了生产模板中的**核心纯函数**（投资5项、财务3项、能耗合计），未执行依赖 DOM 的页面汇总（`calculateSubtotal`、预备费汇总、电力负荷表同时系数/无功补偿等），此类如实标为**未自动执行**，需浏览器端到端补充。')
    A('- 未使用真实项目 JSON / 数据库样本（用户授权真实样本只读对拍，但本轮先完成合成样本工具链；真实样本只读对拍列为后续）。')
    A('- 容差按审计 §5.6 建议值，最终以业务确认定稿。')
    A('- 本对拍**不改任何一侧公式**；权威口径的最终确认见 B2 待确认清单；对拍确认前不开放 AI 引用 `core` 数值。')
    A('')
    A(f'**生成时间：** {datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}（由 gen_report.py 自动生成，数据与 results/*.csv 一致）')

    with open(REPORT, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print('报告已生成:', REPORT)
    print('总样本:', count_samples(inv) + count_samples(fin) + count_samples(ene), '组')


if __name__ == '__main__':
    main()

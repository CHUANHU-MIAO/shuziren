/**
 * R4 对拍工具：从生产 HTML 模板中「真实提取」核心计算函数源码并执行。
 *
 * 原则：不复制/重写生产公式。按函数名从生产模板中做括号配对提取原始函数体，
 *      在 Node 沙箱中执行，输入合成样本，输出结构化结果供对拍使用。
 *      若提取失败（模板结构变化），报错退出，不静默用替代实现。
 *
 * 用法：node extract_prod_js.js <investment|finance|energy> < samples/xxx.json
 * 输出：JSON 到 stdout（与 core / 后端导出对照）。
 */

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..');
const TPL = path.join(ROOT, 'web', 'templates');
const CALC_JS = path.join(ROOT, 'web', 'static', 'js', 'calculator');

/** 从源码中按函数名提取完整函数声明（大括号配对，忽略字符串/注释中的括号）。 */
function extractFunction(src, name) {
  const re = new RegExp('function\\s+' + name + '\\s*\\(');
  const m = re.exec(src);
  if (!m) throw new Error('找不到函数: ' + name);
  let i = src.indexOf('{', m.index);
  if (i < 0) throw new Error('函数无函数体: ' + name);
  let depth = 0, inStr = null, inLine = false, inBlock = false, esc = false;
  for (; i < src.length; i++) {
    const c = src[i], n = src[i + 1];
    if (inLine) { if (c === '\n') inLine = false; continue; }
    if (inBlock) { if (c === '*' && n === '/') { inBlock = false; i++; } continue; }
    if (inStr) {
      if (esc) { esc = false; continue; }
      if (c === '\\') { esc = true; continue; }
      if (c === inStr) inStr = null;
      continue;
    }
    if (c === '/' && n === '/') { inLine = true; i++; continue; }
    if (c === '/' && n === '*') { inBlock = true; i++; continue; }
    if (c === '"' || c === "'" || c === '`') { inStr = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) { i++; break; } }
  }
  return src.slice(m.index, i);
}

function loadSrc(rel) {
  const p = path.join(TPL, rel);
  if (!fs.existsSync(p)) throw new Error('模板不存在: ' + p);
  return fs.readFileSync(p, 'utf8');
}

function loadStaticJs(name) {
  const p = path.join(CALC_JS, name);
  if (!fs.existsSync(p)) throw new Error('静态脚本不存在: ' + p);
  return fs.readFileSync(p, 'utf8');
}

function makeContext(extra) {
  const sandbox = Object.assign({
    Math, JSON, parseFloat, parseInt, isNaN, console,
    round2: function (n) { return Math.round(n * 100) / 100; },
  }, extra || {});
  vm.createContext(sandbox);
  return sandbox;
}

function runExtracted(specs, ctx) {
  const parts = specs.map(function (s) { return extractFunction(s.src, s.name); });
  const code = parts.join('\n;\n') + '\n;\n' + specs.build;
  vm.runInContext(code, ctx, { timeout: 5000 });
  return ctx;
}

function main() {
  const engine = process.argv[2];
  let input = '';
  process.stdin.on('data', function (d) { input += d; });
  process.stdin.on('end', function () {
    try {
      const samples = JSON.parse(input);
      let out;
      if (engine === 'investment') out = runInvestment(samples);
      else if (engine === 'finance') out = runFinance(samples);
      else if (engine === 'energy') out = runEnergy(samples);
      else throw new Error('未知引擎: ' + engine);
      process.stdout.write(JSON.stringify(out, null, 2));
    } catch (e) {
      process.stderr.write('EXTRACT_OR_RUN_ERROR: ' + e.message + '\n');
      process.exit(2);
    }
  });
}

function runInvestment(samples) {
  const src = loadStaticJs('investment_estimate.js');
  const names = [
    'calculateProjectManagementFee', 'calculateDesignFee',
    'calculateSupervisionFee', 'calculateConsultationFee',
    'calculateTenderAgentFee',
  ];
  const specs = names.map(function (n) { return { src, name: n }; });
  const build = `
    results = samples.map(function (s) {
      var eng = s.engineering_total_wan;
      return {
        sample_id: s.sample_id,
        engineering_total_wan: eng,
        project_management_fee_wan: extractResult(calculateProjectManagementFee(eng), 'baseFee'),
        project_management_rate_pct: extractRate(calculateProjectManagementFee(eng), 'rate'),
        design_fee_wan: calculateDesignFee(eng),
        supervision_fee_wan: calculateSupervisionFee(eng),
        consultation_fee_wan: calculateConsultationFee(eng),
        bidding_agent_fee_wan: calculateTenderAgentFee(eng)
      };
    });
  `;
  specs.build = build;
  const ctx = makeContext({
    samples,
    extractResult: function (r, key) { return (r && typeof r === 'object') ? r[key] : r; },
    extractRate: function (r, key) { return (r && typeof r === 'object') ? r[key] : null; },
  });
  runExtracted(specs, ctx);
  return { engine: 'investment', source: 'investment_estimate.html → js/calculator/investment_estimate.js (真实提取)', results: ctx.results };
}

function runFinance(samples) {
  const src = loadStaticJs('finance_shared.js');
  const names = ['calcNPV', 'cashFlowSignChanges', 'calcIRR', 'calcPaybackPeriod'];
  const specs = names.map(function (n) { return { src, name: n }; });
  specs.build = `
    results = samples.map(function (s) {
      return {
        sample_id: s.sample_id,
        npv: calcNPV(s.discount_rate, s.cash_flows),
        irr_pct: calcIRR(s.cash_flows),
        payback_years: calcPaybackPeriod(s.cash_flows)
      };
    });
  `;
  const ctx = makeContext({ samples });
  runExtracted(specs, ctx);
  return { engine: 'finance', source: 'includes/_finance_shared_js.html → js/calculator/finance_shared.js (真实提取)', results: ctx.results };
}

function runEnergy(samples) {
  const src = loadStaticJs('energy_estimate.js');
  // computeTotals 依赖全局 energyRows，提取后注入每行数据执行
  const specs = [{ src, name: 'computeTotals' }];
  specs.build = `
    results = samples.map(function (s) {
      energyRows = s.rows;
      var t = computeTotals();
      return {
        sample_id: s.sample_id,
        totalEq: t.totalEq,
        totalEv: t.totalEv,
        totalCost: t.totalCost
      };
    });
  `;
  const ctx = makeContext({ samples, energyRows: [] });
  runExtracted(specs, ctx);
  return { engine: 'energy', source: 'energy_estimate.html → js/calculator/energy_estimate.js (真实提取)', results: ctx.results };
}

main();

/**
 * 投资估算总投资取整函数验证（从生产模板真实提取函数源码执行）。
 * 用法：node reconciliation/test_rounding.js
 * 不修改任何生产代码；验证 calcRoundingTarget 的整数/整十/整百与幂等边界。
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const src = fs.readFileSync(
  path.resolve(__dirname, '..', 'web', 'templates', 'investment_estimate.html'), 'utf8'
);

function extract(name) {
  const m = new RegExp('function\\s+' + name + '\\s*\\(').exec(src);
  if (!m) throw new Error('找不到函数: ' + name);
  let i = src.indexOf('{', m.index), d = 0;
  for (; i < src.length; i++) {
    if (src[i] === '{') d++;
    else if (src[i] === '}') { d--; if (d === 0) { i++; break; } }
  }
  return src.slice(m.index, i);
}

const ctx = { Math, round2: (n) => Math.round((n || 0) * 100) / 100 };
vm.createContext(ctx);
vm.runInContext(extract('calcRoundingTarget'), ctx);
const f = ctx.calcRoundingTarget;

const cases = [
  [1234.56, 'none', 1234.56, 0],
  [1234.56, 'ceil1', 1235, 0.44],
  [1234.56, 'floor1', 1234, -0.56],
  [1234.56, 'ceil10', 1240, 5.44],
  [1234.56, 'floor10', 1230, -4.56],
  [1234.56, 'ceil100', 1300, 65.44],
  [1234.56, 'floor100', 1200, -34.56],
  [1200.00, 'ceil100', 1200, 0],       // 整数边界：向上不跳档
  [1200.01, 'ceil100', 1300, 99.99],   // 微小超出即跳档
  [0, 'floor10', 0, 0],
];

let pass = 0, fail = 0;
for (const [input, mode, expTarget, expDelta] of cases) {
  const r = f(input, mode);
  const ok = r.target === expTarget && Math.abs(r.delta - expDelta) < 0.001;
  if (ok) pass++; else { fail++; console.log(`FAIL ${input} ${mode}: got target=${r.target} delta=${r.delta}, expected ${expTarget}/${expDelta}`); }
}
console.log(`取整函数验证: ${pass} 通过, ${fail} 失败`);

// 页面结构检查：取整下拉与两个关键函数存在
const checks = [
  ['取整下拉', /id="roundingMode"/],
  ['取整函数', /function calcRoundingTarget/],
  ['市场化调节行查找', /function findMarketAdjustRow/],
  ['change监听', /roundingModeEl\.addEventListener\('change'/],
];
for (const [label, re] of checks) {
  const ok = re.test(src);
  console.log((ok ? 'OK   ' : 'FAIL ') + label);
  if (!ok) fail++;
}
process.exit(fail === 0 ? 0 : 1);

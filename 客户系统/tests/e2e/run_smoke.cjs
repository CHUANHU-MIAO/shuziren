'use strict';

/**
 * 仓库内离线 E2E 冒烟（dev-only）。
 *
 * - 仅访问 E2E_BASE_URL（默认 http://127.0.0.1:8899），拒绝非本机回环地址；
 * - 每个 BrowserContext 安装 route('**\/*')，只放行本机 origin 与 data:/blob:，
 *   其他请求记录到 externalAttempts 并 abort（阻断外网/外部字体/跟踪脚本）；
 * - 使用 playwright-core + 系统 Edge/Chrome（不下载 Playwright 浏览器）；
 * - 所有合成账号/口令仅用于本地隔离种子（tests/e2e/seed_demo.py）。
 */

const { chromium } = require('playwright-core');
const fs = require('fs');
const os = require('os');
const path = require('path');

const SYNTHETIC_PASSWORD = 'QaDemo-20261223!';
const DEFAULT_BASE_URL = 'http://127.0.0.1:8899';
const HOME_CHARTS = ['monthChart', 'areaChart', 'engChart'];
const OPS_CHARTS = ['revenueChart', 'expenseChart', 'profitChart'];
const CALC_PAGES = [
  { key: 'investment', url: '/project/1/investment', label: '投资估算', expectClass: 'calc-invest' },
  { key: 'finance-normal', url: '/project/1/finance/normal', label: '财务测算（一般项目）', expectClass: 'calc-finance' },
  { key: 'energy', url: '/project/1/energy', label: '能耗估算', expectClass: 'calc-energy' },
];
// 项目 1 合成操作日志约定（与 tests/e2e/seed_demo.py 的常量保持一致）：
// 种子在既有 1 条日志之外追加 E2E-Log-001..105，项目 1 共 106 条；页面仅显示最近 100 条。
const PROJECT1_LOG_TOTAL = 106;
const PROJECT1_LOG_RENDER_LIMIT = 100;
const PROJECT1_LOG_CAP_NOTE = '共 106 条操作记录，仅显示最近 100 条。';
const PROJECT1_LOG_NEWEST = 'E2E-Log-105';
const PROJECT1_LOG_OLDEST_RECENT = 'E2E-Log-006';
const PROJECT1_LOG_FIRST_TRUNCATED = 'E2E-Log-005';
const PROJECT1_LOG_EARLIEST = 'E2E-Log-001';

function normalizeBaseUrl(raw) {
  let parsed;
  try {
    parsed = new URL(raw);
  } catch (err) {
    throw new Error('E2E_BASE_URL 不是合法 URL：' + raw);
  }
  const host = parsed.hostname;
  const loopback = host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '[::1]';
  if (parsed.protocol !== 'http:' || !loopback) {
    throw new Error('离线 E2E 只允许本机回环 http 地址（127.0.0.1/localhost/::1），拒绝：' + raw);
  }
  if (parsed.username || parsed.password) {
    throw new Error('E2E_BASE_URL 不允许携带用户名/密码。');
  }
  if (parsed.pathname !== '/' && parsed.pathname !== '') {
    throw new Error('E2E_BASE_URL 只接受 origin（不要带路径）：' + raw);
  }
  return parsed.origin;
}

const BASE_URL = normalizeBaseUrl(process.env.E2E_BASE_URL || DEFAULT_BASE_URL);
const BASE_ORIGIN = new URL(BASE_URL).origin;
const SHOTS_DIR = process.env.E2E_SHOTS_DIR
  ? path.resolve(process.env.E2E_SHOTS_DIR)
  : path.join(__dirname, '.runtime', 'shots');

const startedAt = Date.now();
let passed = 0;
let failed = 0;
const failures = [];

function brief(value) {
  if (value === undefined) return '';
  let text;
  try {
    text = typeof value === 'string' ? value : JSON.stringify(value);
  } catch (err) {
    text = String(value);
  }
  text = String(text).replace(/\s+/g, ' ').trim();
  return text.length > 420 ? text.slice(0, 420) + '…' : text;
}

function check(name, cond, detail) {
  if (cond) {
    passed += 1;
    console.log('PASS  ' + name);
    return true;
  }
  failed += 1;
  const info = detail === undefined ? '' : '  :: ' + brief(detail);
  failures.push({ name, detail: info });
  console.log('FAIL  ' + name + info);
  return false;
}

function isAllowedUrl(rawUrl) {
  if (typeof rawUrl !== 'string') return false;
  if (rawUrl.startsWith('data:') || rawUrl.startsWith('blob:')) return true;
  try {
    return new URL(rawUrl).origin === BASE_ORIGIN;
  } catch (err) {
    return false;
  }
}

function isLocalUrl(rawUrl) {
  try {
    return new URL(rawUrl).origin === BASE_ORIGIN;
  } catch (err) {
    return false;
  }
}

function findBrowserExecutable() {
  if (process.env.E2E_BROWSER_PATH) {
    const configured = process.env.E2E_BROWSER_PATH;
    if (!fs.existsSync(configured)) {
      throw new Error('E2E_BROWSER_PATH 指向的浏览器不存在：' + configured);
    }
    return configured;
  }
  const candidates = [];
  if (process.platform === 'win32') {
    const bases = [
      process.env.ProgramFiles,
      process.env['ProgramFiles(x86)'],
      process.env.LOCALAPPDATA,
    ].filter(Boolean);
    for (const base of bases) {
      candidates.push(path.join(base, 'Microsoft', 'Edge', 'Application', 'msedge.exe'));
      candidates.push(path.join(base, 'Google', 'Chrome', 'Application', 'chrome.exe'));
    }
  } else if (process.platform === 'darwin') {
    candidates.push('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge');
    candidates.push('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');
    candidates.push('/Applications/Chromium.app/Contents/MacOS/Chromium');
  } else {
    const names = [
      'microsoft-edge', 'microsoft-edge-stable',
      'google-chrome', 'google-chrome-stable',
      'chromium', 'chromium-browser',
    ];
    for (const dir of ['/usr/bin', '/usr/local/bin', '/snap/bin']) {
      for (const name of names) candidates.push(path.join(dir, name));
    }
  }
  for (const candidate of candidates) {
    if (candidate && fs.existsSync(candidate)) return candidate;
  }
  throw new Error('未找到系统 Edge/Chrome；请设置 E2E_BROWSER_PATH 指向浏览器可执行文件。');
}

const pageErrors = [];
const consoleErrors = [];
const externalAttempts = [];
const failedLocal = [];
const badResponses = [];
let lastPage = null;
let errorShotSeq = 0;

async function shot(page, name) {
  try {
    fs.mkdirSync(SHOTS_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOTS_DIR, name + '.png'), fullPage: true });
  } catch (err) {
    // 截图仅用于诊断，失败不影响断言结果。
  }
}

async function newPage(browser, viewport) {
  const context = await browser.newContext({ viewport, locale: 'zh-CN' });
  await context.route('**/*', async (route) => {
    const url = route.request().url();
    if (isAllowedUrl(url)) {
      await route.continue();
      return;
    }
    if (externalAttempts.length < 200) externalAttempts.push(url.slice(0, 400));
    else externalAttempts.push('…');
    await route.abort();
  });
  const page = await context.newPage();
  lastPage = page;
  page.on('pageerror', (err) => {
    pageErrors.push('pageerror: ' + String((err && err.stack) || err).slice(0, 600));
  });
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      const loc = msg.location();
      consoleErrors.push(
        (msg.text() + (loc && loc.url ? ' @ ' + loc.url : '')).slice(0, 500)
      );
    }
  });
  page.on('dialog', async (dialog) => {
    pageErrors.push('unexpected-native-dialog: ' + dialog.type() + ' :: ' + dialog.message().slice(0, 200));
    try { await dialog.dismiss(); } catch (err) { /* 忽略 */ }
  });
  page.on('requestfailed', (request) => {
    const url = request.url();
    if (!isLocalUrl(url)) return;
    const failure = request.failure();
    const text = failure ? failure.errorText : 'unknown';
    if (failedLocal.length < 100) failedLocal.push(request.method() + ' ' + url + ' :: ' + text);
  });
  page.on('response', (response) => {
    if (response.status() >= 400 && isLocalUrl(response.url())) {
      if (badResponses.length < 100) badResponses.push(response.status() + ' ' + response.url());
    }
  });
  return { context, page };
}

async function gotoPage(page, urlPath) {
  await page.goto(BASE_URL + urlPath, { waitUntil: 'load', timeout: 30000 });
}

async function login(page, username, password) {
  await gotoPage(page, '/auth/login');
  await page.fill('#username', username);
  await page.fill('#password', password);
  await Promise.all([
    page.waitForNavigation({ waitUntil: 'load', timeout: 30000 }),
    page.click('button[type="submit"]'),
  ]);
  return page.evaluate(() => location.pathname);
}

async function waitUntil(page, fn, arg, timeout) {
  try {
    await page.waitForFunction(fn, arg, { timeout: timeout || 15000 });
    return true;
  } catch (err) {
    return false;
  }
}

async function overflowX(page) {
  return page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
}

async function waitForCharts(page, chartIds) {
  return waitUntil(page, (ids) => ids.every((id) => {
    const host = document.getElementById(id);
    const canvas = host ? host.querySelector('canvas') : null;
    return !!(host && canvas && canvas.width > 0 && canvas.height > 0);
  }), chartIds, 15000);
}

async function chartReport(page, chartIds) {
  return page.evaluate((ids) => ids.map((id) => {
    const host = document.getElementById(id);
    const canvas = host ? host.querySelector('canvas') : null;
    const style = host ? getComputedStyle(host) : null;
    return {
      id,
      hostExists: !!host,
      hostHidden: host ? !!host.hidden : null,
      hostDisplay: style ? style.display : null,
      hasCanvas: !!canvas,
      width: canvas ? canvas.width : 0,
      height: canvas ? canvas.height : 0,
    };
  }), chartIds);
}

async function runSafe(label, fn) {
  try {
    await fn();
  } catch (err) {
    const message = String((err && err.stack) || err).slice(0, 700);
    check(label + ' 执行未抛异常', false, message);
    if (lastPage) {
      errorShotSeq += 1;
      await shot(lastPage, 'error-' + errorShotSeq);
    }
  }
}

async function runScenarios(browser) {
  const admin = await newPage(browser, { width: 1440, height: 1000 });

  // ---------- 1. admin 登录与 /home 经营总览 ----------
  await runSafe('1 经营总览', async () => {
    const page = admin.page;
    const landing = await login(page, 'qa_admin', SYNTHETIC_PASSWORD);
    check('1.1 admin 登录后落在 /home', landing === '/home', landing);
    const h1 = await page.evaluate(() => {
      const el = document.querySelector('h1');
      return el ? el.textContent.replace(/\s+/g, ' ').trim() : '';
    });
    check('1.2 经营总览 h1 正确', h1 === '经营总览', h1);
    const statCount = await page.evaluate(() => document.querySelectorAll('.hd-stat').length);
    check('1.3 经营总览 4 个统计卡', statCount === 4, statCount);
    const chartsReady = await waitForCharts(page, HOME_CHARTS);
    const charts = await chartReport(page, HOME_CHARTS);
    check(
      '1.4 三张图表 canvas 均有像素尺寸（1440）',
      chartsReady && charts.every((c) => c.hasCanvas && c.width > 0 && c.height > 0),
      charts
    );
    const overflow1440 = await overflowX(page);
    check('1.5 经营总览 1440 无整页横向溢出', overflow1440 <= 0, overflow1440);
    await shot(page, 'home-1440');

    await page.fill('#searchKeyword', '不存在的项目xyz');
    const searchNonePromise = page
      .waitForResponse((r) => r.url().includes('/api/projects/search') && r.request().method() === 'GET', { timeout: 15000 })
      .catch(() => null);
    await page.click('#searchBtn');
    const searchNoneResp = await searchNonePromise;
    await waitUntil(page, () => {
      const rows = document.querySelectorAll('#projectTbody tr');
      const empty = document.getElementById('homeEmptySearch');
      if (!empty) return false;
      const style = getComputedStyle(empty);
      return rows.length === 0 && !empty.hidden && style.display !== 'none' && empty.getBoundingClientRect().height > 0;
    }, null, 10000);
    const noneState = await page.evaluate(() => {
      const empty = document.getElementById('homeEmptySearch');
      const style = empty ? getComputedStyle(empty) : null;
      return {
        rows: document.querySelectorAll('#projectTbody tr').length,
        emptyVisible: !!(empty && !empty.hidden && style.display !== 'none' && style.visibility !== 'hidden' && empty.getBoundingClientRect().height > 0),
        emptyText: empty ? empty.textContent.replace(/\s+/g, ' ').trim().slice(0, 100) : '',
      };
    });
    check(
      '1.6 搜索不存在词后 0 行',
      searchNoneResp !== null && noneState.rows === 0,
      { responseStatus: searchNoneResp ? searchNoneResp.status() : null, rows: noneState.rows }
    );
    check('1.7 搜索不存在词后 #homeEmptySearch 可见', noneState.emptyVisible, noneState);

    const searchResetPromise = page
      .waitForResponse((r) => r.url().includes('/api/projects/search') && r.request().method() === 'GET', { timeout: 15000 })
      .catch(() => null);
    await page.click('#resetBtn');
    const searchResetResp = await searchResetPromise;
    await waitUntil(page, () => document.querySelectorAll('#projectTbody tr').length === 1, null, 10000);
    const resetState = await page.evaluate(() => ({
      rows: document.querySelectorAll('#projectTbody tr').length,
      keyword: document.getElementById('searchKeyword') ? document.getElementById('searchKeyword').value : null,
      pathname: location.pathname,
    }));
    check(
      '1.8 点击重置后恢复 1 行',
      searchResetResp !== null && resetState.rows === 1,
      { responseStatus: searchResetResp ? searchResetResp.status() : null, ...resetState }
    );

    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload({ waitUntil: 'load', timeout: 30000 });
    await waitForCharts(page, HOME_CHARTS);
    const mobile = await page.evaluate(() => ({
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    const mobileCharts = await chartReport(page, HOME_CHARTS);
    check('1.9 经营总览 390 重载后无整页横向溢出', mobile.overflowX <= 0, mobile);
    check(
      '1.10 经营总览 390 三张图表 canvas 仍有像素尺寸',
      mobileCharts.every((c) => c.hasCanvas && c.width > 0 && c.height > 0),
      mobileCharts
    );
    await shot(page, 'home-390');
  });

  // ---------- 2. admin /admin/projects 项目管理 ----------
  await runSafe('2 项目管理', async () => {
    const page = admin.page;
    await page.setViewportSize({ width: 1440, height: 1000 });
    await gotoPage(page, '/admin/projects');
    await waitUntil(page, () => document.querySelectorAll('tr[data-project-row]').length >= 1, null, 10000);
    const h1 = await page.evaluate(() => {
      const el = document.querySelector('h1');
      return el ? el.textContent.replace(/\s+/g, ' ').trim() : '';
    });
    check('2.1 项目管理 h1 正确', h1 === '项目管理', h1);
    const initialRows = await page.evaluate(() => document.querySelectorAll('tr[data-project-row]').length);
    check('2.2 项目列表至少 1 行 tr[data-project-row]', initialRows >= 1, initialRows);

    await page.fill('#adminKeyword', '不存在项目xyz');
    const searchPromise = page
      .waitForResponse((r) => r.url().includes('/api/projects/search') && r.request().method() === 'GET', { timeout: 15000 })
      .catch(() => null);
    await page.click('#adminSearchBtn');
    const searchResp = await searchPromise;
    await waitUntil(page, () => {
      const rows = document.querySelectorAll('tr[data-project-row]').length;
      const empty = document.getElementById('admEmptyState');
      if (!empty) return false;
      const style = getComputedStyle(empty);
      return rows === 0 && !empty.hidden && style.display !== 'none' && empty.getBoundingClientRect().height > 0;
    }, null, 10000);
    const noneState = await page.evaluate(() => {
      const empty = document.getElementById('admEmptyState');
      const style = empty ? getComputedStyle(empty) : null;
      return {
        rows: document.querySelectorAll('tr[data-project-row]').length,
        visible: !!(empty && !empty.hidden && style.display !== 'none' && style.visibility !== 'hidden' && empty.getBoundingClientRect().height > 0),
        text: empty ? empty.textContent.replace(/\s+/g, ' ').trim().slice(0, 120) : '',
      };
    });
    check(
      '2.3 搜索不存在词后 0 行',
      searchResp !== null && noneState.rows === 0,
      { responseStatus: searchResp ? searchResp.status() : null, rows: noneState.rows }
    );
    check('2.4 搜索不存在词后 #admEmptyState 可见', noneState.visible, noneState);

    // 当前实现：模板中 #adminResetBtn 是真实 <a href="/admin/projects">（无 JS 时可直接导航），
    // 正常点击由 admin_projects.js preventDefault 后调用搜索 API 并用 pushState 回退同一 URL。
    const resetPromise = page
      .waitForResponse((r) => r.url().includes('/api/projects/search') && r.request().method() === 'GET', { timeout: 15000 })
      .catch(() => null);
    await page.click('#adminResetBtn');
    const resetResp = await resetPromise;
    await waitUntil(page, () => location.pathname === '/admin/projects' && location.search === ''
      && document.querySelectorAll('tr[data-project-row]').length === 1, null, 10000);
    const resetState = await page.evaluate(() => ({
      resetTag: document.getElementById('adminResetBtn') ? document.getElementById('adminResetBtn').tagName : null,
      resetHref: document.getElementById('adminResetBtn') ? document.getElementById('adminResetBtn').getAttribute('href') : null,
      pathname: location.pathname,
      search: location.search,
      rows: document.querySelectorAll('tr[data-project-row]').length,
      keyword: document.getElementById('adminKeyword') ? document.getElementById('adminKeyword').value : null,
    }));
    check(
      '2.5 点击 #adminResetBtn（真实 a 回退链接）后回到 /admin/projects 并清空筛选',
      resetResp !== null && resetState.resetTag === 'A' && resetState.resetHref === '/admin/projects'
        && resetState.pathname === '/admin/projects' && resetState.search === '' && resetState.keyword === '',
      { responseStatus: resetResp ? resetResp.status() : null, ...resetState }
    );
    check('2.6 点击重置后恢复 1 行项目', resetState.rows === 1, resetState);
    await shot(page, 'admin-projects-1440');

    await page.setViewportSize({ width: 390, height: 844 });
    await gotoPage(page, '/admin/projects');
    await waitUntil(page, () => document.querySelectorAll('tr[data-project-row]').length >= 1, null, 10000);
    const mobile = await page.evaluate(() => ({
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      rows: document.querySelectorAll('tr[data-project-row]').length,
    }));
    check('2.7 项目管理 390 无整页横向溢出', mobile.overflowX <= 0, mobile);
    await shot(page, 'admin-projects-390');
  });

  // ---------- 3. admin /admin/users 人员管理 ----------
  await runSafe('3 人员管理', async () => {
    const page = admin.page;
    await page.setViewportSize({ width: 1440, height: 1000 });
    await gotoPage(page, '/admin/users');
    const h1 = await page.evaluate(() => {
      const el = document.querySelector('h1');
      return el ? el.textContent.replace(/\s+/g, ' ').trim() : '';
    });
    check('3.1 人员管理 h1 正确', h1 === '人员管理', h1);

    const sectionInitial = await page.evaluate(() => {
      const el = document.getElementById('visitorProjectSection');
      return el ? { hidden: el.hidden, display: getComputedStyle(el).display } : null;
    });
    check('3.2 访客关联项目区初始隐藏', !!sectionInitial && sectionInitial.hidden === true, sectionInitial);

    await page.selectOption('#role', 'visitor');
    await waitUntil(page, () => {
      const el = document.getElementById('visitorProjectSection');
      return !!(el && !el.hidden && getComputedStyle(el).display !== 'none');
    }, null, 5000);
    const visitorState = await page.evaluate(() => {
      const el = document.getElementById('visitorProjectSection');
      return el ? { hidden: el.hidden, display: getComputedStyle(el).display, visible: !el.hidden && getComputedStyle(el).display !== 'none' } : null;
    });
    check('3.3 选择 visitor 角色后 #visitorProjectSection 可见', !!(visitorState && visitorState.visible), visitorState);

    await page.selectOption('#role', 'engineer');
    await waitUntil(page, () => {
      const el = document.getElementById('visitorProjectSection');
      return !!(el && el.hidden === true);
    }, null, 5000);
    const engineerState = await page.evaluate(() => {
      const el = document.getElementById('visitorProjectSection');
      return el ? { hidden: el.hidden, display: getComputedStyle(el).display } : null;
    });
    check('3.4 切回 engineer 角色后 #visitorProjectSection 隐藏', !!engineerState && engineerState.hidden === true, engineerState);

    const rowsBefore = await page.evaluate(() => document.querySelectorAll('[data-user-id]').length);
    await page.locator('[data-user-id]').first().click();
    await waitUntil(page, () => {
      const modal = document.getElementById('editUserModal');
      return !!(modal && modal.classList.contains('show') && getComputedStyle(modal).display !== 'none');
    }, null, 8000);
    const modalState = await page.evaluate(() => {
      const modal = document.getElementById('editUserModal');
      const input = document.getElementById('editUsername');
      return {
        show: !!(modal && modal.classList.contains('show')),
        display: modal ? getComputedStyle(modal).display : null,
        username: input ? input.value : '',
      };
    });
    check('3.5 打开首位用户编辑模态（#editUserModal.show）', modalState.show && modalState.display !== 'none', modalState);
    check('3.6 #editUsername 有值', typeof modalState.username === 'string' && modalState.username.length > 0, modalState.username);
    await page.locator('#editUserModal .btn-close').click();
    await waitUntil(page, () => {
      const modal = document.getElementById('editUserModal');
      return !!(modal && !modal.classList.contains('show') && !document.querySelector('.modal-backdrop'));
    }, null, 8000);

    await page.locator('form[data-confirm="true"] button[type="submit"]').first().click();
    await waitUntil(page, () => {
      const dialog = document.querySelector('dialog.ui-dialog');
      return !!(dialog && dialog.open);
    }, null, 5000);
    const dialogState = await page.evaluate(() => {
      const dialog = document.querySelector('dialog.ui-dialog');
      if (!dialog) return null;
      const active = document.activeElement;
      return {
        open: dialog.open,
        text: dialog.innerText.replace(/\s+/g, ' ').trim().slice(0, 180),
        activeText: active ? (active.textContent || '').replace(/\s+/g, ' ').trim() : '',
        activeClass: active ? String(active.className || '') : '',
        activeTag: active ? active.tagName : '',
      };
    });
    check('3.7 点击删除表单 submit 打开 dialog.ui-dialog', !!(dialogState && dialogState.open), dialogState);
    check(
      '3.8 删除确认默认焦点为取消按钮',
      !!(dialogState && dialogState.activeClass.includes('ui-btn--secondary') && dialogState.activeText === '取消'),
      dialogState
    );
    await page.locator('dialog.ui-dialog .ui-btn--secondary').click();
    await waitUntil(page, () => !document.querySelector('dialog.ui-dialog'), null, 5000);
    const afterCancel = await page.evaluate(() => ({
      pathname: location.pathname,
      dialogs: document.querySelectorAll('dialog.ui-dialog').length,
      rows: document.querySelectorAll('[data-user-id]').length,
    }));
    check('3.9 取消删除后仍在 /admin/users', afterCancel.pathname === '/admin/users' && afterCancel.dialogs === 0, afterCancel);
    check(
      '3.10 取消删除后账号行数不变',
      afterCancel.rows === rowsBefore,
      { before: rowsBefore, after: afterCancel.rows }
    );
    await shot(page, 'admin-users-1440');

    await page.setViewportSize({ width: 390, height: 844 });
    await gotoPage(page, '/admin/users');
    const mobile = await page.evaluate(() => ({
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      rows: document.querySelectorAll('[data-user-id]').length,
    }));
    check('3.11 人员管理 390 无整页横向溢出', mobile.overflowX <= 0, mobile);
    await shot(page, 'admin-users-390');
  });

  // ---------- 4. admin /admin/projects/trash 回收站 ----------
  await runSafe('4 回收站', async () => {
    const page = admin.page;
    await page.setViewportSize({ width: 1440, height: 1000 });
    await gotoPage(page, '/admin/projects/trash');
    const state = await page.evaluate(() => {
      const h1 = document.querySelector('h1');
      return {
        h1: h1 ? h1.textContent.replace(/\s+/g, ' ').trim() : '',
        forms: document.querySelectorAll('form[data-confirm="true"]').length,
      };
    });
    check('4.1 回收站 h1 正确', state.h1 === '回收站', state.h1);
    check('4.2 回收站至少 2 个确认表单', state.forms >= 2, state.forms);
    const formsBefore = state.forms;

    await page.locator('form[data-confirm="true"][method="get"] button[type="submit"]').first().click();
    await waitUntil(page, () => {
      const dialog = document.querySelector('dialog.ui-dialog');
      return !!(dialog && dialog.open);
    }, null, 5000);
    const dialogState = await page.evaluate(() => {
      const dialog = document.querySelector('dialog.ui-dialog');
      return dialog ? { open: dialog.open, text: dialog.innerText.replace(/\s+/g, ' ').trim().slice(0, 160) } : null;
    });
    check('4.3 点击恢复 submit 打开确认 dialog', !!(dialogState && dialogState.open), dialogState);
    await page.locator('dialog.ui-dialog .ui-btn--secondary').click();
    await waitUntil(page, () => !document.querySelector('dialog.ui-dialog'), null, 5000);
    const after = await page.evaluate(() => ({
      pathname: location.pathname,
      forms: document.querySelectorAll('form[data-confirm="true"]').length,
    }));
    check('4.4 取消恢复后仍在 /admin/projects/trash', after.pathname === '/admin/projects/trash', after);
    check('4.5 取消恢复后确认表单数量不变', after.forms === formsBefore, { before: formsBefore, after: after.forms });
    await shot(page, 'admin-trash-1440');
  });

  // ---------- 5. admin /admin/operations 运营管理 ----------
  await runSafe('5 运营管理', async () => {
    const page = admin.page;
    await page.setViewportSize({ width: 1440, height: 1000 });
    await gotoPage(page, '/admin/operations');
    const h1 = await page.evaluate(() => {
      const el = document.querySelector('h1');
      return el ? el.textContent.replace(/\s+/g, ' ').trim() : '';
    });
    check('5.1 运营管理 h1 正确', h1 === '运营管理', h1);
    const chartsReady = await waitForCharts(page, OPS_CHARTS);
    const charts = await chartReport(page, OPS_CHARTS);
    check(
      '5.2 三张运营图表 canvas 均有像素尺寸（1440）',
      chartsReady && charts.every((c) => c.hasCanvas && c.width > 0 && c.height > 0),
      charts
    );
    await shot(page, 'operations-1440');

    await page.click('#petty-tab');
    await waitUntil(page, () => {
      const tab = document.getElementById('petty-tab');
      const panel = document.getElementById('tab-petty');
      if (!tab || !panel) return false;
      const style = getComputedStyle(panel);
      return tab.getAttribute('aria-selected') === 'true' && !panel.hidden && style.display !== 'none' && panel.getBoundingClientRect().height > 0;
    }, null, 5000);
    const tabState = await page.evaluate(() => {
      const tab = document.getElementById('petty-tab');
      const panel = document.getElementById('tab-petty');
      const style = panel ? getComputedStyle(panel) : null;
      return {
        selected: tab ? tab.getAttribute('aria-selected') : null,
        panelVisible: !!(panel && style.display !== 'none' && !panel.hidden && panel.getBoundingClientRect().height > 0),
        panelClass: panel ? panel.className : null,
      };
    });
    check('5.3 切换 #petty-tab 后 #tab-petty 可见', tabState.selected === 'true' && tabState.panelVisible, tabState);

    // 新增支出按钮位于“支出记录”面板内；切回支出现场后再打开模态。
    await page.click('#expense-tab');
    await waitUntil(page, () => {
      const tab = document.getElementById('expense-tab');
      const panel = document.getElementById('tab-expense');
      return !!(tab && panel && tab.getAttribute('aria-selected') === 'true'
        && !panel.hidden && getComputedStyle(panel).display !== 'none');
    }, null, 5000);
    await page.locator('button[data-bs-toggle="modal"][data-bs-target="#addExpenseModal"]').first().click();
    await waitUntil(page, () => {
      const modal = document.getElementById('addExpenseModal');
      return !!(modal && modal.classList.contains('show') && getComputedStyle(modal).display !== 'none');
    }, null, 8000);
    await page.selectOption('#expenseType', '项目支出');
    await waitUntil(page, () => {
      const group = document.getElementById('projectSelectGroup');
      return !!(group && group.hidden === false && getComputedStyle(group).display !== 'none');
    }, null, 5000);
    const expenseProject = await page.evaluate(() => {
      const modal = document.getElementById('addExpenseModal');
      const group = document.getElementById('projectSelectGroup');
      const select = document.getElementById('expenseType');
      return {
        modalShow: !!(modal && modal.classList.contains('show')),
        value: select ? select.value : null,
        groupHidden: group ? group.hidden : null,
        groupDisplay: group ? getComputedStyle(group).display : null,
      };
    });
    check(
      '5.4 打开 #addExpenseModal 选择项目支出后 #projectSelectGroup 显示',
      expenseProject.modalShow && expenseProject.value === '项目支出' && expenseProject.groupHidden === false && expenseProject.groupDisplay !== 'none',
      expenseProject
    );
    await page.selectOption('#expenseType', '');
    await waitUntil(page, () => {
      const group = document.getElementById('projectSelectGroup');
      return !!(group && group.hidden === true);
    }, null, 5000);
    const expenseCleared = await page.evaluate(() => {
      const group = document.getElementById('projectSelectGroup');
      const select = document.getElementById('expenseType');
      return {
        value: select ? select.value : null,
        groupHidden: group ? group.hidden : null,
        groupDisplay: group ? getComputedStyle(group).display : null,
      };
    });
    check(
      '5.5 支出类型切回空后 #projectSelectGroup 隐藏',
      expenseCleared.value === '' && expenseCleared.groupHidden === true,
      expenseCleared
    );
    await page.locator('#addExpenseModal .modal-footer button[data-bs-dismiss="modal"]').click();
    await waitUntil(page, () => {
      const modal = document.getElementById('addExpenseModal');
      return !!(modal && !modal.classList.contains('show'));
    }, null, 8000);
    const modalClosed = await page.evaluate(() => {
      const modal = document.getElementById('addExpenseModal');
      return !!(modal && !modal.classList.contains('show'));
    });
    check('5.6 新增支出模态可关闭', modalClosed, modalClosed);

    await page.setViewportSize({ width: 390, height: 844 });
    await gotoPage(page, '/admin/operations');
    await waitForCharts(page, OPS_CHARTS);
    const mobile = await page.evaluate(() => ({
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    check('5.7 运营管理 390 无整页横向溢出', mobile.overflowX <= 0, mobile);
    await shot(page, 'operations-390');
  });

  try { await admin.context.close(); } catch (err) { /* 忽略关闭异常 */ }

  // ---------- 6-10. engineer 项目负责人侧 ----------
  const engineer = await newPage(browser, { width: 1440, height: 1000 });

  // 6. 登录、/my_projects、/seal/
  await runSafe('6 项目负责人入口与签章页', async () => {
    const page = engineer.page;
    const errorBaseline = pageErrors.length + consoleErrors.length;
    await page.setViewportSize({ width: 1440, height: 1000 });
    const landing = await login(page, 'qa_owner', SYNTHETIC_PASSWORD);
    check('6.1 engineer 登录后落在 /my_projects', landing === '/my_projects', landing);
    await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {});
    const myErrorDelta = pageErrors.length + consoleErrors.length - errorBaseline;
    check(
      '6.2 /my_projects 页面加载无 pageerror/console.error',
      myErrorDelta === 0,
      { pageErrors: pageErrors.slice(0, 5), consoleErrors: consoleErrors.slice(0, 5) }
    );
    await shot(page, 'my-projects-1440');

    await gotoPage(page, '/seal/');
    const sealState = await page.evaluate(() => {
      const h1 = document.querySelector('h1');
      const drop = document.getElementById('drop');
      return {
        h1: h1 ? h1.textContent.replace(/\s+/g, ' ').trim() : '',
        dropTag: drop ? drop.tagName : null,
        dropType: drop ? drop.getAttribute('type') : null,
      };
    });
    check('6.3 /seal/ h1 为签章', sealState.h1 === '签章', sealState.h1);
    check('6.4 /seal/ #drop 为 BUTTON', sealState.dropTag === 'BUTTON', sealState);

    const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'e2e-invalid-upload-'));
    const txtPath = path.join(tempDir, 'not-a-report.txt');
    try {
      fs.writeFileSync(txtPath, 'E2E 合成无效文件：仅用于验证签章页格式校验。\n', 'utf8');
      await page.setInputFiles('#file', txtPath);
      await waitUntil(page, () => {
        const box = document.getElementById('errBox');
        if (!box) return false;
        const style = getComputedStyle(box);
        return !box.hidden && style.display !== 'none' && box.getBoundingClientRect().height > 0 && box.textContent.includes('仅支持 .pdf 或 .docx');
      }, null, 5000);
      const errBox = await page.evaluate(() => {
        const box = document.getElementById('errBox');
        const style = box ? getComputedStyle(box) : null;
        return {
          exists: !!box,
          hidden: box ? box.hidden : null,
          visible: !!(box && !box.hidden && style.display !== 'none' && style.visibility !== 'hidden' && box.getBoundingClientRect().height > 0),
          text: box ? box.textContent.replace(/\s+/g, ' ').trim().slice(0, 160) : '',
        };
      });
      check('6.5 上传无效 .txt 后 #errBox 可见', errBox.visible, errBox);
      check('6.6 错误文案包含“仅支持 .pdf 或 .docx”', errBox.text.includes('仅支持 .pdf 或 .docx'), errBox.text);
      await shot(page, 'seal-1440');
    } finally {
      try { fs.rmSync(tempDir, { recursive: true, force: true }); } catch (err) { /* 忽略 */ }
    }

    await page.setViewportSize({ width: 390, height: 844 });
    await gotoPage(page, '/seal/');
    const mobile = await page.evaluate(() => ({
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    check('6.7 签章页 390 无整页横向溢出', mobile.overflowX <= 0, mobile);
    await shot(page, 'seal-390');
  });

  // 7. 报告工作区深链
  await runSafe('7 报告工作区深链', async () => {
    const page = engineer.page;
    const errBefore = pageErrors.length;
    await page.setViewportSize({ width: 1440, height: 1000 });
    await gotoPage(page, '/project/1/report/1#deliverables');
    await waitUntil(page, () => {
      const tab = document.getElementById('rwTabOutput');
      const panel = document.getElementById('rwPanelOutput');
      const title = document.getElementById('rwSectionTitle');
      if (!tab || !panel || !title) return false;
      const style = getComputedStyle(panel);
      return tab.getAttribute('aria-selected') === 'true'
        && !panel.hidden && style.display !== 'none'
        && title.textContent.replace(/\s+/g, ' ').trim().includes('1.1 项目概况');
    }, null, 20000);
    const initial = await page.evaluate(() => {
      const tab = document.getElementById('rwTabOutput');
      const panel = document.getElementById('rwPanelOutput');
      const title = document.getElementById('rwSectionTitle');
      const style = panel ? getComputedStyle(panel) : null;
      return {
        hash: location.hash,
        tabSelected: tab ? tab.getAttribute('aria-selected') : null,
        panelVisible: !!(panel && !panel.hidden && style.display !== 'none' && style.visibility !== 'hidden' && panel.getBoundingClientRect().height > 0),
        sectionTitle: title ? title.textContent.replace(/\s+/g, ' ').trim() : '',
        panelText: panel ? panel.innerText.replace(/\s+/g, ' ').trim().slice(0, 120) : '',
      };
    });
    check('7.1 深链 #deliverables 打开后 #rwTabOutput aria-selected=true', initial.tabSelected === 'true', initial);
    check('7.2 深链打开后 #rwPanelOutput 可见', initial.panelVisible, initial);
    check('7.3 当前章节标题为 1.1 项目概况', initial.sectionTitle === '1.1 项目概况', initial.sectionTitle);
    check('7.4 深链 #deliverables 保留在地址栏', initial.hash === '#deliverables', initial.hash);
    await shot(page, 'workspace-deliverables-1440');

    await page.evaluate(() => new Promise((resolve) => {
      window.addEventListener('hashchange', () => requestAnimationFrame(() => resolve()), { once: true });
      location.hash = '#sec-2';
    }));
    const secTitle = await page.evaluate(() => {
      const title = document.getElementById('rwSectionTitle');
      return title ? title.textContent.replace(/\s+/g, ' ').trim() : '';
    });
    check('7.5 设置 location.hash=#sec-2 后章节仍为 1.1 项目概况', secTitle === '1.1 项目概况', secTitle);

    await page.evaluate(() => { location.hash = '#deliverables'; });
    await waitUntil(page, () => {
      const tab = document.getElementById('rwTabOutput');
      const panel = document.getElementById('rwPanelOutput');
      if (!tab || !panel) return false;
      const style = getComputedStyle(panel);
      return location.hash === '#deliverables' && tab.getAttribute('aria-selected') === 'true'
        && !panel.hidden && style.display !== 'none' && panel.getBoundingClientRect().height > 0;
    }, null, 8000);
    const second = await page.evaluate(() => {
      const tab = document.getElementById('rwTabOutput');
      const panel = document.getElementById('rwPanelOutput');
      const style = panel ? getComputedStyle(panel) : null;
      return {
        hash: location.hash,
        tabSelected: tab ? tab.getAttribute('aria-selected') : null,
        panelVisible: !!(panel && !panel.hidden && style.display !== 'none' && panel.getBoundingClientRect().height > 0),
      };
    });
    check(
      '7.6 再设 #deliverables 后成果 tab 重新选中且面板可见',
      second.hash === '#deliverables' && second.tabSelected === 'true' && second.panelVisible,
      second
    );
    check('7.7 工作区深链全流程无新增 pageerror', pageErrors.length === errBefore, pageErrors.slice(errBefore));
  });

  // 8. /project/add 项目新增表单
  await runSafe('8 项目新增表单', async () => {
    const page = engineer.page;
    await page.setViewportSize({ width: 1440, height: 1000 });
    await gotoPage(page, '/project/add');
    const initial = await page.evaluate(() => {
      const ids = ['name', 'invoice_status', 'invoiced_amount_group', 'payment_status', 'settled_amount_group'];
      const fields = {};
      ids.forEach((id) => { fields[id] = !!document.getElementById(id); });
      const invoiced = document.getElementById('invoiced_amount_group');
      const settled = document.getElementById('settled_amount_group');
      return {
        fields,
        invHidden: invoiced ? invoiced.hidden : null,
        invDisplay: invoiced ? getComputedStyle(invoiced).display : null,
        settledHidden: settled ? settled.hidden : null,
        settledDisplay: settled ? getComputedStyle(settled).display : null,
        pathname: location.pathname,
      };
    });
    const missing = Object.keys(initial.fields).filter((key) => !initial.fields[key]);
    check('8.1 /project/add 关键字段存在', missing.length === 0, { missing });
    check(
      '8.2 初始两个条件字段组均隐藏',
      initial.invHidden === true && initial.settledHidden === true && initial.invDisplay === 'none' && initial.settledDisplay === 'none',
      initial
    );

    await page.selectOption('#invoice_status', '部分开票');
    await waitUntil(page, () => {
      const group = document.getElementById('invoiced_amount_group');
      return !!(group && group.hidden === false && getComputedStyle(group).display !== 'none');
    }, null, 5000);
    const invoicedState = await page.evaluate(() => {
      const group = document.getElementById('invoiced_amount_group');
      return group ? { hidden: group.hidden, display: getComputedStyle(group).display } : null;
    });
    check('8.3 选择部分开票后 #invoiced_amount_group 可见', !!invoicedState && invoicedState.hidden === false && invoicedState.display !== 'none', invoicedState);

    await page.selectOption('#payment_status', '部分结清');
    await waitUntil(page, () => {
      const group = document.getElementById('settled_amount_group');
      return !!(group && group.hidden === false && getComputedStyle(group).display !== 'none');
    }, null, 5000);
    const settledState = await page.evaluate(() => {
      const group = document.getElementById('settled_amount_group');
      return group ? { hidden: group.hidden, display: getComputedStyle(group).display } : null;
    });
    check('8.4 选择部分结清后 #settled_amount_group 可见', !!settledState && settledState.hidden === false && settledState.display !== 'none', settledState);

    await page.fill('#name', 'E2E 合成校验项目（不保存）');
    await page.fill('#total_investment', '-5');
    await page.locator('form button[type="submit"]').first().click();
    await waitUntil(page, () => Array.from(document.querySelectorAll('.pf-error')).some((el) => {
      if (el.hidden) return false;
      const style = getComputedStyle(el);
      return style.display !== 'none' && el.getBoundingClientRect().height > 0 && el.textContent.trim() !== '';
    }), null, 5000);
    const validation = await page.evaluate(() => {
      const total = document.getElementById('total_investment');
      const errors = Array.from(document.querySelectorAll('.pf-error')).filter((el) => {
        if (el.hidden) return false;
        const style = getComputedStyle(el);
        return style.display !== 'none' && el.getBoundingClientRect().height > 0;
      }).map((el) => ({ id: el.id, text: el.textContent.replace(/\s+/g, ' ').trim().slice(0, 100) }));
      return {
        pathname: location.pathname,
        errors,
        totalInvalid: total ? total.getAttribute('aria-invalid') : null,
      };
    });
    check('8.5 总投资为负提交后仍停留在 /project/add', validation.pathname === '/project/add', validation);
    check('8.6 总投资为负提交后 .pf-error 可见', validation.errors.length > 0, validation);
    await shot(page, 'project-add-1440');

    await page.setViewportSize({ width: 390, height: 844 });
    await gotoPage(page, '/project/add');
    const mobile = await page.evaluate(() => ({
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    check('8.7 项目新增 390 无整页横向溢出', mobile.overflowX <= 0, mobile);
    await shot(page, 'project-add-390');
  });

  // 9. /auth/change_password 修改密码校验
  await runSafe('9 修改密码校验', async () => {
    const page = engineer.page;
    await page.setViewportSize({ width: 1440, height: 1000 });
    await gotoPage(page, '/auth/change_password');
    const form = await page.evaluate(() => {
      const ids = ['old_password', 'new_password', 'confirm_password'];
      const fields = {};
      ids.forEach((id) => { fields[id] = !!document.getElementById(id); });
      const formEl = document.getElementById('changePasswordForm');
      return {
        fields,
        action: formEl ? formEl.getAttribute('action') : null,
        method: formEl ? formEl.getAttribute('method') : null,
        pathname: location.pathname,
      };
    });
    const missing = Object.keys(form.fields).filter((key) => !form.fields[key]);
    check('9.1 修改密码三字段存在', missing.length === 0, { missing });
    check('9.2 修改密码表单 action 为 /auth/change_password', form.action === '/auth/change_password', form);

    await page.fill('#old_password', SYNTHETIC_PASSWORD);
    await page.fill('#new_password', 'QaNewPass-20261223!');
    await page.fill('#confirm_password', 'Different-20261223!');
    await page.click('#changePasswordSubmit');
    await waitUntil(page, () => {
      const el = document.getElementById('confirmPasswordError');
      if (!el) return false;
      const style = getComputedStyle(el);
      return !el.hidden && style.display !== 'none' && el.getBoundingClientRect().height > 0 && el.textContent.includes('不一致');
    }, null, 5000);
    const mismatch = await page.evaluate(() => {
      const el = document.getElementById('confirmPasswordError');
      const style = el ? getComputedStyle(el) : null;
      const confirm = document.getElementById('confirm_password');
      const newError = document.getElementById('newPasswordError');
      return {
        pathname: location.pathname,
        visible: !!(el && !el.hidden && style.display !== 'none' && style.visibility !== 'hidden' && el.getBoundingClientRect().height > 0),
        text: el ? el.textContent.replace(/\s+/g, ' ').trim().slice(0, 120) : '',
        confirmInvalid: confirm ? confirm.getAttribute('aria-invalid') : null,
        newErrorHidden: newError ? newError.hidden : null,
      };
    });
    check('9.3 两次新密码不一致时 #confirmPasswordError 可见', mismatch.visible, mismatch);
    check('9.4 校验失败后仍停留在 /auth/change_password', mismatch.pathname === '/auth/change_password', mismatch);
    await shot(page, 'change-password-1440');

    await page.setViewportSize({ width: 390, height: 844 });
    await gotoPage(page, '/auth/change_password');
    const mobile = await page.evaluate(() => ({
      overflowX: document.documentElement.scrollWidth - window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    check('9.5 修改密码 390 无整页横向溢出', mobile.overflowX <= 0, mobile);
    await shot(page, 'change-password-390');
  });

  // 10. 计算器皮肤（投资估算 / 财务一般项目 / 能耗估算）
  await runSafe('10 计算器皮肤', async () => {
    const page = engineer.page;
    for (const item of CALC_PAGES) {
      const errBefore = pageErrors.length;
      await page.setViewportSize({ width: 1440, height: 1000 });
      await gotoPage(page, item.url);
      await waitUntil(page, () => {
        const calcPage = document.querySelector('.calc-page');
        const loaded = Array.from(document.styleSheets).some((sheet) => {
          try {
            return (sheet.href || '').includes('calculator_skin.css') && sheet.cssRules && sheet.cssRules.length > 0;
          } catch (err) {
            return false;
          }
        });
        return !!calcPage && loaded;
      }, null, 15000);
      const state = await page.evaluate(() => {
        const calcPage = document.querySelector('.calc-page');
        const links = Array.from(document.querySelectorAll('link[rel="stylesheet"]'))
          .filter((link) => (link.getAttribute('href') || '').includes('calculator_skin.css'))
          .map((link) => link.getAttribute('href'));
        const loaded = Array.from(document.styleSheets).some((sheet) => {
          try {
            return (sheet.href || '').includes('calculator_skin.css') && sheet.cssRules && sheet.cssRules.length > 0;
          } catch (err) {
            return false;
          }
        });
        const buttons = Array.from(document.querySelectorAll('main button')).filter((btn) => {
          const rect = btn.getBoundingClientRect();
          const style = getComputedStyle(btn);
          return !btn.hidden && style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
        }).map((btn) => btn.textContent.replace(/\s+/g, ' ').trim());
        const pie = document.getElementById('pieChart');
        const bar = document.getElementById('barChart');
        return {
          pathname: location.pathname,
          calcPage: calcPage ? calcPage.className : null,
          links,
          loaded,
          overflowX: document.documentElement.scrollWidth - window.innerWidth,
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
          buttons: buttons.slice(0, 30),
          pie: pie ? { tag: pie.tagName, width: pie.width, height: pie.height } : null,
          bar: bar ? { tag: bar.tagName, width: bar.width, height: bar.height } : null,
        };
      });
      const classes = String(state.calcPage || '').split(/\s+/);
      check(
        '10.' + item.key + ' 1440 .calc-page 存在且皮肤类正确',
        classes.includes('calc-page') && classes.includes(item.expectClass),
        state.calcPage
      );
      check(
        '10.' + item.key + ' calculator_skin.css 已加载',
        state.links.length > 0 && state.loaded,
        { links: state.links, loaded: state.loaded }
      );
      check('10.' + item.key + ' 1440 无整页横向溢出', state.overflowX <= 0, { overflowX: state.overflowX, scrollWidth: state.scrollWidth, innerWidth: state.innerWidth });
      const hasSave = state.buttons.some((text) => text.includes('保存'));
      const hasExport = state.buttons.some((text) => text.includes('导出'));
      check('10.' + item.key + ' 保存/导出关键按钮可见', hasSave && hasExport, state.buttons);
      if (item.key === 'energy') {
        const canvasesOk = !!(state.pie && state.bar && state.pie.tag === 'CANVAS' && state.bar.tag === 'CANVAS');
        check('10.energy 两张图表 canvas（#pieChart/#barChart）存在', canvasesOk, { pie: state.pie, bar: state.bar });
      }
      await shot(page, 'calc-' + item.key + '-1440');

      await page.setViewportSize({ width: 390, height: 844 });
      await page.reload({ waitUntil: 'load', timeout: 30000 });
      await waitUntil(page, () => !!document.querySelector('.calc-page'), null, 10000);
      const mobile = await page.evaluate(() => ({
        overflowX: document.documentElement.scrollWidth - window.innerWidth,
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      check('10.' + item.key + ' 390 无整页横向溢出', mobile.overflowX <= 0, mobile);
      await shot(page, 'calc-' + item.key + '-390');
      check('10.' + item.key + ' 无新增 pageerror', pageErrors.length === errBefore, pageErrors.slice(errBefore));
    }
  });

  // 11. 项目详情操作日志上限（种子：项目 1 共 106 条，页面仅渲染最近 100 条）
  await runSafe('11 项目详情操作日志上限', async () => {
    const page = engineer.page;
    const errBefore = pageErrors.length;
    await page.setViewportSize({ width: 1440, height: 1000 });
    await gotoPage(page, '/project/detail/1');
    await waitUntil(page, () => !!document.getElementById('tab-logs'), null, 15000);
    await page.click('#tab-logs');
    await waitUntil(page, () => {
      const tab = document.getElementById('tab-logs');
      const panel = document.getElementById('panel-logs');
      const note = document.getElementById('wbLogCapNote');
      if (!tab || !panel || !note) return false;
      const style = getComputedStyle(panel);
      return tab.getAttribute('aria-selected') === 'true'
        && !panel.hidden && style.display !== 'none' && style.visibility !== 'hidden'
        && panel.getBoundingClientRect().height > 0
        && document.querySelectorAll('#panel-logs .wb-log-item').length > 0;
    }, null, 15000);

    const readLogsTab = () => page.evaluate(() => {
      const tab = document.getElementById('tab-logs');
      const countEl = tab ? tab.querySelector('.wb-tab-count') : null;
      const panel = document.getElementById('panel-logs');
      const note = document.getElementById('wbLogCapNote');
      const items = Array.from(document.querySelectorAll('#panel-logs .wb-log-item'));
      const panelStyle = panel ? getComputedStyle(panel) : null;
      const noteStyle = note ? getComputedStyle(note) : null;
      const textOf = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : '');
      return {
        pathname: location.pathname,
        tabSelected: tab ? tab.getAttribute('aria-selected') : null,
        countText: countEl ? countEl.textContent.replace(/\s+/g, ' ').trim() : null,
        panelVisible: !!(panel && !panel.hidden && panelStyle.display !== 'none'
          && panelStyle.visibility !== 'hidden' && panel.getBoundingClientRect().height > 0),
        noteVisible: !!(note && !note.hidden && noteStyle.display !== 'none'
          && noteStyle.visibility !== 'hidden' && note.getBoundingClientRect().height > 0),
        noteText: textOf(note),
        itemCount: items.length,
        firstItemText: items.length ? textOf(items[0]) : '',
        lastItemText: items.length ? textOf(items[items.length - 1]) : '',
        panelText: textOf(panel),
        bodyInnerText: document.body.innerText || '',
        overflowX: document.documentElement.scrollWidth - window.innerWidth,
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      };
    });

    const desktop = await readLogsTab();
    check(
      '11.1 点击 #tab-logs 后页签选中且 #panel-logs 可见（1440）',
      desktop.pathname === '/project/detail/1' && desktop.tabSelected === 'true' && desktop.panelVisible,
      { pathname: desktop.pathname, tabSelected: desktop.tabSelected, panelVisible: desktop.panelVisible }
    );
    check(
      '11.2 #tab-logs .wb-tab-count 显示项目日志总数 106',
      desktop.countText === String(PROJECT1_LOG_TOTAL),
      { countText: desktop.countText, expected: PROJECT1_LOG_TOTAL }
    );
    check(
      '11.3 #wbLogCapNote 可见且文案为“共 106 条操作记录，仅显示最近 100 条。”',
      desktop.noteVisible && desktop.noteText === PROJECT1_LOG_CAP_NOTE,
      { noteVisible: desktop.noteVisible, noteText: desktop.noteText, expected: PROJECT1_LOG_CAP_NOTE }
    );
    check(
      '11.4 #panel-logs .wb-log-item 数量为 100（不是总数 106）',
      desktop.itemCount === PROJECT1_LOG_RENDER_LIMIT && desktop.itemCount < PROJECT1_LOG_TOTAL,
      { itemCount: desktop.itemCount, expected: PROJECT1_LOG_RENDER_LIMIT, total: PROJECT1_LOG_TOTAL }
    );
    check(
      '11.5 最新日志 E2E-Log-105 可见且排在首条（qa_owner）',
      desktop.firstItemText.includes(PROJECT1_LOG_NEWEST)
        && desktop.firstItemText.includes('qa_owner')
        && desktop.panelText.includes(PROJECT1_LOG_NEWEST),
      { firstItemText: desktop.firstItemText }
    );
    check(
      '11.6 截断边界正确：E2E-Log-006 可见、E2E-Log-005 不在面板',
      desktop.lastItemText.includes(PROJECT1_LOG_OLDEST_RECENT)
        && desktop.panelText.includes(PROJECT1_LOG_OLDEST_RECENT)
        && !desktop.panelText.includes(PROJECT1_LOG_FIRST_TRUNCATED),
      {
        lastItemText: desktop.lastItemText,
        hasOldestRecent: desktop.panelText.includes(PROJECT1_LOG_OLDEST_RECENT),
        hasFirstTruncated: desktop.panelText.includes(PROJECT1_LOG_FIRST_TRUNCATED),
      }
    );
    check(
      '11.7 最早被截断的 E2E-Log-001 不在 #panel-logs 及整页可见文本中',
      !desktop.panelText.includes(PROJECT1_LOG_EARLIEST) && !desktop.bodyInnerText.includes(PROJECT1_LOG_EARLIEST),
      {
        inPanel: desktop.panelText.includes(PROJECT1_LOG_EARLIEST),
        inBody: desktop.bodyInnerText.includes(PROJECT1_LOG_EARLIEST),
      }
    );
    check(
      '11.8 项目详情日志页签 1440 无整页横向溢出',
      desktop.overflowX <= 0,
      { overflowX: desktop.overflowX, scrollWidth: desktop.scrollWidth, innerWidth: desktop.innerWidth }
    );
    await shot(page, 'project-detail-logs-1440');

    // 等页面异步请求安静后再重载，避免重载中断在途 fetch 被误记为本地请求失败。
    await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {});
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload({ waitUntil: 'load', timeout: 30000 });
    await waitUntil(page, () => !!document.getElementById('tab-logs'), null, 15000);
    await page.click('#tab-logs');
    await waitUntil(page, () => {
      const tab = document.getElementById('tab-logs');
      const panel = document.getElementById('panel-logs');
      const note = document.getElementById('wbLogCapNote');
      if (!tab || !panel || !note) return false;
      const style = getComputedStyle(panel);
      return tab.getAttribute('aria-selected') === 'true'
        && !panel.hidden && style.display !== 'none' && style.visibility !== 'hidden'
        && panel.getBoundingClientRect().height > 0
        && document.querySelectorAll('#panel-logs .wb-log-item').length > 0;
    }, null, 15000);
    const mobile = await readLogsTab();
    check(
      '11.9 390 重载并点开日志页签后 #wbLogCapNote 仍可见且文案正确',
      mobile.tabSelected === 'true' && mobile.panelVisible && mobile.noteVisible
        && mobile.noteText === PROJECT1_LOG_CAP_NOTE
        && mobile.countText === String(PROJECT1_LOG_TOTAL),
      {
        tabSelected: mobile.tabSelected,
        panelVisible: mobile.panelVisible,
        noteVisible: mobile.noteVisible,
        noteText: mobile.noteText,
        countText: mobile.countText,
      }
    );
    check(
      '11.10 390 #panel-logs .wb-log-item 仍为 100 且最新可见、最早被截断',
      mobile.itemCount === PROJECT1_LOG_RENDER_LIMIT
        && mobile.firstItemText.includes(PROJECT1_LOG_NEWEST)
        && mobile.panelText.includes(PROJECT1_LOG_NEWEST)
        && !mobile.panelText.includes(PROJECT1_LOG_EARLIEST)
        && !mobile.bodyInnerText.includes(PROJECT1_LOG_EARLIEST),
      {
        itemCount: mobile.itemCount,
        firstItemText: mobile.firstItemText,
        hasNewest: mobile.panelText.includes(PROJECT1_LOG_NEWEST),
        hasEarliest: mobile.panelText.includes(PROJECT1_LOG_EARLIEST),
      }
    );
    check(
      '11.11 项目详情日志页签 390 无整页横向溢出',
      mobile.overflowX <= 0,
      { overflowX: mobile.overflowX, scrollWidth: mobile.scrollWidth, innerWidth: mobile.innerWidth }
    );
    await shot(page, 'project-detail-logs-390');
    check(
      '11.12 项目详情操作日志场景无新增 pageerror',
      pageErrors.length === errBefore,
      pageErrors.slice(errBefore)
    );
  });

  // ---------- 全局不变量 ----------
  await runSafe('全局不变量', async () => {
    check('全局.1 无外部网络请求（externalAttempts 为空）', externalAttempts.length === 0, externalAttempts.slice(0, 10));
    check('全局.2 无 pageerror（pageErrors 为空）', pageErrors.length === 0, pageErrors.slice(0, 10));
    check('全局.3 无 console.error（consoleErrors 为空）', consoleErrors.length === 0, consoleErrors.slice(0, 10));
    check('全局.4 无本地请求失败（failedLocal 为空）', failedLocal.length === 0, failedLocal.slice(0, 10));
    check('全局.5 无状态码 >=400 的本地响应（badResponses 为空）', badResponses.length === 0, badResponses.slice(0, 10));
  });
}

(async () => {
  let browser = null;
  try {
    const executablePath = findBrowserExecutable();
    browser = await chromium.launch({
      executablePath,
      headless: true,
      args: ['--no-sandbox', '--disable-dev-shm-usage'],
    });
    await runScenarios(browser);
  } catch (err) {
    check('脚本主流程未抛异常', false, String((err && err.stack) || err).slice(0, 900));
  } finally {
    if (browser) {
      try { await browser.close(); } catch (err) { /* 忽略关闭异常 */ }
    }
  }
  const elapsed = (Date.now() - startedAt) / 1000;
  console.log('');
  console.log('==== 离线 E2E 冒烟汇总 ====');
  console.log('通过 ' + passed + ' 项，失败 ' + failed + ' 项，合计 ' + (passed + failed) + ' 项；总耗时 ' + elapsed.toFixed(2) + ' 秒');
  if (failures.length > 0) {
    console.log('失败明细：');
    for (const item of failures) {
      console.log('  - ' + item.name + item.detail);
    }
  }
  process.exitCode = failures.length > 0 ? 1 : 0;
})();

"""阶段 7 F3c-6：专业计算 / 财务选择页面 UI-001 视觉皮肤回归测试。

覆盖：
1. 5 个模板（投资估算、一般项目财务、专项债财务、能耗估算、财务选择）均只在
   extra_head 末尾新增本地 calculator_skin.css 引用，并给最外层容器补充
   .calc-page 作用域类；不新增外域依赖、不新增脚本；
2. 模板内的 <script> 块与原有 <style> 块与干净基线逐字节一致（SHA-256 基线），
   共享财务 JS / tabs / modals 局部模板整文件哈希不变——样式改动不碰计算逻辑；
3. 关键业务入口与字段标识仍保留（函数、按钮 id、Jinja include、选择页链接）；
4. 静态资源 /static/css/calculator_skin.css 返回 200 且为真实 CSS；
5. CSS 全部规则作用域以 .calc-page 开头，无 @import / 外域 url / 字体外链，
   不使用 display:none / visibility:hidden 隐藏按钮与页头操作区；
6. UI-001 色板、系统字体栈、表格 / 卡片 / 徽标 / 提示 / 焦点 / 响应式 /
   prefers-reduced-motion 覆盖齐全，关键前景色与背景色对比度达到 WCAG AA。

仅使用临时 SQLite 与临时上传目录，不读取生产数据库，不访问任何外网。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_calculator_skin -v
"""

import hashlib
import os
import re
import secrets
import tempfile
import unittest
from pathlib import Path

from web.app import create_app
from web.config import Config
from web.extensions import db

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
TEMPLATES_DIR = WEB_DIR / 'templates'
STATIC_DIR = WEB_DIR / 'static'
CALC_CSS_PATH = STATIC_DIR / 'css' / 'calculator_skin.css'

SKIN_ASSET = 'css/calculator_skin.css'
SKIN_VERSION = '20261223'
SKIN_LINK = (
    '<link rel="stylesheet" href="{{ url_for(\'static\', filename=\'' + SKIN_ASSET + '\') }}?v='
    + SKIN_VERSION + '">'
)

# 5 个规则页模板 -> 最外层容器补充的页面类
PAGE_CLASSES = {
    'investment_estimate.html': 'calc-invest',
    'finance_normal.html': 'calc-finance',
    'finance_bond.html': 'calc-finance',
    'energy_estimate.html': 'calc-energy',
    'finance_select.html': 'calc-select',
}
TEMPLATES_WITH_INLINE_STYLE = (
    'investment_estimate.html',
    'finance_normal.html',
    'finance_bond.html',
    'energy_estimate.html',
)

REMOTE_DOMAINS = (
    'cdn.jsdelivr.net',
    'fonts.googleapis.com',
    'fonts.gstatic.com',
    'unpkg.com',
    'cdnjs.cloudflare.com',
)

# 基线（main e926c1c）各模板内联 <script> 块哈希，顺序与源码出现顺序一致。
# 哈希对象：<script> 的属性串 + 换行 + 脚本原文（UTF-8）。
SCRIPT_BLOCK_SHA256 = {
    'investment_estimate.html': [
        '31d782dfc5c8134b47946a51f9fe05c947504c16daeea2d83d7213d603cf45fe',
    ],
    'finance_normal.html': [
        'c9a32c98358b0bbb311798696d86eee62404151b0ca9d05869a5e7799859f295',
    ],
    'finance_bond.html': [
        '5fa2efad3f06f73e93c8622ef0b92641c904333f6d28022dcf34a0440c62aa97',
    ],
    'energy_estimate.html': [
        # 外链 Chart.js <script src=...> 标签（无内联脚本）
        '21ecc4b3a9e440e154abe89116d48985b54b51613a2a7ee58857d6ab8bf61fc6',
        # 页内能耗计算脚本
        '6923e9bd1082a315eaf2c7d7acfd340a93463bfff6764806261d084e64eee05f',
    ],
    'finance_select.html': [],
}

# 基线各模板内联 <style> 块哈希（皮肤只新增外链 CSS，不改原内联规则）
STYLE_BLOCK_SHA256 = {
    'investment_estimate.html': [
        '7b5d386cd09af11ab58e8152f1c76cc3fd4d66119ac3405de743212bdc0161c2',
    ],
    'finance_normal.html': [
        'd0ca84c310ca3b47a8c00583d4f2af223ba3aa081592f3dc55e924cde21807b4',
    ],
    'finance_bond.html': [
        'd0ca84c310ca3b47a8c00583d4f2af223ba3aa081592f3dc55e924cde21807b4',
    ],
    'energy_estimate.html': [
        '2410c886f557d040c8dad130357596a0a8f969753019d2297370d24b38229227',
    ],
    'finance_select.html': [],
}

# 共享财务局部模板整文件哈希（不属于本任务修改范围，必须保持原样）
SHARED_INCLUDES_SHA256 = {
    'includes/_finance_shared_js.html':
        'd52da11123dc1ecb32e5cdb6dfd6765eacf19a3d05e797bc18d2522f60663d27',
    'includes/_finance_shared_tabs.html':
        'ae78b86c5382d257c30281397af645e8ab710629ce536f77ef6a2828e95b0586',
    'includes/_finance_shared_modals.html':
        '238855006f5706ba6c69bd4de55fcb80e6768c1dbe6284bdcdb366c98376e1c5',
}

REQUIRED_BUSINESS_TOKENS = {
    'investment_estimate.html': (
        'id="saveInvestment"',
        'id="exportExcel"',
        'id="roundingMode"',
        'function saveInvestmentData',
        'function exportToExcel',
        'function calculateProjectManagementFee',
        'function calculateDesignFee',
        'function updateTotals',
        'id="projectLocation"',
    ),
    'finance_normal.html': (
        'id="btnSave"',
        'id="btnExport"',
        '{% include "includes/_finance_shared_js.html" %}',
        '{% include "includes/_finance_shared_tabs.html" %}',
        '{% include "includes/_finance_shared_modals.html" %}',
        "const FINANCE_MODE = 'normal';",
        'function nb_generateProfitTable',
        'function nb_generateSensitivityTable',
    ),
    'finance_bond.html': (
        'id="btnSave"',
        'id="btnExport"',
        '{% include "includes/_finance_shared_js.html" %}',
        '{% include "includes/_finance_shared_tabs.html" %}',
        '{% include "includes/_finance_shared_modals.html" %}',
        "const FINANCE_MODE = 'bond';",
        'function generateCashFlowTable',
        'function generateSensitivityTable',
    ),
    'energy_estimate.html': (
        'function saveEnergyData',
        'function exportEnergyData',
        'function resetCoefficients',
        'function updateElectricityTotals',
        'function updateCharts',
        'id="globalElecValCoef"',
        'id="electricityTable"',
        'id="energyTable"',
        "url_for('static', filename='vendor/chart.js/4.4.1/chart.umd.min.js')",
    ),
    'finance_select.html': (
        '/project/detail/{{ project.id }}',
        '/project/{{ project.id }}/finance/bond',
        '/project/{{ project.id }}/finance/normal',
        '专项债财务测算',
        '一般项目财务测算',
    ),
}

# 关键前景色 / 背景色组合（均来自 calculator_skin.css 的 UI-001 令牌）
CONTRAST_PAIRS = (
    ('#FFFFFF', '#1E3A5F', '白字主按钮'),
    ('#FFFFFF', '#16304F', '白字主按钮悬停'),
    ('#FFFFFF', '#047857', '白字成功按钮'),
    ('#FFFFFF', '#065F46', '白字成功按钮悬停'),
    ('#FFFFFF', '#B91C1C', '白字危险按钮'),
    ('#FFFFFF', '#991B1B', '白字危险按钮悬停'),
    ('#FFFFFF', '#2563EB', '白字辅助色'),
    ('#FFFFFF', '#B45309', '白字提醒按钮'),
    ('#1E3A5F', '#EEF2F6', '表头深蓝字 / 浅蓝灰底'),
    ('#1E3A5F', '#EFF6FF', '提示条深蓝字 / 浅蓝底'),
    ('#1E3A5F', '#E0ECF7', '自动徽标深蓝字 / 浅蓝底'),
    ('#1E3A5F', '#EAF1F8', '投资合计行'),
    ('#0F172A', '#F1F5F9', '小计行 / 深色正文'),
    ('#0F172A', '#F8FAFC', '浅灰底正文'),
    ('#0F172A', '#FFFBEB', '用电系数行正文'),
    ('#065F46', '#ECFDF5', '财务合计行 / 成功浅底'),
    ('#78350F', '#FEF3C7', '能源合计行 / 提醒浅底'),
    ('#78350F', '#FFFBEB', '用电系数行 / 提醒浅底'),
    ('#991B1B', '#FEF2F2', '失败徽标 / 危险浅底'),
    ('#475569', '#FFFFFF', '次要文字 / 白底'),
    ('#475569', '#F8FAFC', '次要文字 / 页面底'),
    ('#475569', '#EFF6FF', '次要文字 / 提示浅蓝底'),
)

REQUIRED_CSS_SNIPPETS = (
    # 令牌与系统字体
    '#1E3A5F', '#2563EB', '#047857', '#B45309', '#B91C1C',
    '#F8FAFC', '#0F172A', '#475569', '#E4E7EB', '#EEF2F6', '#FEF3C7', '#ECFDF5',
    "'Noto Sans SC', 'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif",
    '--accent-primary: #1E3A5F',
    '--accent-blue: #2563EB',
    '--accent-amber: #B45309',
    '--accent-coral: #B91C1C',
    # 页头 / 卡片 / 表单 / 按钮 / 表格
    '.calc-page .info-card',
    '.calc-page .info-header',
    '.calc-page .info-body',
    '.calc-page .info-header > .float-end',
    '.calc-page .btn-primary',
    '.calc-page .btn-success',
    '.calc-page .btn-outline-primary',
    '.calc-page .btn-outline-success',
    '.calc-page .btn-outline-warning',
    '.calc-page .btn-outline-secondary',
    '.calc-page .btn-warning',
    '.calc-page .estimate-table',
    '.calc-page .finance-table',
    '.calc-page .energy-table',
    '.calc-page .electricity-table',
    'position: sticky',
    'font-variant-numeric: tabular-nums',
    '.calc-page .guide-tip',
    '.calc-page .generated-badge',
    '.calc-page .debt-card',
    '.calc-page .tab-toolbar',
    '.calc-page .finance-tabs .nav-link.active',
    '.calc-page .param-card',
    '.calc-page .chart-container',
    '.calc-page .save-indicator',
    '.calc-page .collapse-toggle',
    '.calc-page .scheme-badge',
    '.calc-page .global-eq-control',
    '.calc-page .energy-table input.coef-input[style]',
    '.calc-page .electricity-table input.modified',
    '.calc-page.calc-select .btn-lg',
    ':focus-visible',
    'prefers-reduced-motion: reduce',
    '@media',
    'max-width: 1440px',
)

# 旧绿色 / 高饱和残留（在去掉注释后的 CSS 中不得出现）
OLD_PALETTE_TOKENS = (
    '#10b981', '#16a34a', '#22c55e', '#009d7a', '#198754',
    '#e8f5e9', '#e3f2fd', '#fff3cd', '#0d6efd',
)


def _baseline_block_hash(attrs, body):
    return hashlib.sha256((attrs + '\n' + body).encode('utf-8')).hexdigest()


def _extract_blocks(source, tag):
    pattern = r'<%s\b([^>]*)>([\s\S]*?)</%s>' % (tag, tag)
    return re.findall(pattern, source, flags=re.IGNORECASE)


def _strip_css_comments(css):
    return re.sub(r'/\*.*?\*/', '', css, flags=re.S)


def _iter_css_rules(css):
    """极简 CSS 规则遍历，产出 (prelude, declarations)。

    对 @media 等块级 at-rule：产出 (at-rule prelude, None)；
    对其内部的选择器规则：产出 (selector list, declarations)。
    """
    text = _strip_css_comments(css)
    stack = []
    idx = 0
    for match in re.finditer(r'[{}]', text):
        prelude = text[idx:match.start()].strip()
        if match.group() == '{':
            if prelude.startswith('@'):
                stack.append(('at', prelude, None))
            else:
                stack.append(('rule', prelude, match.end()))
        else:
            if not stack:  # 防御：多余右花括号
                raise AssertionError('CSS 花括号不匹配')
            kind, prelude, start = stack.pop()
            if kind == 'at':
                yield prelude, None
            else:
                yield prelude, text[start:match.start()]
        idx = match.end()
    if stack:
        raise AssertionError('CSS 花括号不匹配')


def _relative_luminance(hex_color):
    value = hex_color.lstrip('#')
    channels = [int(value[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]

    def _linear(channel):
        if channel <= 0.03928:
            return channel / 12.92
        return ((channel + 0.055) / 1.055) ** 2.4

    red, green, blue = [_linear(c) for c in channels]
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast_ratio(foreground, background):
    first = _relative_luminance(foreground)
    second = _relative_luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


class CalculatorSkinTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-calcskin-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + cls._tempdir.name.replace('\\', '/') + '/calcskin.db')
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(
            Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'CalcSkinInit-' + secrets.token_urlsafe(12)
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)
        cls.css = CALC_CSS_PATH.read_text(encoding='utf-8')

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    def setUp(self):
        self.client = self.app.test_client()

    def _template(self, name):
        return (TEMPLATES_DIR / name).read_text(encoding='utf-8')

    # ------------------------------------------------------------------
    # 1. 模板挂载：本地 CSS 链接 + .calc-page 作用域类
    # ------------------------------------------------------------------
    def test_templates_link_skin_css_after_inline_style(self):
        for name in PAGE_CLASSES:
            source = self._template(name)
            self.assertEqual(
                source.count(SKIN_LINK), 1,
                '%s 必须且只能包含一次 calculator_skin.css 外链（带缓存版本 ?v=%s）'
                % (name, SKIN_VERSION))

            head_match = re.search(
                r'\{%\s*block extra_head\s*%\}([\s\S]*?)\{%\s*endblock\s*%\}',
                source)
            self.assertIsNotNone(head_match, '%s 缺少 extra_head 块' % name)
            head = head_match.group(1)
            self.assertIn(SKIN_LINK, head, '%s 的皮肤链接必须位于 extra_head 内' % name)

            if name in TEMPLATES_WITH_INLINE_STYLE:
                self.assertEqual(head.count('<style'), 1,
                                 '%s 不应新增或删除内联 <style>' % name)
                self.assertIn('</style>', head)
                self.assertLess(
                    head.index('</style>'), head.index(SKIN_LINK),
                    '%s 的皮肤链接必须位于旧内联 <style> 之后' % name)
            else:
                self.assertNotIn('<style', head,
                                 '%s 原本无内联样式，不应新增 <style>' % name)
            self.assertNotIn('<script', head,
                             '%s 的 extra_head 不应新增脚本' % name)

    def test_outer_container_has_calc_page_scope_class(self):
        for name, page_class in PAGE_CLASSES.items():
            source = self._template(name)
            classes = re.findall(r'<div class="([^"]*\bcalc-page\b[^"]*)">', source)
            self.assertEqual(len(classes), 1,
                             '%s 应且仅应在最外层容器挂载一次 .calc-page' % name)
            tokens = classes[0].split()
            self.assertIn('container', tokens, '%s 外层容器应保留 .container' % name)
            self.assertIn('calc-page', tokens)
            self.assertIn(page_class, tokens,
                          '%s 外层容器缺少页面类 .%s' % (name, page_class))
            self.assertEqual(source.count('calc-page'), 1,
                             '%s 源码中不应多处挂载 calc-page' % name)

    def test_templates_compile_as_jinja(self):
        with self.app.app_context():
            for name in PAGE_CLASSES:
                self.app.jinja_env.get_template(name)

    def test_no_remote_dependencies_or_new_scripts(self):
        for name in PAGE_CLASSES:
            source = self._template(name)
            for domain in REMOTE_DOMAINS:
                self.assertNotIn(domain, source,
                                 '%s 不应含外域静态依赖: %s' % (name, domain))
            self.assertNotRegex(source, r'(?:src|href)\s*=\s*["\']https?://',
                                '%s 不应新增绝对外链资源' % name)
            self.assertNotIn('@import', source)
        self.assertFalse((STATIC_DIR / 'js' / 'calculator_skin.js').exists(),
                         '本皮肤不应新增 JavaScript 文件')

    # ------------------------------------------------------------------
    # 2. 业务入口保留（只读静态断言）
    # ------------------------------------------------------------------
    def test_business_entrypoints_preserved(self):
        for name, tokens in REQUIRED_BUSINESS_TOKENS.items():
            source = self._template(name)
            for token in tokens:
                self.assertIn(token, source,
                              '%s 缺少必须保留的业务入口/标识: %s' % (name, token))

        shared_js = self._template('includes/_finance_shared_js.html')
        for token in (
            'function saveData()',
            'function exportAllData()',
            'function calcNPV(',
            'function calcIRR(',
            'function calcPaybackPeriod(',
            "getElementById('btnSave')",
            "getElementById('btnExport')",
        ):
            self.assertIn(token, shared_js,
                          '共享财务脚本缺少关键入口/计算函数: %s' % token)

        select_source = self._template('finance_select.html')
        self.assertNotIn('<script', select_source,
                         '财务选择页原本无脚本，不应新增')
        self.assertNotIn('onclick', select_source,
                         '财务选择页入口不应改为内联脚本')

    # ------------------------------------------------------------------
    # 3. 脚本 / 原内联样式零改动证明（哈希基线）
    # ------------------------------------------------------------------
    def test_script_blocks_are_unchanged_from_baseline(self):
        for name, expected_hashes in SCRIPT_BLOCK_SHA256.items():
            source = self._template(name)
            blocks = _extract_blocks(source, 'script')
            actual_hashes = [_baseline_block_hash(attrs, body) for attrs, body in blocks]
            self.assertEqual(
                actual_hashes, expected_hashes,
                '%s 的 <script> 块相对 main e926c1c 基线被改动（%d 块应为 %d 块）'
                % (name, len(actual_hashes), len(expected_hashes)))

    def test_inline_style_blocks_are_unchanged_from_baseline(self):
        for name, expected_hashes in STYLE_BLOCK_SHA256.items():
            source = self._template(name)
            blocks = _extract_blocks(source, 'style')
            actual_hashes = [_baseline_block_hash(attrs, body) for attrs, body in blocks]
            self.assertEqual(
                actual_hashes, expected_hashes,
                '%s 的原有内联 <style> 被改动；新皮肤只能追加外链 CSS' % name)

    def test_shared_finance_includes_are_byte_identical(self):
        for rel_path, expected in SHARED_INCLUDES_SHA256.items():
            source = self._template(rel_path)
            actual = hashlib.sha256(source.encode('utf-8')).hexdigest()
            self.assertEqual(actual, expected,
                             '%s 不在本任务修改范围，必须与基线逐字节一致' % rel_path)

    # ------------------------------------------------------------------
    # 4. 静态资源服务
    # ------------------------------------------------------------------
    def test_calculator_skin_css_is_served_locally(self):
        self.assertTrue(CALC_CSS_PATH.is_file(), '缺少 static/css/calculator_skin.css')
        response = self.client.get('/static/' + SKIN_ASSET)
        try:
            self.assertEqual(response.status_code, 200,
                             'calculator_skin.css 未返回 200')
            self.assertIn('text/css', response.headers.get('Content-Type', ''))
            data = response.get_data()
        finally:
            response.close()
        self.assertGreater(len(data), 5000, '皮肤 CSS 过小，疑似错误页')
        text = data.decode('utf-8')
        self.assertNotIn('<html', text.lower(), '静态资源疑似返回了 HTML 错误页')
        self.assertEqual(text, self.css, '静态路由返回内容与磁盘文件不一致')

    # ------------------------------------------------------------------
    # 5. CSS 作用域、无外链、无隐藏操作按钮
    # ------------------------------------------------------------------
    def test_css_rules_are_all_scoped_under_calc_page(self):
        rule_count = 0
        at_rules = []
        for prelude, declarations in _iter_css_rules(self.css):
            if declarations is None:
                at_rules.append(prelude)
                self.assertTrue(
                    prelude.startswith(('@media', '@supports')),
                    '皮肤 CSS 不应包含 @import / @keyframes 等非媒体 at-rule: %s'
                    % prelude)
                continue
            rule_count += 1
            selectors = [s.strip() for s in prelude.split(',') if s.strip()]
            self.assertTrue(selectors, '发现空选择器')
            for selector in selectors:
                normalized = ' '.join(selector.split())
                self.assertTrue(
                    normalized.startswith('.calc-page'),
                    '选择器未限定在 .calc-page 下: %s' % normalized)
        self.assertGreater(rule_count, 150, '皮肤规则数量异常偏少：%d' % rule_count)
        self.assertGreaterEqual(len(at_rules), 4,
                                '皮肤 CSS 应包含响应式与减弱动效 @media')

    def test_css_has_no_remote_resources_or_old_palette(self):
        code = _strip_css_comments(self.css)
        lowered = code.lower()
        for forbidden in (
            'http://', 'https://', '@import', '@font-face', 'url(',
            'fonts.googleapis', 'cdn.jsdelivr', 'unpkg.com', 'cdnjs.',
        ):
            self.assertNotIn(forbidden, lowered,
                             '皮肤 CSS 不应引用外域资源或字体: %s' % forbidden)
        for token in OLD_PALETTE_TOKENS:
            self.assertNotIn(token, lowered,
                             '皮肤 CSS 仍残留旧绿 / 高饱和色: %s' % token)

    def test_css_does_not_hide_operation_buttons(self):
        for prelude, declarations in _iter_css_rules(self.css):
            if declarations is None:
                continue
            lowered = ' '.join(declarations.lower().split())
            for selector in prelude.split(','):
                selector = ' '.join(selector.split())
                if '.float-end' in selector or '.btn' in selector:
                    # 只允许移除旧按钮 ::after 的流光装饰，不允许隐藏按钮本体
                    if selector.endswith('::after') or selector.endswith('::before'):
                        continue
                    self.assertNotRegex(
                        lowered, r'display\s*:\s*none|visibility\s*:\s*hidden',
                        '禁止隐藏按钮/页头操作区: %s' % selector)
                    self.assertNotRegex(
                        lowered, r'opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)',
                        '禁止用透明隐藏按钮/页头操作区: %s' % selector)

    # ------------------------------------------------------------------
    # 6. UI-001 设计令牌与组件覆盖
    # ------------------------------------------------------------------
    def test_css_has_ui001_tokens_and_required_coverage(self):
        code = _strip_css_comments(self.css)
        for snippet in REQUIRED_CSS_SNIPPETS:
            self.assertIn(snippet, code, '皮肤 CSS 缺少 UI-001 约定: %s' % snippet)
        for old_rounded in ('border-radius: 999px',):
            self.assertIn(old_rounded, code, '徽标应使用胶囊圆角')
        self.assertIn('@media (max-width: 767.98px)', code,
                      '缺少移动端响应式断点')
        self.assertIn('min-height: 40px', code,
                      '移动端紧凑按钮/触控目标应不小于 40px')
        self.assertIn('min-height: 44px', code,
                      '移动端普通按钮触控目标应不小于 44px')

    def test_key_text_pairs_meet_wcag_aa(self):
        for foreground, background, label in CONTRAST_PAIRS:
            ratio = _contrast_ratio(foreground, background)
            self.assertGreaterEqual(
                ratio, 4.5,
                '%s 对比度 %.2f:1 不足 4.5:1（%s on %s）'
                % (label, ratio, foreground, background))
        # 表中颜色必须真实来自皮肤 CSS
        code = _strip_css_comments(self.css).upper()
        for foreground, background, _ in CONTRAST_PAIRS:
            self.assertIn(foreground.upper(), code)
            self.assertIn(background.upper(), code)


if __name__ == '__main__':
    unittest.main()

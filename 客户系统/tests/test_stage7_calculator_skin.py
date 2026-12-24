"""阶段 7 F3c-6：专业计算 / 财务选择页面 UI-001 视觉皮肤回归测试。

覆盖：
1. 5 个模板（投资估算、一般项目财务、专项债财务、能耗估算、财务选择）均在
   extra_head 末尾引用本地 calculator_skin.css（?v=20261224），并给最外层容器补充
   .calc-page 作用域类；不新增外域依赖；
2. 4 个计算器页的内联逻辑脚本已迁出到 web/static/js/calculator/ 静态文件：模板内
   逻辑 <script> 数为 0，只剩本地外链脚本标签（按同步顺序加载）；静态 JS 与迁移前
   内联脚本（财务页为渲染后的共享 JS + 页内脚本拼接）按行尾空白规范化后逐字节一致
   （SHA-256 基线）；原有 <style> 块仍与基线逐字节一致；
3. 关键业务入口与字段标识仍保留（函数、按钮 id、Jinja include、选择页链接）；
4. 静态资源 /static/css/calculator_skin.css 与 js/calculator/*.js 返回 200 且为真实资源；
5. 共享财务模态（模板块位于 .calc-page 外层）通过 .calc-fin-modal 作用域类换肤，
   只新增类名、DOM/字段/按钮与业务行为不变；CSS 全部规则作用域以 .calc-page 或
   .calc-fin-modal 开头，无 @import / 外域 url / 字体外链，
   不使用 display:none / visibility:hidden 隐藏按钮与页头操作区；
6. UI-001 色板、系统字体栈、表格 / 卡片 / 徽标 / 提示 / 焦点 / 响应式 /
   prefers-reduced-motion 覆盖齐全（含共享模态），关键前景色与背景色对比度达到 WCAG AA。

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
CALC_JS_DIR = STATIC_DIR / 'js' / 'calculator'

SKIN_ASSET = 'css/calculator_skin.css'
SKIN_VERSION = '20261224'
CALC_JS_VERSION = '20261224'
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

# F3c 收尾：计算器内联 JS 已迁移到 web/static/js/calculator/。
# 下表为迁出前内联脚本基线（按行尾空白规范化后）的 SHA-256：
#   - investment/energy：模板内联 <script> 的原文；
#   - finance_shared.js：includes/_finance_shared_js.html 整文件（与旧 include 内容逐字节一致）；
#   - finance_*_mode.js / finance_*.js：旧模板内联脚本按
#     "const FINANCE_MODE 前缀 + 共享 JS + 页内后缀" 拆分，三段拼接 == 旧模板渲染后的脚本原文；
#     只做行尾空白 rstrip 与首尾换行归位，不改任何代码 token。
# 旧内联块基线（sha256('\n' + 旧脚本原文)，保留备查）：
#   investment 31d782df…; finance_normal(include 标签) c9a32c98…（渲染后 9a62938f…）;
#   finance_bond(include 标签) 5fa2efad…（渲染后 6e6362cc…）; energy 6923e9bd…。
STATIC_SCRIPT_SHA256 = {
    'investment_estimate.js':
        '23ad1ed0b26315b46ac44a45736d4090353144d4de9043caa3a79f630c0adaf2',
    'energy_estimate.js':
        '359cb1d3834cc15acd5a45d57620fc2522b93de4426bd06eafe1b942a81b5eff',
    'finance_shared.js':
        'd52da11123dc1ecb32e5cdb6dfd6765eacf19a3d05e797bc18d2522f60663d27',
    'finance_normal_mode.js':
        'a579b2215eff2f5369ededea20d4cbd5560159e0476dba8df8b03b508d4ef741',
    'finance_normal.js':
        '6d87e6ccfb3c5d976e59dbb1117ed189b24214feefd4e2b0a0f281dba6f3d968',
    'finance_bond_mode.js':
        '75006f3697f2b50a52f26dac2ea3991ca48a38475d77ef00983709648fd4aa1b',
    'finance_bond.js':
        '0b1e976b8cdca8fd66ec3c3275cf052ab87aead18f53171050cc075d82e476bd',
}

# 各模板 extra_scripts 应按源码顺序出现的本地脚本（同步、无 defer/async）。
EXPECTED_SCRIPT_SRCS = {
    'investment_estimate.html': [
        ('js/calculator/investment_estimate.js', CALC_JS_VERSION),
    ],
    'finance_normal.html': [
        ('js/calculator/finance_normal_mode.js', CALC_JS_VERSION),
        ('js/calculator/finance_shared.js', CALC_JS_VERSION),
        ('js/calculator/finance_normal.js', CALC_JS_VERSION),
    ],
    'finance_bond.html': [
        ('js/calculator/finance_bond_mode.js', CALC_JS_VERSION),
        ('js/calculator/finance_shared.js', CALC_JS_VERSION),
        ('js/calculator/finance_bond.js', CALC_JS_VERSION),
    ],
    'energy_estimate.html': [
        ('vendor/chart.js/4.4.1/chart.umd.min.js', None),
        ('js/calculator/energy_estimate.js', CALC_JS_VERSION),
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

# 共享财务 tabs 局部模板整文件哈希（本轮不改）
SHARED_TABS_SHA256 = (
    'ae78b86c5382d257c30281397af645e8ab710629ce536f77ef6a2828e95b0586'
)
# 共享财务 modals 局部模板：本轮只在 5 个模态根节点追加作用域类 calc-fin-modal。
LEGACY_MODALS_SHA256 = (
    '238855006f5706ba6c69bd4de55fcb80e6768c1dbe6284bdcdb366c98376e1c5'
)
MODAL_SCOPE_CLASS = 'calc-fin-modal'
SHARED_MODAL_IDS = (
    'debtModal', 'revItemModal', 'costItemModal', 'nbDepItemModal', 'nbAmortItemModal',
)
SHARED_MODAL_FIELD_IDS = (
    'debtName', 'debtStartYear', 'debtDuration', 'debtAmount', 'debtRate', 'debtMethod',
    'debtRepayYears', 'debtFirstHalf', 'debtLastHalf', 'btnConfirmDebt',
    'revItemName', 'revItemQty', 'revItemPrice', 'revItemRate', 'revItemGrowth',
    'btnConfirmRevItem', 'costPresetSelect', 'costItemName', 'costItemAmount',
    'costItemGrowth', 'costItemType', 'btnConfirmCostItem',
    'nbDepItemName', 'nbDepItemBase', 'nbDepItemYears', 'nbDepItemRate', 'btnConfirmNbDepItem',
    'nbAmortItemName', 'nbAmortItemBase', 'nbAmortItemYears', 'btnConfirmNbAmortItem',
)

# 业务入口：按钮/字段 id 与 Jinja include 留在模板；函数定义在迁出后的静态 JS。
REQUIRED_TEMPLATE_TOKENS = {
    'investment_estimate.html': (
        'id="saveInvestment"',
        'id="exportExcel"',
        'id="roundingMode"',
        'id="projectLocation"',
    ),
    'finance_normal.html': (
        'id="btnSave"',
        'id="btnExport"',
        '{% include "includes/_finance_shared_tabs.html" %}',
        '{% include "includes/_finance_shared_modals.html" %}',
    ),
    'finance_bond.html': (
        'id="btnSave"',
        'id="btnExport"',
        '{% include "includes/_finance_shared_tabs.html" %}',
        '{% include "includes/_finance_shared_modals.html" %}',
    ),
    'energy_estimate.html': (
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

REQUIRED_STATIC_TOKENS = {
    'investment_estimate.js': (
        'function saveInvestmentData',
        'function exportToExcel',
        'function calculateProjectManagementFee',
        'function calculateDesignFee',
        'function updateTotals',
    ),
    'finance_normal_mode.js': (
        "const FINANCE_MODE = 'normal';",
    ),
    'finance_normal.js': (
        'function nb_generateProfitTable',
        'function nb_generateSensitivityTable',
        'function getTabConfigs()',
        'function recalcModeSpecific()',
    ),
    'finance_bond_mode.js': (
        "const FINANCE_MODE = 'bond';",
    ),
    'finance_bond.js': (
        'function generateCashFlowTable',
        'function generateSensitivityTable',
        'function getTabConfigs()',
        'function recalcModeSpecific()',
    ),
    'finance_shared.js': (
        'function saveData()',
        'function exportAllData()',
        'function calcNPV(',
        'function calcIRR(',
        'function calcPaybackPeriod(',
        "getElementById('btnSave')",
        "getElementById('btnExport')",
    ),
    'energy_estimate.js': (
        'function saveEnergyData',
        'function exportEnergyData',
        'function resetCoefficients',
        'function updateElectricityTotals',
        'function updateCharts',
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
    # 共享财务模态（模板块位于 .calc-page 外层，使用独立作用域类）
    '.calc-fin-modal',
    '.calc-fin-modal .modal-content',
    '.calc-fin-modal .modal-header',
    '.calc-fin-modal .modal-title',
    '.calc-fin-modal .modal-body',
    '.calc-fin-modal .modal-footer',
    '.calc-fin-modal .form-label',
    '.calc-fin-modal .form-control',
    '.calc-fin-modal .form-select',
    '.calc-fin-modal .form-check-input',
    '.calc-fin-modal .btn-primary',
    '.calc-fin-modal .btn-secondary',
    '.calc-fin-modal .btn-close',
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


def _normalize_js(text):
    """规范化 JS 文本：逐行去掉行尾空白（不改任何代码 token；迁移时只做这一步与首尾换行归位）。"""
    return '\n'.join(line.rstrip() for line in text.split('\n'))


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

    def _static_js(self, name):
        return (CALC_JS_DIR / name).read_text(encoding='utf-8')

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
        for name, tokens in REQUIRED_TEMPLATE_TOKENS.items():
            source = self._template(name)
            for token in tokens:
                self.assertIn(token, source,
                              '%s 缺少必须保留的业务入口/标识: %s' % (name, token))

        for name, tokens in REQUIRED_STATIC_TOKENS.items():
            source = self._static_js(name)
            for token in tokens:
                self.assertIn(token, source,
                              '%s 缺少迁移前必须保留的入口/计算函数: %s' % (name, token))

        select_source = self._template('finance_select.html')
        self.assertNotIn('<script', select_source,
                         '财务选择页原本无脚本，不应新增')
        self.assertNotIn('onclick', select_source,
                         '财务选择页入口不应改为内联脚本')

    # ------------------------------------------------------------------
    # 3. 脚本外迁等价证明（静态文件哈希基线）/ 原内联样式零改动
    # ------------------------------------------------------------------
    def test_inline_logic_scripts_migrated_to_local_static_files(self):
        for name, expected in EXPECTED_SCRIPT_SRCS.items():
            source = self._template(name)
            blocks = _extract_blocks(source, 'script')
            self.assertEqual(
                len(blocks), len(expected),
                '%s 的 <script> 标签数量应为 %d，实际 %d' % (name, len(expected), len(blocks)))
            for attrs, body in blocks:
                self.assertEqual(body.strip(), '',
                                 '%s 不应再保留内联逻辑脚本' % name)
                self.assertNotRegex(attrs, r'\b(?:defer|async)\b',
                                    '%s 的脚本应保持同步顺序（不得 defer/async）' % name)
            if not expected:
                continue
            block = re.search(
                r'\{%\s*block extra_scripts\s*%\}([\s\S]*?)\{%\s*endblock\s*%\}', source)
            self.assertIsNotNone(block, '%s 缺少 extra_scripts 块' % name)
            extra = block.group(1)
            positions = []
            for filename, version in expected:
                tag = '<script src="{{ url_for(\'static\', filename=\'%s\') }}%s"></script>' % (
                    filename, ('?v=' + version) if version else '')
                self.assertEqual(extra.count(tag), 1,
                                 '%s 的 extra_scripts 缺少本地脚本标签: %s' % (name, tag))
                positions.append(extra.index(tag))
            self.assertEqual(positions, sorted(positions),
                             '%s 的本地脚本加载顺序不正确' % name)
        self.assertFalse(
            (TEMPLATES_DIR / 'includes' / '_finance_shared_js.html').exists(),
            '共享财务 JS 已外迁为 static/js/calculator/finance_shared.js，不应保留旧 include')

    def test_static_js_matches_migrated_baseline(self):
        actual_files = sorted(p.name for p in CALC_JS_DIR.glob('*.js'))
        self.assertEqual(
            actual_files, sorted(STATIC_SCRIPT_SHA256.keys()),
            'static/js/calculator 下应只有迁移后的 7 个静态脚本')
        for name, expected in STATIC_SCRIPT_SHA256.items():
            text = self._static_js(name)
            normalized = _normalize_js(text)
            self.assertEqual(normalized, text,
                             '%s 应已按行尾空白规范化' % name)
            actual = hashlib.sha256(normalized.encode('utf-8')).hexdigest()
            self.assertEqual(
                actual, expected,
                '%s 与迁移前内联脚本基线不一致（计算/导出/事件逻辑可能被改动）' % name)

    def test_static_js_is_served_locally(self):
        for name in STATIC_SCRIPT_SHA256:
            response = self.client.get('/static/js/calculator/' + name)
            try:
                self.assertEqual(response.status_code, 200,
                                 '静态脚本未返回 200: %s' % name)
                self.assertIn('javascript',
                              response.headers.get('Content-Type', '').lower(),
                              '静态脚本 Content-Type 异常: %s' % name)
                served = response.get_data(as_text=True).replace('\r\n', '\n')
            finally:
                response.close()
            self.assertEqual(served, self._static_js(name),
                             '静态脚本路由返回内容与磁盘不一致: %s' % name)

    def test_inline_style_blocks_are_unchanged_from_baseline(self):
        for name, expected_hashes in STYLE_BLOCK_SHA256.items():
            source = self._template(name)
            blocks = _extract_blocks(source, 'style')
            actual_hashes = [_baseline_block_hash(attrs, body) for attrs, body in blocks]
            self.assertEqual(
                actual_hashes, expected_hashes,
                '%s 的原有内联 <style> 被改动；新皮肤只能追加外链 CSS' % name)

    def test_shared_finance_tabs_are_byte_identical(self):
        source = self._template('includes/_finance_shared_tabs.html')
        actual = hashlib.sha256(source.encode('utf-8')).hexdigest()
        self.assertEqual(actual, SHARED_TABS_SHA256,
                         'includes/_finance_shared_tabs.html 不在本任务修改范围，必须与基线逐字节一致')

    def test_shared_finance_modals_add_scope_class_only(self):
        source = self._template('includes/_finance_shared_modals.html')
        roots = re.findall(r'<div class="modal fade calc-fin-modal" id="([^"]+)"', source)
        self.assertEqual(tuple(roots), SHARED_MODAL_IDS,
                         '5 个共享模态根节点应使用 .calc-fin-modal 作用域类')
        self.assertEqual(source.count(MODAL_SCOPE_CLASS), len(SHARED_MODAL_IDS),
                         '共享模态作用域类应只出现在 5 个根节点上')
        restored = source.replace('class="modal fade calc-fin-modal"', 'class="modal fade"')
        self.assertEqual(
            hashlib.sha256(restored.encode('utf-8')).hexdigest(), LEGACY_MODALS_SHA256,
            '共享模态除新增 calc-fin-modal 类外必须与基线逐字节一致（不得改字段/按钮/行为）')
        for field_id in SHARED_MODAL_FIELD_IDS:
            self.assertIn('id="%s"' % field_id, source,
                          '共享模态缺少原字段/按钮 id: %s' % field_id)
        for token in ('data-bs-dismiss="modal"', 'modal-dialog', 'modal-content',
                      'modal-footer', 'btn btn-secondary btn-sm', 'btn btn-primary btn-sm'):
            self.assertIn(token, source, '共享模态缺少原有结构/按钮: %s' % token)
        self.assertNotIn('<script', source)
        self.assertNotIn('onclick', source)
        self.assertNotIn('onchange', source)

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
    def test_css_rules_are_all_scoped_under_calc_page_or_shared_modal(self):
        rule_count = 0
        modal_rule_count = 0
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
                if normalized.startswith('.calc-page'):
                    continue
                if normalized.startswith('.calc-fin-modal'):
                    modal_rule_count += 1
                    continue
                self.fail('选择器未限定在 .calc-page 或 .calc-fin-modal 下: %s' % normalized)
        self.assertGreater(rule_count, 150, '皮肤规则数量异常偏少：%d' % rule_count)
        self.assertGreaterEqual(modal_rule_count, 25,
                                '共享财务模态皮肤规则数量异常偏少：%d' % modal_rule_count)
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

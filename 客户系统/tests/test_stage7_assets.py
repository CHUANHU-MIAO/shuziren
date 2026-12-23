"""阶段 7 F3a：静态依赖本地化 + 登录页统一视觉回归测试。

覆盖：
1. 固定版本 vendor 资源（Bootstrap 5.3.2 / Bootstrap Icons 1.11.3 / ECharts 5.4.3 /
   Chart.js 4.4.1）、图标字体、LICENSE 与 README 均可通过 Flask 静态路由 200 加载，
   且内容为正确的库文件（非 HTML 错误页）；
2. Bootstrap Icons CSS 内的 @font-face 相对字体路径解析到已下载并实际服务的本地字体；
3. 全部模板不引用 cdn.jsdelivr.net / fonts.googleapis.com / fonts.gstatic.com /
   unpkg.com / cdnjs.cloudflare.com；6 个改造模板引用预期本地 vendor 路径；
4. base.html 保持 Bootstrap CSS/JS 原有加载顺序与通知逻辑不变；
5. 匿名 GET /auth/login 返回 200，保留登录表单契约、flash 错误显示（自动转义）、
   本地 Bootstrap Icons 与 login.css 引用、不含 Google Fonts / DM Sans / Sora；
6. login.css 符合 UI-001 克制专业方向（深海军蓝主色、白卡片、浅灰底、中性边框、
   系统中文字体栈、:focus-visible、prefers-reduced-motion，无旧绿色渐变/玻璃/动画）。

仅使用临时 SQLite 与临时上传目录，不读取生产数据库，不访问任何外网。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_assets -v
"""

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

REMOTE_DOMAINS = (
    'cdn.jsdelivr.net',
    'fonts.googleapis.com',
    'fonts.gstatic.com',
    'unpkg.com',
    'cdnjs.cloudflare.com',
)

# 需要读取源码断言的 6 个模板（base + 图表页 + 文件查看 + 登录页）
TARGET_TEMPLATES = (
    'base.html',
    'index.html',
    'admin_operations.html',
    'energy_estimate.html',
    'file_viewer.html',
    'login.html',
)

BOOTSTRAP_CSS = 'vendor/bootstrap/5.3.2/css/bootstrap.min.css'
BOOTSTRAP_JS = 'vendor/bootstrap/5.3.2/js/bootstrap.bundle.min.js'
ICONS_DIR = 'vendor/bootstrap-icons/1.11.3/font'
ICONS_CSS = ICONS_DIR + '/bootstrap-icons.min.css'
ECHARTS_JS = 'vendor/echarts/5.4.3/echarts.min.js'
CHART_JS = 'vendor/chart.js/4.4.1/chart.umd.min.js'

# 资源路径 -> 必须出现的内容签名（文本按 UTF-8 读，字节按原始字节匹配）
VENDOR_TEXT_SIGNATURES = {
    BOOTSTRAP_CSS: ('.container', 'Bootstrap', 'v5.3.2'),
    BOOTSTRAP_JS: ('bootstrap', 'Bootstrap v5.3.2'),
    ICONS_CSS: ('@font-face', 'bootstrap-icons.woff2', 'bootstrap-icons.woff',
                'Bootstrap Icons v1.11.3'),
    ECHARTS_JS: ('echarts', 'Apache'),
    CHART_JS: ('Chart', '4.4.1'),
}

VENDOR_FONT_FILES = {
    ICONS_DIR + '/fonts/bootstrap-icons.woff2': b'wOF2',
    ICONS_DIR + '/fonts/bootstrap-icons.woff': b'wOFF',
}

VENDOR_LICENSE_FILES = {
    'vendor/bootstrap/5.3.2/LICENSE': b'MIT License',
    'vendor/bootstrap-icons/1.11.3/LICENSE': b'MIT License',
    'vendor/echarts/5.4.3/LICENSE': b'Apache License',
    'vendor/chart.js/4.4.1/LICENSE.md': b'MIT License',
}

EXPECTED_TEMPLATE_REFS = {
    'base.html': [
        "url_for('static', filename='%s')" % BOOTSTRAP_CSS,
        "url_for('static', filename='%s')" % BOOTSTRAP_JS,
        "url_for('static', filename='%s')" % ICONS_CSS,
    ],
    'index.html': [
        "url_for('static', filename='%s')" % ECHARTS_JS,
    ],
    'admin_operations.html': [
        "url_for('static', filename='%s')" % ECHARTS_JS,
    ],
    'energy_estimate.html': [
        "url_for('static', filename='%s')" % CHART_JS,
    ],
    'file_viewer.html': [
        "url_for('static', filename='%s')" % BOOTSTRAP_CSS,
        "url_for('static', filename='%s')" % ICONS_CSS,
    ],
    'login.html': [
        "url_for('static', filename='%s')" % ICONS_CSS,
        "url_for('static', filename='css/login.css')",
    ],
}


class Stage7AssetsTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-assets-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + cls._tempdir.name.replace('\\', '/') + '/assets.db')
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'AssetsInit-' + secrets.token_urlsafe(12)
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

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

    def test_vendor_assets_served_with_content_signatures(self):
        for rel_path, signatures in VENDOR_TEXT_SIGNATURES.items():
            self.assertTrue((STATIC_DIR / rel_path).is_file(), '缺少 vendor 文件: %s' % rel_path)
            response = self.client.get('/static/' + rel_path)
            self.assertEqual(response.status_code, 200, '静态资源未返回 200: %s' % rel_path)
            data = response.get_data()
            response.close()
            self.assertGreater(len(data), 1000, 'vendor 文件过小，疑似错误页: %s' % rel_path)
            text = data.decode('utf-8', errors='replace')
            self.assertFalse('<html' in text.lower(),
                             'vendor 文件疑似 HTML 错误页: %s' % rel_path)
            for signature in signatures:
                self.assertTrue(signature in text,
                                '%s 缺少签名: %s' % (rel_path, signature))

        for rel_path, magic in VENDOR_FONT_FILES.items():
            self.assertTrue((STATIC_DIR / rel_path).is_file(), '缺少图标字体: %s' % rel_path)
            response = self.client.get('/static/' + rel_path)
            self.assertEqual(response.status_code, 200, '图标字体未返回 200: %s' % rel_path)
            data = response.get_data()
            response.close()
            self.assertGreater(len(data), 10000, '图标字体过小: %s' % rel_path)
            self.assertEqual(data[:4], magic, '图标字体文件头不符: %s' % rel_path)

    def test_license_and_readme_files_present(self):
        for rel_path, signature in VENDOR_LICENSE_FILES.items():
            self.assertTrue((STATIC_DIR / rel_path).is_file(), '缺少许可文件: %s' % rel_path)
            response = self.client.get('/static/' + rel_path)
            self.assertEqual(response.status_code, 200, '许可文件未返回 200: %s' % rel_path)
            data = response.get_data()
            response.close()
            self.assertIn(signature, data, '许可文件内容异常: %s' % rel_path)

        readme = STATIC_DIR / 'vendor' / 'README.md'
        self.assertTrue(readme.is_file(), '缺少 vendor/README.md')
        response = self.client.get('/static/vendor/README.md')
        self.assertEqual(response.status_code, 200)
        text = response.get_data(as_text=True)
        response.close()
        for keyword in ('2026-12-23', '5.3.2', '1.11.3', '5.4.3', '4.4.1',
                        'MIT', 'Apache', 'fonts/bootstrap-icons.woff2'):
            self.assertIn(keyword, text, 'vendor/README.md 缺少说明: %s' % keyword)

    def test_bootstrap_icons_font_urls_resolve_to_served_local_fonts(self):
        css_path = STATIC_DIR / ICONS_CSS
        css_text = css_path.read_text(encoding='utf-8')
        raw_urls = re.findall(r'url\(\s*[\'"]?([^\'")]+?)[\'"]?\s*\)', css_text)
        font_urls = [u for u in raw_urls if '.woff' in u]
        self.assertGreaterEqual(len(font_urls), 2, '图标 CSS 未找到 woff/woff2 字体引用')

        css_static_prefix = '/static/' + ICONS_DIR + '/'
        seen_suffixes = set()
        for raw in font_urls:
            self.assertNotRegex(raw, r'^(?:https?:)?//', '图标 CSS 仍引用远程字体: %s' % raw)
            rel_font = raw.split('?', 1)[0]
            self.assertIn(rel_font, ('fonts/bootstrap-icons.woff2', 'fonts/bootstrap-icons.woff'))
            resolved = (css_path.parent / rel_font).resolve()
            vendor_root = (STATIC_DIR / 'vendor').resolve()
            self.assertTrue(str(resolved).startswith(str(vendor_root)),
                            '字体路径解析到 vendor 目录之外: %s' % resolved)
            self.assertTrue(resolved.is_file(), '被引用的字体文件不存在: %s' % resolved)
            response = self.client.get(css_static_prefix + rel_font)
            self.assertEqual(response.status_code, 200,
                             '被引用的本地字体未返回 200: %s' % rel_font)
            data = response.get_data()
            response.close()
            suffix = Path(rel_font).suffix
            self.assertGreater(len(data), 10000)
            if suffix == '.woff2':
                self.assertEqual(data[:4], b'wOF2')
            elif suffix == '.woff':
                self.assertEqual(data[:4], b'wOFF')
            seen_suffixes.add(suffix)
        self.assertEqual(seen_suffixes, {'.woff2', '.woff'})

    def test_all_templates_contain_no_remote_static_dependencies(self):
        template_files = sorted(TEMPLATES_DIR.glob('*.html'))
        names = {p.name for p in template_files}
        for name in TARGET_TEMPLATES:
            self.assertIn(name, names, '缺少模板: %s' % name)
        for path in template_files:
            text = path.read_text(encoding='utf-8')
            for domain in REMOTE_DOMAINS:
                self.assertTrue(domain not in text,
                                '%s 仍包含外域静态依赖: %s' % (path.name, domain))

    def test_templates_reference_expected_local_vendor_paths(self):
        for template_name, expected_refs in EXPECTED_TEMPLATE_REFS.items():
            text = (TEMPLATES_DIR / template_name).read_text(encoding='utf-8')
            for ref in expected_refs:
                self.assertTrue(ref in text,
                                '%s 未引用预期本地资源: %s' % (template_name, ref))
            self.assertIn("url_for('static', filename='vendor/", text,
                          '%s 未通过 url_for 引用本地 vendor 资源' % template_name)

    def test_base_template_keeps_local_bootstrap_load_order(self):
        base = (TEMPLATES_DIR / 'base.html').read_text(encoding='utf-8')
        bootstrap_css = base.index(BOOTSTRAP_CSS)
        icons_css = base.index(ICONS_CSS)
        style_css = base.index('/static/style.css')
        ui_css = base.index("filename='css/ui.css'")
        extra_head = base.index('{% block extra_head %}')
        self.assertLess(bootstrap_css, icons_css)
        self.assertLess(icons_css, style_css)
        self.assertLess(style_css, ui_css)
        self.assertLess(ui_css, extra_head)

        bootstrap_js = base.index(BOOTSTRAP_JS)
        ui_js = base.index("filename='js/ui.js'")
        app_js = base.index('/static/app.js')
        extra_scripts = base.index('{% block extra_scripts %}')
        self.assertLess(bootstrap_js, ui_js)
        self.assertLess(ui_js, app_js)
        self.assertLess(app_js, extra_scripts)

        # 通知逻辑与安全写入不被本地化改动
        self.assertIn('window.loadNotifications', base)
        self.assertIn('safeNotificationHref(n.link_ref)', base)
        self.assertIn('createTextNode(n.title', base)
        self.assertFalse('innerHTML' in base)
        self.assertFalse('integrity=' in base)

    def test_login_page_renders_local_assets_and_preserves_form_contract(self):
        response = self.client.get('/auth/login')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        response.close()

        for token in ('<html lang="zh-CN">', '<main ', '<h1', '<label for="username">',
                      '<label for="password">', 'id="username"', 'name="username"',
                      'id="password"', 'name="password"', 'method="post"',
                      'action="/auth/login"', 'type="submit"'):
            self.assertIn(token, html, '登录页缺少契约元素: %s' % token)

        local_assets = (
            '/static/' + ICONS_CSS,
            '/static/css/login.css',
        )
        for asset in local_assets:
            self.assertIn(asset, html, '登录页未引用本地资源: %s' % asset)
            asset_response = self.client.get(asset)
            self.assertEqual(asset_response.status_code, 200,
                             '登录页本地资源未返回 200: %s' % asset)
            asset_response.close()

        for forbidden in ('cdn.jsdelivr.net', 'fonts.googleapis.com', 'fonts.gstatic.com',
                          'unpkg.com', 'cdnjs.cloudflare.com', 'DM Sans', 'Sora',
                          'fonts.googleapis', 'https://'):
            self.assertTrue(forbidden not in html,
                            '登录页仍含外域/旧字体引用: %s' % forbidden)

        # 模板源码保留 flash 错误区且不内联样式/脚本
        login_source = (TEMPLATES_DIR / 'login.html').read_text(encoding='utf-8')
        self.assertIn('get_flashed_messages()', login_source)
        self.assertIn('role="alert"', login_source)
        self.assertIn('{{ messages[0] }}', login_source)
        self.assertNotIn('<style', login_source)
        self.assertNotIn('<script', login_source)

        # flash 错误正常显示并自动转义
        with self.client.session_transaction() as session:
            session['_flashes'] = [('error', '登录失败：<b>用户名或密码错误</b>')]
        flash_response = self.client.get('/auth/login')
        self.assertEqual(flash_response.status_code, 200)
        flash_html = flash_response.get_data(as_text=True)
        flash_response.close()
        self.assertIn('role="alert"', flash_html)
        self.assertIn('登录失败：&lt;b&gt;用户名或密码错误&lt;/b&gt;', flash_html)
        self.assertNotIn('登录失败：<b>', flash_html)

    def test_login_css_matches_ui001_direction(self):
        css_path = STATIC_DIR / 'css' / 'login.css'
        self.assertTrue(css_path.is_file(), '缺少 static/css/login.css')
        css = css_path.read_text(encoding='utf-8')

        for required in (
            '#1E3A5F',
            '#FFFFFF',
            '#F8FAFC',
            '#E4E7EB',
            "'Noto Sans SC', 'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif",
            ':focus-visible',
            'prefers-reduced-motion: reduce',
            '.login-card',
            '.login-btn',
            'max-width: 400px',
            'min-height: 44px',
        ):
            self.assertIn(required, css, 'login.css 缺少 UI-001 约定: %s' % required)

        for forbidden in (
            'fonts.googleapis', 'fonts.gstatic', 'cdn.jsdelivr.net', 'unpkg.com',
            'cdnjs.cloudflare.com', 'DM Sans', 'Sora',
            'backdrop-filter', 'linear-gradient', 'radial-gradient',
            '@keyframes', 'animation:',
        ):
            self.assertTrue(forbidden not in css,
                            'login.css 含旧视觉/外域/动效残留: %s' % forbidden)


if __name__ == '__main__':
    unittest.main()

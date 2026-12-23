"""阶段 7 F1：共享 UI 基础（ui.js / ui.css / base.html）回归测试。

覆盖：
1. /static/js/ui.js 与 /static/css/ui.css 可访问且包含约定 API / 组件样式；
2. base.html 接入 skip link、<main id="main-content">、ui.js / ui.css，移除 Google Fonts；
3. 通知列表使用 DOM API + textContent 构建并校验链接，模板不含 innerHTML；
4. 系统字体栈、键盘焦点、减弱动效等全局样式生效；
5. 登录后首页仍可正常渲染（200）。

仅使用临时 SQLite 与临时上传目录，不读取生产数据库、不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_ui_base -v
"""

import datetime
import os
import secrets
import tempfile
import unittest
from pathlib import Path

from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import User

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
BASE_HTML = WEB_DIR / 'templates' / 'base.html'
UI_JS = WEB_DIR / 'static' / 'js' / 'ui.js'
UI_CSS = WEB_DIR / 'static' / 'css' / 'ui.css'
STYLE_CSS = WEB_DIR / 'static' / 'style.css'


class UiBaseTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._admin_password = 'UiBase-' + secrets.token_urlsafe(18)
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-ui-base-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + cls._tempdir.name.replace('\\', '/') + '/ui_base.db')
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'UiBaseInit-' + secrets.token_urlsafe(12)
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
        with self.app.app_context():
            admin = User.query.filter_by(username='admin').first()
            admin.set_password(self._admin_password)
            # last_active_time 非空表示已完成首次激活，登录后直接进入 /home
            admin.last_active_time = datetime.datetime.now(
                datetime.timezone.utc).replace(tzinfo=None)
            db.session.commit()

    def _login(self):
        response = self.client.post(
            '/auth/login',
            data={'username': 'admin', 'password': self._admin_password},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/home'))

    def test_ui_assets_served_with_expected_keywords(self):
        js_response = self.client.get('/static/js/ui.js')
        self.assertEqual(js_response.status_code, 200)
        js_text = js_response.get_data(as_text=True)
        js_response.close()
        for keyword in ('window.UI', 'toast', 'confirm', 'busy', 'safeHref'):
            self.assertIn(keyword, js_text, 'ui.js 缺少关键字: %s' % keyword)
        self.assertIn("aria-label', '关闭提示'", js_text)

        css_response = self.client.get('/static/css/ui.css')
        self.assertEqual(css_response.status_code, 200)
        css_text = css_response.get_data(as_text=True)
        css_response.close()
        for keyword in ('.ui-toast', '.ui-dialog', '.ui-spinner', '--ui-color-focus',
                        'prefers-reduced-motion'):
            self.assertIn(keyword, css_text, 'ui.css 缺少关键字: %s' % keyword)

    def test_base_template_ui_hooks_and_no_remote_fonts(self):
        base = BASE_HTML.read_text(encoding='utf-8')
        self.assertIn('class="skip-link" href="#main-content"', base)
        self.assertIn('<main id="main-content" class="page-content" tabindex="-1">', base)
        self.assertIn('</main>', base)
        self.assertIn("filename='css/ui.css'", base)
        self.assertIn("filename='js/ui.js'", base)
        self.assertIn('aria-label="通知"', base)
        self.assertIn('aria-label="切换导航"', base)
        self.assertNotIn('fonts.googleapis.com', base)
        self.assertNotIn('fonts.gstatic.com', base)

        # ui.js 须先于页面脚本（通知内联脚本与 extra_scripts）加载
        self.assertLess(base.index("filename='js/ui.js'"), base.index('{% block extra_scripts %}'))

    def test_notification_build_has_no_innerhtml_and_guards_links(self):
        base = BASE_HTML.read_text(encoding='utf-8')
        # 通知构建代码（以及整个 base.html）不得再用 innerHTML 拼接后端文本
        self.assertNotIn('innerHTML', base)
        self.assertIn('safeHref', base)
        self.assertIn('safeNotificationHref(n.link_ref)', base)
        self.assertIn('textContent', base)
        self.assertIn('document.createElement', base)
        self.assertIn("createTextNode(n.title", base)

    def test_ui_js_uses_native_dialog_and_text_only(self):
        js = UI_JS.read_text(encoding='utf-8')
        for keyword in ("createElement('dialog')", 'showModal()', 'dialog.close()',
                        "'close'", "'cancel'", 'aria-busy', 'prefers-reduced-motion',
                        'activeElement', 'textContent'):
            self.assertIn(keyword, js, 'ui.js 缺少实现关键字: %s' % keyword)
        # 通知/提示与确认框的文本写入不使用 innerHTML 拼消息
        self.assertNotIn('innerHTML = message', js)
        self.assertNotIn('innerHTML = text', js)

    def test_global_font_and_accessibility_css(self):
        css = STYLE_CSS.read_text(encoding='utf-8')
        self.assertIn("'Noto Sans SC', 'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif", css)
        self.assertIn("ui-monospace, SFMono-Regular, Consolas, 'Liberation Mono', monospace", css)
        self.assertNotIn("'Sora'", css)
        self.assertNotIn("'DM Sans'", css)
        self.assertNotIn("'JetBrains Mono'", css)
        self.assertNotIn('fonts.googleapis.com', css)
        for rule in ('.skip-link', ':focus-visible', '.ui-sr-only',
                     'prefers-reduced-motion: reduce'):
            self.assertIn(rule, css, 'style.css 缺少全局规则: %s' % rule)

    def test_logged_in_home_renders_with_ui_base(self):
        self._login()
        response = self.client.get('/home')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        response.close()
        self.assertIn('class="skip-link" href="#main-content"', html)
        self.assertIn('id="main-content"', html)
        self.assertIn('/static/js/ui.js?v=20261223', html)
        self.assertIn('/static/css/ui.css?v=20261223', html)
        self.assertNotIn('fonts.googleapis.com', html)
        self.assertIn('aria-label="通知"', html)
        self.assertIn('aria-label="切换导航"', html)


if __name__ == '__main__':
    unittest.main()

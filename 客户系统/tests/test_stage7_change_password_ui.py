"""阶段 7 / F3c-7：修改密码（/auth/change_password）UI-001 重构回归测试。

覆盖：
1. 登录用户 GET /auth/change_password：200，标题/居中卡片/三字段/标签/autocomplete/
   校验属性/POST action 保留，本地 CSS/JS 引用，无内联 style/逻辑 script/on*；
2. 首次登录强制改密流程：登录后 302 到改密页，改密成功按角色回到 /my_projects；
3. POST 成功修改密码并可继续访问页面；新密码可登录、旧密码失效；
4. 原密码错误/新密码过短/两次不一致仍由后端校验并展示 flash，密码不被修改；
5. 未登录被 @login_required 拦截到 /auth/login；
6. change_password.js：字段旁错误提示（role=alert、aria-invalid、textContent）、
   不使用原生提示框、防重复提交；change_password.css：UI-001 令牌、深蓝品牌条/
   白卡/系统字体、focus-visible、减弱动效、600/390 响应式。

仅使用临时 SQLite、合成用户与本地 test_client；不读写生产数据、不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_change_password_ui -v
"""

import datetime
import os
import re
import secrets
import tempfile
import unittest
from pathlib import Path

from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import User

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
TEMPLATE = WEB_DIR / 'templates' / 'change_password.html'
CSS = WEB_DIR / 'static' / 'css' / 'change_password.css'
JS = WEB_DIR / 'static' / 'js' / 'change_password.js'

UI_COLORS = (
    '#1E3A5F', '#2563EB', '#059669', '#047857', '#F8FAFC',
    '#0F172A', '#475569', '#E4E7EB', '#DC2626', '#B91C1C',
)
FONT_STACK = '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif'
INLINE_EVENT_ATTRS = (
    'onclick=', 'onsubmit=', 'onchange=', 'oninput=', 'onkeydown=',
    'onkeyup=', 'onerror=', 'onload=', 'onfocus=', 'onblur=',
)


class ChangePasswordUiTest(unittest.TestCase):
    PASSWORD = 'SyntheticChangePw-138!'
    NEW_PASSWORD = 'SyntheticChangePw-New-739!'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-change-password-ui-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'change-password.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'SyntheticInit-' + secrets.token_urlsafe(18)
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime(2026, 12, 22, 9, 0)
        with cls.app.app_context():
            for username, role, last_active in (
                ('cpw_admin', 'admin', now),
                ('cpw_engineer', 'engineer', now),
                ('cpw_visitor', 'visitor', now),
                ('cpw_initial', 'engineer', None),
                ('cpw_change', 'engineer', now),
                ('cpw_flash', 'engineer', now),
            ):
                user = User(username=username, role=role, last_active_time=last_active)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
            db.session.commit()

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    # ---------- 辅助 ----------

    def _login(self, username, password=None, expect=None):
        client = self.app.test_client()
        response = client.post(
            '/auth/login',
            data={'username': username, 'password': password or self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, '%s 登录未返回 302' % username)
        if expect is not None:
            location = response.headers.get('Location', '')
            self.assertTrue(location.endswith(expect),
                            '%s 登录应跳转 %s，实际 %s' % (username, expect, location))
        response.close()
        return client

    def _get_page(self, client, path='/auth/change_password'):
        response = client.get(path)
        self.assertEqual(response.status_code, 200, '%s 应返回 200' % path)
        html = response.get_data(as_text=True)
        response.close()
        return html

    def _main_of(self, html):
        match = re.search(r'<main\b[^>]*>([\s\S]*?)</main>', html, flags=re.IGNORECASE)
        self.assertIsNotNone(match, '页面未找到 <main> 区块')
        return match.group(1)

    def _input_tag(self, main, input_id):
        match = re.search(r'<input\b[^>]*\bid="%s"[^>]*>' % re.escape(input_id), main)
        self.assertIsNotNone(match, '未找到输入框 #%s' % input_id)
        return match.group(0)

    def _form_tag(self, main):
        match = re.search(r'<form\b[^>]*\bid="changePasswordForm"[^>]*>', main)
        self.assertIsNotNone(match, '未找到 #changePasswordForm')
        return match.group(0)

    def _assert_no_inline_logic(self, fragment, label):
        lowered = fragment.lower()
        for attr in INLINE_EVENT_ATTRS:
            self.assertNotIn(attr, lowered, '%s 不应包含内联事件 %s' % (label, attr))
        self.assertNotIn('style=', lowered, '%s 不应包含内联 style 属性' % label)
        self.assertNotIn('<style', lowered, '%s 不应包含内联 <style>' % label)
        self.assertNotIn('<script', lowered, '%s 不应包含内联 <script>' % label)

    # ---------- 页面结构与表单契约 ----------

    def test_change_password_page_structure_and_assets(self):
        client = self._login('cpw_engineer', expect='/my_projects')
        html = self._get_page(client)
        main = self._main_of(html)

        self.assertIn('<title>修改密码</title>', html)
        self.assertIn('id="changePasswordPage"', main)
        self.assertIn('class="cpw-card"', main)
        self.assertIn('class="cpw-brand"', main)
        self.assertIn('工程咨询数字员工平台', main)
        self.assertIn('<h1 class="cpw-title" id="cpwTitle">修改密码</h1>', main)
        self.assertIn('/static/css/change_password.css?v=20261223', html)
        self.assertIn('/static/js/change_password.js?v=20261223', html)
        # 仍 extends base：导航与退出登录入口保留
        self.assertIn('href="/auth/logout"', html)
        self.assertIn('class="skip-link" href="#main-content"', html)

        form = self._form_tag(main)
        self.assertIn('method="post"', form)
        self.assertIn('action="/auth/change_password"', form)

        old_tag = self._input_tag(main, 'old_password')
        for fragment in ('type="password"', 'name="old_password"', 'required',
                         'autocomplete="current-password"', 'aria-describedby="oldPasswordHelp"'):
            self.assertIn(fragment, old_tag, 'old_password: %s' % fragment)

        new_tag = self._input_tag(main, 'new_password')
        for fragment in ('type="password"', 'name="new_password"', 'required', 'minlength="6"',
                         'autocomplete="new-password"',
                         'aria-describedby="newPasswordHelp newPasswordError"'):
            self.assertIn(fragment, new_tag, 'new_password: %s' % fragment)

        confirm_tag = self._input_tag(main, 'confirm_password')
        for fragment in ('type="password"', 'name="confirm_password"', 'required', 'minlength="6"',
                         'autocomplete="new-password"',
                         'aria-describedby="confirmPasswordHelp confirmPasswordError"'):
            self.assertIn(fragment, confirm_tag, 'confirm_password: %s' % fragment)

        for label in ('for="old_password"', 'for="new_password"', 'for="confirm_password"'):
            self.assertIn(label, main, label)
        for anchor in ('id="oldPasswordHelp"', 'id="newPasswordHelp"', 'id="confirmPasswordHelp"',
                       'id="newPasswordError"', 'id="confirmPasswordError"'):
            self.assertIn(anchor, main, anchor)
        self.assertEqual(main.count('role="alert"'), 2)

        submit_match = re.search(r'<button\b[^>]*id="changePasswordSubmit"[^>]*>', main)
        self.assertIsNotNone(submit_match, '缺少提交按钮 #changePasswordSubmit')
        self.assertIn('type="submit"', submit_match.group(0))
        self.assertIn('确认修改密码', main)
        self.assertIn('id="changePasswordSubmit"', main)
        # 原返回首页链接保留
        self.assertIn('href="/"', main)
        self.assertIn('返回首页', main)

        self._assert_no_inline_logic(main, '修改密码 main 内容')

    def test_change_password_page_available_for_admin_and_visitor(self):
        for username in ('cpw_admin', 'cpw_visitor'):
            client = self._login(username)
            html = self._get_page(client)
            self.assertIn('id="changePasswordForm"', html, username)
            self.assertIn('action="/auth/change_password"', html, username)

    # ---------- 修改密码业务流程 ----------

    def test_forced_password_change_then_lands_on_role_home(self):
        client = self._login('cpw_initial', expect='/auth/change_password')
        html = self._get_page(client)
        self.assertIn('id="changePasswordForm"', html)

        changed = client.post(
            '/auth/change_password',
            data={
                'old_password': self.PASSWORD,
                'new_password': self.NEW_PASSWORD,
                'confirm_password': self.NEW_PASSWORD,
            },
            follow_redirects=False,
        )
        self.assertEqual(changed.status_code, 302)
        self.assertTrue(changed.headers.get('Location', '').endswith('/my_projects'),
                        changed.headers.get('Location', ''))
        changed.close()
        page = client.get('/my_projects')
        self.assertEqual(page.status_code, 200)
        page.close()

    def test_post_change_password_success_and_new_password_works(self):
        client = self._login('cpw_change', expect='/my_projects')
        response = client.post(
            '/auth/change_password',
            data={
                'old_password': self.PASSWORD,
                'new_password': self.NEW_PASSWORD,
                'confirm_password': self.NEW_PASSWORD,
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers.get('Location', '').endswith('/my_projects'),
                        response.headers.get('Location', ''))
        response.close()
        # 会话仍有效
        page = client.get('/my_projects')
        self.assertEqual(page.status_code, 200)
        page.close()
        # 修改密码页仍可访问（GET 200）
        self.assertIn('id="changePasswordForm"', self._get_page(client))

        # 新密码可登录
        new_client = self._login('cpw_change', password=self.NEW_PASSWORD, expect='/my_projects')
        page = new_client.get('/my_projects')
        self.assertEqual(page.status_code, 200)
        page.close()

        # 旧密码不再可登录（返回登录页 200）
        stale_client = self.app.test_client()
        stale = stale_client.post(
            '/auth/login',
            data={'username': 'cpw_change', 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(stale.status_code, 200)
        stale.close()

    def test_post_failures_still_flash_backend_errors_and_keep_password(self):
        client = self._login('cpw_flash', expect='/my_projects')

        wrong_old = client.post(
            '/auth/change_password',
            data={'old_password': 'WrongOldPassword', 'new_password': self.NEW_PASSWORD,
                  'confirm_password': self.NEW_PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(wrong_old.status_code, 200)
        wrong_old_html = wrong_old.get_data(as_text=True)
        wrong_old.close()
        self.assertIn('原密码错误', wrong_old_html)
        self.assertIn('id="changePasswordForm"', wrong_old_html)

        too_short = client.post(
            '/auth/change_password',
            data={'old_password': self.PASSWORD, 'new_password': '12345',
                  'confirm_password': '12345'},
            follow_redirects=False,
        )
        self.assertEqual(too_short.status_code, 200)
        too_short_html = too_short.get_data(as_text=True)
        too_short.close()
        self.assertIn('新密码至少需要 6 位', too_short_html)

        mismatch = client.post(
            '/auth/change_password',
            data={'old_password': self.PASSWORD, 'new_password': self.NEW_PASSWORD,
                  'confirm_password': self.NEW_PASSWORD + 'x'},
            follow_redirects=False,
        )
        self.assertEqual(mismatch.status_code, 200)
        mismatch_html = mismatch.get_data(as_text=True)
        mismatch.close()
        self.assertIn('两次输入的新密码不一致', mismatch_html)

        # 密码未被失败请求修改
        still_works = self._login('cpw_flash', expect='/my_projects')
        page = still_works.get('/my_projects')
        self.assertEqual(page.status_code, 200)
        page.close()

    def test_login_required_for_change_password(self):
        client = self.app.test_client()
        for method, data in (
            ('get', None),
            ('post', {'old_password': self.PASSWORD, 'new_password': self.NEW_PASSWORD,
                      'confirm_password': self.NEW_PASSWORD}),
        ):
            if method == 'get':
                response = client.get('/auth/change_password', follow_redirects=False)
            else:
                response = client.post('/auth/change_password', data=data, follow_redirects=False)
            self.assertEqual(response.status_code, 302)
            self.assertIn('/auth/login', response.headers.get('Location', ''))
            response.close()

    # ---------- 模板 / JS / CSS 静态约束 ----------

    def test_change_password_template_has_no_inline_logic(self):
        template = TEMPLATE.read_text(encoding='utf-8')
        self.assertIn('{% extends "base.html" %}', template)
        self.assertIn("filename='css/change_password.css'", template)
        self.assertIn("filename='js/change_password.js'", template)
        lowered = template.lower()
        self.assertNotIn('<style', lowered)
        self.assertNotIn('style=', lowered)
        self.assertNotIn('|safe', template)
        self.assertNotIn('innerhtml', lowered)
        self.assertNotIn('alert(', lowered)
        for forbidden in INLINE_EVENT_ATTRS + ('javascript:',):
            self.assertNotIn(forbidden, lowered, forbidden)
        self.assertEqual([], re.findall(r'\son[a-z]+\s*=', lowered), '模板不应包含 on* 属性')

        script_tags = re.findall(r'<script\b[^>]*>', template, flags=re.IGNORECASE)
        self.assertTrue(script_tags)
        for tag in script_tags:
            self.assertIn('src=', tag, '脚本必须外链: %s' % tag)
        stripped = re.sub(r'<script\b[^>]*>\s*</script>', '', template, flags=re.IGNORECASE)
        self.assertNotIn('<script', stripped.lower())
        self.assertNotIn('http://', template)
        self.assertNotIn('https://', template)
        for anchor in (
            'id="changePasswordPage"', 'id="changePasswordForm"', 'method="post"',
            'action="/auth/change_password"', 'name="old_password"', 'id="old_password"',
            'name="new_password"', 'id="new_password"', 'name="confirm_password"',
            'id="confirm_password"', 'minlength="6"', 'autocomplete="current-password"',
            'autocomplete="new-password"', 'id="changePasswordSubmit"', 'href="/"',
        ):
            self.assertIn(anchor, template, anchor)

    def test_change_password_js_and_css_contract(self):
        js = JS.read_text(encoding='utf-8')
        for forbidden in (
            'innerHTML', 'outerHTML', 'document.write', 'insertAdjacentHTML',
            'eval(', 'new Function', 'window.confirm(', 'window.alert(', 'window.prompt(',
            'alert(', 'prompt(', 'onclick', 'javascript:',
        ):
            self.assertNotIn(forbidden, js, forbidden)
        self.assertNotRegex(js, r'(?<!UI\.)\bconfirm\s*\(')
        self.assertNotRegex(js, r'(?<!UI\.)\balert\s*\(')
        for keyword in (
            'changePasswordForm', 'new_password', 'confirm_password', 'changePasswordSubmit',
            'newPasswordError', 'confirmPasswordError', 'MIN_LENGTH = 6', 'validate',
            'setFieldError', '两次输入的密码不一致', '新密码至少需要 6 位', 'textContent',
            'addEventListener', 'preventDefault', 'aria-invalid', 'aria-busy', 'spinner',
            'disabled', 'pageshow', 'hidden', 'focus()', 'setSubmitting', 'submitting',
        ):
            self.assertIn(keyword, js, keyword)

        css = CSS.read_text(encoding='utf-8')
        for token in UI_COLORS:
            self.assertIn(token, css, token)
        self.assertIn(FONT_STACK, css)
        for keyword in (
            '.cpw-page', '.cpw-card', '.cpw-brand', '.cpw-input', '.cpw-btn--primary',
            '.cpw-btn--secondary', '.cpw-error', ':focus-visible', 'prefers-reduced-motion',
            '@media (max-width: 600px)', '@media (max-width: 390px)', 'min-height: 44px',
            'calc(100vh - 70px)', 'overflow-wrap: anywhere', '[hidden]',
            'border-radius: var(--cpw-radius-lg)', 'border-radius: var(--cpw-radius-sm)',
        ):
            self.assertIn(keyword, css, keyword)
        for forbidden in ('fonts.googleapis.com', 'fonts.gstatic.com', '@import', 'http://', 'https://'):
            self.assertNotIn(forbidden, css, forbidden)

    def test_static_assets_return_200(self):
        client = self.app.test_client()
        for path, minimum in (
            ('/static/css/change_password.css?v=20261223', 1500),
            ('/static/js/change_password.js?v=20261223', 1500),
        ):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            data = response.get_data()
            self.assertGreater(len(data), minimum, path)
            response.close()


if __name__ == '__main__':
    unittest.main()

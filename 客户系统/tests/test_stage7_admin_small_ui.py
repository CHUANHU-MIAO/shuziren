"""阶段 7 / F3c-4：人员管理与回收站 UI-001 重构回归测试。

覆盖：
1. 管理员访问 /admin/users：页面结构、添加用户表单全部字段、访客项目关联与搜索、
   用户列表（角色、关联项目、时间）、编辑模态框、删除确认属性与 POST 契约；
2. 管理员访问 /admin/projects/trash：已删除项目数据、恢复（GET 表单，匹配仅 GET 的后端路由）
   与彻底删除（POST 表单）的确认属性、说明与空状态；
3. 工程师/访客访问两个管理端页面仍被 admin_required 拒绝（302 到 /home），匿名访问去登录；
4. 模板/JS/CSS 静态安全约束：无内联事件/样式/脚本、无 |safe、无 innerHTML，
   动态文本走 textContent/属性；确认统一走 window.UI.confirm，UI 缺失保守不提交；
5. 四个页面专属静态资源 GET 200。

仅使用临时 SQLite、合成用户/项目和本地 test_client；不读写生产数据、不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_admin_small_ui -v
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
from web.models import Project, User

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
USERS_TEMPLATE = WEB_DIR / 'templates' / 'admin_users.html'
TRASH_TEMPLATE = WEB_DIR / 'templates' / 'admin_trash.html'
USERS_CSS = WEB_DIR / 'static' / 'css' / 'admin_users.css'
USERS_JS = WEB_DIR / 'static' / 'js' / 'admin_users.js'
TRASH_CSS = WEB_DIR / 'static' / 'css' / 'admin_trash.css'
TRASH_JS = WEB_DIR / 'static' / 'js' / 'admin_trash.js'

UI_COLORS = (
    '#1E3A5F', '#2563EB', '#059669', '#047857', '#F8FAFC',
    '#0F172A', '#475569', '#E4E7EB', '#DC2626', '#B91C1C',
)
FONT_STACK = '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif'
INLINE_EVENT_ATTRS = ('onclick=', 'onsubmit=', 'onchange=', 'oninput=', 'onerror=', 'onload=')


class AdminSmallUiTest(unittest.TestCase):
    PASSWORD = 'SyntheticAdminSmallUi-138!'
    ACTIVE_PROJECT_NAME = '合成项目 <b>甲</b>'
    DELETED_PROJECT_NAME = '合成已删除项目'
    XSS_USERNAME = '<b>sm_visitor_xss</b>'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-admin-small-ui-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'admin-small.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'SyntheticInit-' + secrets.token_urlsafe(18)
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        with cls.app.app_context():
            users = {}
            specs = (
                ('sm_admin', 'admin', datetime.datetime(2026, 12, 18, 9, 0), datetime.datetime(2026, 12, 22, 8, 30)),
                ('sm_engineer', 'engineer', datetime.datetime(2026, 12, 19, 10, 0), datetime.datetime(2026, 12, 22, 9, 15)),
                ('sm_visitor', 'visitor', datetime.datetime(2026, 12, 20, 11, 0), datetime.datetime(2026, 12, 22, 10, 45)),
                (cls.XSS_USERNAME, 'visitor', datetime.datetime(2026, 12, 21, 12, 0), None),
            )
            for username, role, created_at, last_active in specs:
                user = User(
                    username=username, role=role, created_at=created_at,
                    last_active_time=last_active,
                )
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[username] = user
            db.session.flush()

            active = Project(
                name=cls.ACTIVE_PROJECT_NAME,
                user_id=users['sm_engineer'].id,
                is_valid=1,
                author='sm_engineer',
                owner='合成业主单位甲',
                location='河北测试区',
                contract_amount=88.0,
                deleted_by=None,
                deleted_at=None,
            )
            deleted = Project(
                name=cls.DELETED_PROJECT_NAME,
                user_id=users['sm_engineer'].id,
                is_valid=0,
                author='sm_engineer',
                owner='合成业主单位乙',
                location='河北测试区',
                contract_amount=123.45,
                deleted_by='sm_engineer',
                deleted_at=datetime.datetime(2026, 12, 22, 10, 30),
            )
            db.session.add_all([active, deleted])
            db.session.flush()
            users['sm_visitor'].visitor_projects_rel = [active]
            db.session.commit()

            bootstrap_admin = User.query.filter_by(username='admin').first()
            cls.ids = {
                'admin': users['sm_admin'].id,
                'engineer': users['sm_engineer'].id,
                'visitor': users['sm_visitor'].id,
                'xss_visitor': users[cls.XSS_USERNAME].id,
                'bootstrap_admin': bootstrap_admin.id,
                'active_project': active.id,
                'deleted_project': deleted.id,
            }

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

    def _login(self, username, password=None):
        client = self.app.test_client()
        response = client.post(
            '/auth/login',
            data={'username': username, 'password': password or self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, '%s 登录未返回 302' % username)
        return client

    def _get_page(self, client, path):
        response = client.get(path)
        self.assertEqual(response.status_code, 200, '%s 应返回 200' % path)
        html = response.get_data(as_text=True)
        response.close()
        return html

    def _main_of(self, html):
        match = re.search(r'<main\b[^>]*>([\s\S]*?)</main>', html, flags=re.IGNORECASE)
        self.assertIsNotNone(match, '页面未找到 <main> 区块')
        return match.group(1)

    def _row_of(self, main, user_id):
        match = re.search(
            r'<tr\b[^>]*data-user-row="%d"[^>]*>([\s\S]*?)</tr>' % user_id,
            main,
        )
        self.assertIsNotNone(match, '用户列表未找到用户行 %d' % user_id)
        return match.group(0)

    def _form_with_action(self, html, action):
        pattern = r'<form\b[^>]*\baction="%s"[^>]*>[\s\S]*?</form>' % re.escape(action)
        match = re.search(pattern, html)
        self.assertIsNotNone(match, '未找到 action=%s 的表单' % action)
        return match.group(0)

    def _assert_no_inline_logic(self, fragment, label):
        lowered = fragment.lower()
        for attr in INLINE_EVENT_ATTRS:
            self.assertNotIn(attr, lowered, '%s 不应包含内联事件 %s' % (label, attr))
        self.assertNotIn('style=', lowered, '%s 不应包含内联 style 属性' % label)
        self.assertNotIn('<style', lowered, '%s 不应包含内联 <style>' % label)
        self.assertNotIn('<script', lowered, '%s 不应包含内联 <script>' % label)

    # ---------- 人员管理：页面结构与表单 ----------

    def test_admin_users_page_structure_and_add_form(self):
        client = self._login('sm_admin')
        response = client.get('/admin/users')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        response.close()
        main = self._main_of(html)

        self.assertIn('<title>人员管理 - 项目管理系统</title>', html)
        self.assertIn('<h1 class="au-title">人员管理</h1>', main)
        self.assertIn('id="userCountBadge">共 5 个账号<', main)
        self.assertIn('href="/home"', main)
        self.assertIn('运营管理', main)
        self.assertIn('人员管理', main)
        self.assertIn('href="/static/css/admin_users.css?v=20261223"', html)
        self.assertIn('src="/static/js/admin_users.js?v=20261223"', html)

        # 添加用户表单：原 action、字段名与必填约束保持
        self.assertIn('id="createUserForm"', main)
        create_form = self._form_with_action(main, '/admin/users')
        self.assertRegex(create_form, r'<form\b[^>]*method="post"')
        for fragment in (
            'name="name"', 'id="name"', 'name="role"', 'id="role"',
            'name="password"', 'id="password"', 'required', 'minlength="6"',
            'value="engineer"', 'value="admin"', 'value="visitor"',
            'id="visitorProjectSection"', 'id="projectSearch"',
            'id="projectCheckboxList"', 'id="projectSearchStatus"',
            'id="projectSearchEmpty"', 'id="createUserSubmit"',
        ):
            self.assertIn(fragment, create_form, fragment)
        self.assertRegex(create_form, r'id="visitorProjectSection"[^>]*\bhidden\b')

        # 每个控件都有显式 label（含访客项目复选框）
        for label in (
            'for="name"', 'for="role"', 'for="password"',
            'for="projectSearch"', 'for="vp_%d"' % self.ids['active_project'],
        ):
            self.assertIn(label, create_form, label)

        # 访客复选框保留字段/值，并携带即时搜索所需的 data-* 数据
        active_id = self.ids['active_project']
        self.assertIn('name="visitor_projects"', create_form)
        self.assertIn('value="%d"' % active_id, create_form)
        self.assertIn('id="vp_%d"' % active_id, create_form)
        self.assertIn('data-name="合成项目 &lt;b&gt;甲&lt;/b&gt;"', create_form)
        self.assertIn('data-owner="合成业主单位甲"', create_form)
        self.assertIn('data-location="河北测试区"', create_form)

        self._assert_no_inline_logic(main, '人员管理 main 内容')

    def test_admin_users_renders_roles_projects_times_and_escapes_data(self):
        client = self._login('sm_admin')
        html = self._get_page(client, '/admin/users')
        main = self._main_of(html)

        thead = re.search(r'<thead\b[^>]*>([\s\S]*?)</thead>', main)
        self.assertIsNotNone(thead)
        for column in ('用户名', '角色', '关联项目', '密码', '创建时间', '最后活跃', '操作'):
            self.assertIn(column, thead.group(1), column)

        # 访客关联项目数与项目名保留；非访客不误显示关联项目
        visitor_row = self._row_of(main, self.ids['visitor'])
        self.assertIn('sm_visitor', visitor_row)
        self.assertIn('1 个关联项目', visitor_row)
        self.assertIn('合成项目 &lt;b&gt;甲&lt;/b&gt;', visitor_row)
        self.assertNotIn('合成项目 <b>甲</b>', html)
        self.assertIn('2026-12-20 11:00', visitor_row)
        self.assertIn('2026-12-22 10:45', visitor_row)

        empty_visitor_row = self._row_of(main, self.ids['xss_visitor'])
        self.assertIn('未关联项目', empty_visitor_row)
        self.assertIn('&lt;b&gt;sm_visitor_xss&lt;/b&gt;', empty_visitor_row)
        self.assertNotIn('<b>sm_visitor_xss</b>', html)
        self.assertIn('尚未活跃', empty_visitor_row)

        engineer_row = self._row_of(main, self.ids['engineer'])
        self.assertIn('sm_engineer', engineer_row)
        self.assertIn('工程师', engineer_row)
        self.assertIn('不适用', engineer_row)
        self.assertIn('2026-12-19 10:00', engineer_row)
        self.assertIn('2026-12-22 09:15', engineer_row)

    def test_user_edit_modal_controls_and_delete_contract(self):
        client = self._login('sm_admin')
        html = self._get_page(client, '/admin/users')
        main = self._main_of(html)

        # 编辑模态框保留 id/name 与 Bootstrap 触发所需属性
        self.assertIn('id="editUserModal"', main)
        self.assertRegex(main, r'id="editUserModal"[^>]*role="dialog"')
        self.assertIn('aria-modal="true"', main)
        self.assertIn('id="editUserModalTitle"', main)
        self.assertIn('data-bs-dismiss="modal"', main)
        edit_form = re.search(r'<form\b[^>]*id="editUserForm"[^>]*>[\s\S]*?</form>', main)
        self.assertIsNotNone(edit_form)
        edit_form = edit_form.group(0)
        self.assertRegex(edit_form, r'<form\b[^>]*method="post"')
        for fragment in (
            'id="editUsername"', 'name="username"', 'id="editPassword"', 'name="password"',
            'for="editUsername"', 'for="editPassword"', 'placeholder="留空则不修改密码"',
            'id="editUserSubmit"', 'id="editFormError"',
        ):
            self.assertIn(fragment, edit_form, fragment)
        self.assertIn('required', edit_form)
        self.assertNotIn('minlength', edit_form)
        self.assertNotIn('action="/admin/user/edit/', edit_form)

        # 编辑按钮携带 DOM 安全的数据，不再内联调用 openEditModal
        engineer_id = self.ids['engineer']
        self.assertIn('class="au-btn au-btn--outline au-btn--sm js-edit-user"', main)
        button_tag = re.search(
            r'<button\b[^>]*data-user-id="%d"[^>]*>' % engineer_id, main
        )
        self.assertIsNotNone(button_tag)
        tag = button_tag.group(0)
        self.assertIn('data-username="sm_engineer"', tag)
        self.assertIn('data-edit-url="/admin/user/edit/%d"' % engineer_id, tag)
        self.assertNotIn('openEditModal', html)
        self.assertNotIn('onclick', main.lower())

        # 系统管理员（admin）保留编辑但不显示删除
        admin_row = self._row_of(main, self.ids['bootstrap_admin'])
        self.assertIn('data-username="admin"', admin_row)
        self.assertNotIn('/admin/user/delete/%d' % self.ids['bootstrap_admin'], admin_row)

        # 普通用户删除表单：POST 原 action + data-confirm*，确认文案含用户名与后果
        delete_form = self._form_with_action(main, '/admin/user/delete/%d' % engineer_id)
        self.assertRegex(delete_form, r'<form\b[^>]*method="post"')
        for fragment in (
            'data-confirm="true"',
            'data-confirm-title="删除用户"',
            'data-confirm-label="删除用户"',
            'data-confirm-cancel="取消"',
            'data-confirm-danger="true"',
            'data-confirm-text="确定删除用户【sm_engineer】吗？删除后该账号将无法登录，且无法恢复。"',
            'type="submit"',
        ):
            self.assertIn(fragment, delete_form, fragment)
        self.assertNotIn('onsubmit', delete_form.lower())
        self.assertNotIn('confirm(', delete_form)

    # ---------- 人员管理：模板 / JS / CSS 静态约束 ----------

    def test_admin_users_template_has_no_inline_logic_or_unsafe_rendering(self):
        template = USERS_TEMPLATE.read_text(encoding='utf-8')
        self.assertIn('{% extends "base.html" %}', template)
        self.assertIn("filename='css/admin_users.css'", template)
        self.assertIn("filename='js/admin_users.js'", template)
        self.assertNotIn('<style', template.lower())
        self.assertNotIn('style=', template.lower())
        self.assertNotIn('|safe', template)
        self.assertNotIn('innerHTML', template)
        for forbidden in INLINE_EVENT_ATTRS + ('javascript:',):
            self.assertNotIn(forbidden, template.lower(), forbidden)

        # 所有 script 标签均外链，不残留内联脚本块
        script_tags = re.findall(r'<script\b[^>]*>', template, flags=re.IGNORECASE)
        self.assertTrue(script_tags)
        for tag in script_tags:
            self.assertIn('src=', tag)
        stripped = re.sub(r'<script\b[^>]*>\s*</script>', '', template, flags=re.IGNORECASE)
        self.assertNotIn('<script', stripped.lower())
        self.assertNotIn('http://', template)
        self.assertNotIn('https://', template)

        for anchor in (
            'id="adminUsersPage"', 'id="createUserForm"', 'id="visitorProjectSection"',
            'id="projectSearch"', 'id="editUserModal"', 'id="editUserForm"',
            'id="editUsername"', 'id="editPassword"', 'name="username"', 'name="password"',
            'action="/admin/users"', 'name="visitor_projects"', 'value="visitor"',
        ):
            self.assertIn(anchor, template, anchor)

    def test_admin_users_js_and_css_contract(self):
        js = USERS_JS.read_text(encoding='utf-8')
        for forbidden in (
            'innerHTML', 'outerHTML', 'document.write', 'insertAdjacentHTML',
            'eval(', 'new Function', 'window.confirm(', 'window.alert(', 'window.prompt(',
            'alert(', 'prompt(',
        ):
            self.assertNotIn(forbidden, js, forbidden)
        self.assertNotRegex(js, r'(?<!UI\.)\bconfirm\s*\(')

        for keyword in (
            'window.UI.confirm', 'UI.toast', 'HTMLFormElement', 'nativeSubmit',
            'submitFormNatively', 'data-submitting', 'aria-busy', 'data-confirm',
            'getAttribute(\'data-confirm-title\')', 'getAttribute(\'data-confirm-text\')',
            'getAttribute(\'data-confirm-label\')', 'getAttribute(\'data-confirm-danger\')',
            'adminUsersNotice', 'editUserModal', 'editUserForm', 'editUsername',
            'editPassword', 'data-user-id', 'data-edit-url', '/admin/user/edit/',
            'bootstrap.Modal', 'modal.show()', 'data-username', 'textContent',
            'createUserForm', 'setFieldError', 'aria-invalid', 'nameError', 'passwordError',
            'visitorProjectSection', 'roleSelect', 'visitorSection.hidden',
            'projectSearch', 'project-item', 'data-name', 'data-owner', 'data-location',
            'projectSearchStatus', 'projectSearchEmpty', 'searchEmpty.hidden',
        ):
            self.assertIn(keyword, js, keyword)

        css = USERS_CSS.read_text(encoding='utf-8')
        for token in UI_COLORS:
            self.assertIn(token, css, token)
        self.assertIn(FONT_STACK, css)
        for keyword in (
            '.au-page', '.au-modal', 'overflow-x: auto', ':focus-visible',
            'prefers-reduced-motion', '@media (max-width: 900px)',
            '@media (max-width: 600px)', '@media (max-width: 390px)',
            'min-height: 40px', 'min-height: 42px', 'min-height: 44px',
            'border-radius: var(--au-radius-md)', 'border-radius: var(--au-radius-sm)',
        ):
            self.assertIn(keyword, css, keyword)
        for forbidden in ('fonts.googleapis.com', 'fonts.gstatic.com', '@import', 'http://', 'https://'):
            self.assertNotIn(forbidden, css, forbidden)

    # ---------- 回收站 ----------

    def test_admin_trash_lists_deleted_project_with_confirm_forms(self):
        client = self._login('sm_admin')
        html = self._get_page(client, '/admin/projects/trash')
        main = self._main_of(html)
        deleted_id = self.ids['deleted_project']

        self.assertIn('<title>回收站 - 项目管理系统</title>', html)
        self.assertIn('<h1 class="at-title">回收站</h1>', main)
        self.assertIn('id="trashCountBadge">共 1 个已删除项目<', main)
        self.assertIn('href="/admin/projects"', main)
        self.assertIn('href="/home"', main)
        self.assertIn('/static/css/admin_trash.css?v=20261223', html)
        self.assertIn('src="/static/js/admin_trash.js?v=20261223"', html)
        self.assertIn('id="trashListTitle"', main)
        self.assertIn('class="at-table-wrap"', main)
        thead = re.search(r'<thead\b[^>]*>([\s\S]*?)</thead>', main)
        self.assertIsNotNone(thead)
        for column in (
            'ID', '项目名称', '编制人员', '业主单位', '合同金额(万元)',
            '删除人', '删除时间', '操作',
        ):
            self.assertIn(column, thead.group(1), column)

        row_match = re.search(
            r'<tr\b[^>]*data-trash-row="%d"[^>]*>([\s\S]*?)</tr>' % deleted_id,
            main,
        )
        self.assertIsNotNone(row_match, '回收站未找到已删除项目行')
        row = row_match.group(0)
        for fragment in (
            '#%d' % deleted_id, self.DELETED_PROJECT_NAME, 'sm_engineer',
            '合成业主单位乙', '123.45', '2026-12-22 10:30',
            'href="/project/detail/%d"' % deleted_id,
        ):
            self.assertIn(fragment, row, fragment)
        self.assertIn('查看', row)
        self.assertIn('恢复', row)
        self.assertIn('彻底删除', row)

        # 恢复：后端仅 GET；保留原 action，用 GET 表单承接 UI.confirm 后导航
        restore_form = self._form_with_action(main, '/admin/projects/restore/%d' % deleted_id)
        self.assertIn('method="get"', restore_form)
        for fragment in (
            'data-confirm="true"',
            'data-confirm-title="恢复项目"',
            'data-confirm-label="恢复项目"',
            'data-confirm-cancel="取消"',
            'data-confirm-danger="false"',
            'data-confirm-text="确定恢复项目【合成已删除项目】吗？恢复后项目将回到项目管理列表。"',
            'type="submit"',
        ):
            self.assertIn(fragment, restore_form, fragment)
        self.assertNotIn('onclick', restore_form.lower())
        self.assertNotIn('confirm(', restore_form)

        # 彻底删除：后端支持 POST；危险语义、不可恢复后果与项目名写进确认属性
        delete_form = self._form_with_action(main, '/admin/project/delete/%d' % deleted_id)
        self.assertIn('method="post"', delete_form)
        for fragment in (
            'data-confirm="true"',
            'data-confirm-title="彻底删除项目"',
            'data-confirm-label="彻底删除"',
            'data-confirm-cancel="取消"',
            'data-confirm-danger="true"',
            'data-confirm-text="确定彻底删除项目【合成已删除项目】吗？此操作不可恢复，所有项目数据将被永久清除！"',
            'type="submit"',
        ):
            self.assertIn(fragment, delete_form, fragment)
        self.assertNotIn('onclick', delete_form.lower())
        self.assertNotIn('confirm(', delete_form)

        # 原说明语义保留，且详情/恢复/彻底删除均为可读文字按钮
        self.assertIn('工程师删除项目时会移入回收站，管理员可随时恢复。', main)
        self.assertIn('永久清除项目及其所有关联数据（日志、资金记录、附件等），不可恢复。', main)
        self._assert_no_inline_logic(main, '回收站 main 内容')

    def test_admin_trash_empty_state(self):
        with self.app.app_context():
            project = db.session.get(Project, self.ids['deleted_project'])
            project.is_valid = 1
            db.session.commit()
        try:
            client = self._login('sm_admin')
            html = self._get_page(client, '/admin/projects/trash')
            main = self._main_of(html)
            self.assertIn('id="trashCountBadge">共 0 个已删除项目<', main)
            self.assertIn('<h1 class="at-title">回收站</h1>', main)
            self.assertIn('回收站为空', main)
            self.assertIn('当前没有被删除的项目', main)
            self.assertIn('href="/admin/projects"', main)
            self.assertNotIn('data-confirm', main)
            self.assertNotIn('data-trash-row', main)
            self._assert_no_inline_logic(main, '回收站空状态 main 内容')
        finally:
            with self.app.app_context():
                project = db.session.get(Project, self.ids['deleted_project'])
                project.is_valid = 0
                db.session.commit()

    def test_admin_trash_template_has_no_inline_logic_or_unsafe_rendering(self):
        template = TRASH_TEMPLATE.read_text(encoding='utf-8')
        self.assertIn('{% extends "base.html" %}', template)
        self.assertIn("filename='css/admin_trash.css'", template)
        self.assertIn("filename='js/admin_trash.js'", template)
        self.assertNotIn('<style', template.lower())
        self.assertNotIn('style=', template.lower())
        self.assertNotIn('|safe', template)
        self.assertNotIn('innerHTML', template)
        for forbidden in INLINE_EVENT_ATTRS + ('javascript:',):
            self.assertNotIn(forbidden, template.lower(), forbidden)

        script_tags = re.findall(r'<script\b[^>]*>', template, flags=re.IGNORECASE)
        self.assertTrue(script_tags)
        for tag in script_tags:
            self.assertIn('src=', tag)
        stripped = re.sub(r'<script\b[^>]*>\s*</script>', '', template, flags=re.IGNORECASE)
        self.assertNotIn('<script', stripped.lower())
        self.assertNotIn('http://', template)
        self.assertNotIn('https://', template)

        for anchor in (
            'id="adminTrashPage"', 'id="trashCountBadge"', 'id="trashListTitle"',
            'id="adminTrashNotice"', 'method="get"', 'action="/admin/projects/restore/{{ p.id }}"',
            'method="post"', 'action="/admin/project/delete/{{ p.id }}"',
            'data-confirm="true"', 'data-confirm-title="恢复项目"',
            'data-confirm-title="彻底删除项目"', 'data-confirm-danger="true"',
            'data-confirm-text=', 'data-confirm-label=', 'data-confirm-cancel=',
            '回收站为空', '当前没有被删除的项目', 'href="/admin/projects"',
        ):
            self.assertIn(anchor, template, anchor)

    def test_admin_trash_js_and_css_contract(self):
        js = TRASH_JS.read_text(encoding='utf-8')
        for forbidden in (
            'innerHTML', 'outerHTML', 'document.write', 'insertAdjacentHTML',
            'eval(', 'new Function', 'window.confirm(', 'window.alert(', 'window.prompt(',
            'alert(', 'prompt(',
        ):
            self.assertNotIn(forbidden, js, forbidden)
        self.assertNotRegex(js, r'(?<!UI\.)\bconfirm\s*\(')

        for keyword in (
            'window.UI.confirm', 'HTMLFormElement', 'nativeSubmit',
            'submitFormNatively', 'data-submitting', 'data-confirm-pending', 'aria-busy',
            'data-confirm', '#adminTrashPage form[data-confirm]',
            'getAttribute(\'data-confirm-title\')', 'getAttribute(\'data-confirm-text\')',
            'getAttribute(\'data-confirm-label\')', 'getAttribute(\'data-confirm-cancel\')',
            'getAttribute(\'data-confirm-danger\')', 'danger:',
            'confirmed !== true', 'adminTrashNotice', 'pageNotice',
            'textContent', 'window.addEventListener(\'pageshow\'',
        ):
            self.assertIn(keyword, js, keyword)

        css = TRASH_CSS.read_text(encoding='utf-8')
        for token in UI_COLORS:
            self.assertIn(token, css, token)
        self.assertIn(FONT_STACK, css)
        for keyword in (
            '.at-page', 'overflow-x: auto', ':focus-visible', 'prefers-reduced-motion',
            '@media (max-width: 900px)', '@media (max-width: 600px)',
            '@media (max-width: 390px)', 'min-height: 40px', 'min-height: 42px',
            'min-height: 44px', 'border-radius: var(--at-radius-md)',
            'border-radius: var(--at-radius-sm)',
        ):
            self.assertIn(keyword, css, keyword)
        for forbidden in ('fonts.googleapis.com', 'fonts.gstatic.com', '@import', 'http://', 'https://'):
            self.assertNotIn(forbidden, css, forbidden)

    # ---------- 权限 / 静态资源 ----------

    def test_engineer_and_visitor_are_redirected_from_admin_pages(self):
        for username in ('sm_engineer', 'sm_visitor'):
            client = self._login(username)
            for path in ('/admin/users', '/admin/projects/trash'):
                response = client.get(path, follow_redirects=False)
                self.assertEqual(
                    response.status_code, 302,
                    '%s 访问 %s 应被 admin_required 拒绝（302）' % (username, path),
                )
                location = response.headers.get('Location', '')
                self.assertTrue(
                    location.endswith('/home'),
                    '%s 访问 %s 应重定向到 /home，实际 %s' % (username, path, location),
                )
                response.close()

    def test_anonymous_redirects_to_login(self):
        client = self.app.test_client()
        for path in ('/admin/users', '/admin/projects/trash'):
            response = client.get(path, follow_redirects=False)
            self.assertEqual(response.status_code, 302)
            self.assertIn('/auth/login', response.headers.get('Location', ''))
            response.close()

    def test_static_assets_return_200(self):
        client = self.app.test_client()
        for path in (
            '/static/css/admin_users.css?v=20261223',
            '/static/js/admin_users.js?v=20261223',
            '/static/css/admin_trash.css?v=20261223',
            '/static/js/admin_trash.js?v=20261223',
        ):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            data = response.get_data()
            self.assertGreater(len(data), 500, path)
            response.close()


if __name__ == '__main__':
    unittest.main()

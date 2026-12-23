"""阶段 7 / F2：登录角色落地与全局导航信息架构回归测试。

覆盖：
1. 登录成功后的角色落地：admin → /home；engineer/visitor → /my_projects；
   未知角色保守回 /home；仍需首次改密的用户先去 /auth/change_password；
   工程师改密成功后落到 /my_projects；
2. 导航渲染：admin 有“经营总览 / 项目档案 / 标准文件库”，移除“常用文件”与全局“新增项目”；
   engineer 为“我的工作”（当前页 active + aria-current）且无“经营总览”；
   visitor 为“授权项目”，无“经营总览”与“签章”；品牌链接按角色指向落地页；
3. /admin/database 当前页“标准文件库”高亮、/seal/ 当前页“签章”高亮。

仅使用临时 SQLite 与合成用户；不读写生产数据库与真实上传目录，不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_nav -v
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
BASE_HTML = WEB_DIR / 'templates' / 'base.html'
NAV_RE = re.compile(r'<nav\b[\s\S]*?</nav>', re.IGNORECASE)
BRAND_HREF_RE = re.compile(r'<a class="navbar-brand" href="([^"]*)"')


def nav_of(html):
    """截取页面 <nav> 区块，避免把正文里的“新增项目”按钮误判为导航。"""
    match = NAV_RE.search(html)
    if not match:
        raise AssertionError('页面未找到 <nav> 区块')
    return match.group(0)


def nav_link(nav_html, href):
    """返回导航中 href 对应的 <a class="nav-link ...">...</a> 片段（不含品牌链接与下拉）。"""
    pattern = r'<a class="nav-link[^"]*" href="%s"[^>]*>[\s\S]*?</a>' % re.escape(href)
    match = re.search(pattern, nav_html)
    if not match:
        raise AssertionError('导航中未找到链接: %s' % href)
    return match.group(0)


class NavTest(unittest.TestCase):
    PASSWORD = 'NavRolePass123!'
    NEW_PASSWORD = 'NavRolePass456!'
    INITIAL_ADMIN_PASSWORD = 'NavInitAdmin-' + secrets.token_urlsafe(12)

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-nav-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'nav.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = cls.INITIAL_ADMIN_PASSWORD
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            for username, role in (
                ('nav_admin', 'admin'),
                ('nav_engineer', 'engineer'),
                ('nav_visitor', 'visitor'),
                ('nav_unknown', 'auditor'),
            ):
                user = User(username=username, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
            pending = User(username='nav_engineer_initial', role='engineer',
                           last_active_time=None)
            pending.set_password(cls.PASSWORD)
            db.session.add(pending)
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

    # ---------- 夹具 ----------
    def _login(self, username, password=None, expect=None):
        client = self.app.test_client()
        response = client.post(
            '/auth/login',
            data={'username': username, 'password': password or self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, '%s 登录未返回 302' % username)
        location = response.headers.get('Location', '')
        if expect is not None:
            self.assertTrue(
                location.endswith(expect),
                '%s 登录落地应为 %s，实际 %s' % (username, expect, location),
            )
        return client, location

    def _get_nav(self, client, path):
        response = client.get(path)
        self.assertEqual(response.status_code, 200, '%s 应返回 200' % path)
        html = response.get_data(as_text=True)
        response.close()
        return html, nav_of(html)

    # ---------- 登录落地 ----------
    def test_login_landing_by_role(self):
        for username, expected in (
            ('nav_admin', '/home'),
            ('nav_engineer', '/my_projects'),
            ('nav_visitor', '/my_projects'),
        ):
            self._login(username, expect=expected)

    def test_unknown_role_login_falls_back_to_home(self):
        self._login('nav_unknown', expect='/home')

    def test_bootstrap_admin_still_goes_to_change_password_first(self):
        with self.app.app_context():
            admin = User.query.filter_by(username='admin').first()
            admin.set_password(self.INITIAL_ADMIN_PASSWORD)
            admin.last_active_time = None
            db.session.commit()
        client, location = self._login(
            'admin', password=self.INITIAL_ADMIN_PASSWORD,
            expect='/auth/change_password')
        # 未改密前访问其它页面仍被拦截
        blocked = client.get('/home', follow_redirects=False)
        self.assertEqual(blocked.status_code, 302)
        self.assertIn('/auth/change_password', blocked.headers.get('Location', ''))

    def test_engineer_must_change_password_then_lands_on_my_projects(self):
        with self.app.app_context():
            pending = User.query.filter_by(username='nav_engineer_initial').first()
            pending.set_password(self.PASSWORD)
            pending.last_active_time = None
            db.session.commit()

        client, _ = self._login(
            'nav_engineer_initial', expect='/auth/change_password')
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
        self.assertTrue(
            changed.headers.get('Location', '').endswith('/my_projects'),
            changed.headers.get('Location'),
        )
        page = client.get('/my_projects')
        self.assertEqual(page.status_code, 200)
        page.close()

    # ---------- 导航渲染 ----------
    def test_admin_home_nav_overview_archive_and_standard_library(self):
        client, _ = self._login('nav_admin', expect='/home')
        _, nav = self._get_nav(client, '/home')

        self.assertIn('经营总览', nav)
        self.assertIn('项目档案', nav)
        self.assertIn('标准文件库', nav)
        self.assertIn('签章', nav)
        self.assertNotIn('常用文件', nav)
        self.assertNotIn('首页', nav)
        self.assertNotIn('新增项目', nav)
        self.assertNotIn('href="/project/add"', nav)

        brand = BRAND_HREF_RE.search(nav)
        self.assertIsNotNone(brand, '未找到品牌链接')
        self.assertEqual(brand.group(1), '/home')

        # 当前页（/home）高亮“经营总览”并标注 aria-current
        overview = nav_link(nav, '/home')
        self.assertIn('经营总览', overview)
        self.assertRegex(overview, r'class="[^"]*\bactive\b"')
        self.assertIn('aria-current="page"', overview)

        # “项目档案”指向 /my_projects，但当前不在该页，不应误标 active
        archive = nav_link(nav, '/my_projects')
        self.assertIn('项目档案', archive)
        self.assertNotIn('aria-current="page"', archive)

        # 管理员其它管理入口保留
        for label, href in (
            ('项目管理', '/admin/projects'),
            ('回收站', '/admin/projects/trash'),
            ('人员管理', '/admin/users'),
            ('运营管理', '/admin/operations'),
        ):
            self.assertIn(label, nav_link(nav, href))

    def test_engineer_nav_my_work_active_without_overview(self):
        client, _ = self._login('nav_engineer', expect='/my_projects')
        _, nav = self._get_nav(client, '/my_projects')

        self.assertIn('我的工作', nav)
        self.assertNotIn('经营总览', nav)
        self.assertNotIn('项目档案', nav)
        self.assertNotIn('授权项目', nav)
        self.assertNotIn('新增项目', nav)
        self.assertNotIn('href="/project/add"', nav)
        # 管理员入口不应出现（品牌“项目管理系统”含“项目管理”四字，故按链接判断）
        for href in ('/admin/projects', '/admin/projects/trash', '/admin/users', '/admin/operations'):
            self.assertNotIn('href="%s"' % href, nav)
        self.assertIn('标准文件库', nav)
        self.assertIn('签章', nav)

        brand = BRAND_HREF_RE.search(nav)
        self.assertEqual(brand.group(1), '/my_projects')

        work = nav_link(nav, '/my_projects')
        self.assertIn('我的工作', work)
        self.assertRegex(work, r'class="[^"]*\bactive\b"')
        self.assertIn('aria-current="page"', work)

    def test_visitor_nav_authorized_projects_without_overview_or_seal(self):
        client, _ = self._login('nav_visitor', expect='/my_projects')
        _, nav = self._get_nav(client, '/my_projects')

        self.assertIn('授权项目', nav)
        self.assertNotIn('经营总览', nav)
        self.assertNotIn('我的工作', nav)
        self.assertNotIn('项目档案', nav)
        self.assertNotIn('新增项目', nav)
        self.assertNotIn('href="/project/add"', nav)
        self.assertNotIn('签章', nav)
        self.assertNotIn('href="/seal/"', nav)
        for href in ('/admin/projects', '/admin/projects/trash', '/admin/users', '/admin/operations'):
            self.assertNotIn('href="%s"' % href, nav)
        self.assertIn('标准文件库', nav)

        brand = BRAND_HREF_RE.search(nav)
        self.assertEqual(brand.group(1), '/my_projects')

        mine = nav_link(nav, '/my_projects')
        self.assertIn('授权项目', mine)
        self.assertRegex(mine, r'class="[^"]*\bactive\b"')
        self.assertIn('aria-current="page"', mine)

    def test_database_page_marks_standard_library_current(self):
        client, _ = self._login('nav_admin', expect='/home')
        _, nav = self._get_nav(client, '/admin/database')

        database = nav_link(nav, '/admin/database')
        self.assertIn('标准文件库', database)
        self.assertRegex(database, r'class="[^"]*\bactive\b"')
        self.assertIn('aria-current="page"', database)
        # 当前不是经营总览页，不应高亮
        overview = nav_link(nav, '/home')
        self.assertNotIn('aria-current="page"', overview)

    def test_seal_page_marks_seal_current(self):
        client, _ = self._login('nav_admin', expect='/home')
        _, nav = self._get_nav(client, '/seal/')

        seal = nav_link(nav, '/seal/')
        self.assertIn('签章', seal)
        self.assertRegex(seal, r'class="[^"]*\bactive\b"')
        self.assertIn('aria-current="page"', seal)
        # 非当前页的标准文件库不应高亮
        database = nav_link(nav, '/admin/database')
        self.assertNotIn('aria-current="page"', database)

    def test_base_template_keeps_mobile_toggler_and_global_links_removed(self):
        base = BASE_HTML.read_text(encoding='utf-8')
        self.assertIn('class="navbar-toggler"', base)
        self.assertIn('data-bs-target="#navbarNav"', base)
        self.assertIn('aria-label="切换导航"', base)
        self.assertNotIn('href="/project/add"', base)
        self.assertNotIn('常用文件', base)
        # 通知、用户下拉与退出链接保持原逻辑
        self.assertIn('id="notifBell"', base)
        self.assertIn('href="/auth/change_password"', base)
        self.assertIn('href="/auth/logout"', base)
        self.assertIn('safeNotificationHref(n.link_ref)', base)


if __name__ == '__main__':
    unittest.main()

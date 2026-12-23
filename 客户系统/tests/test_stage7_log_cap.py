"""阶段 7 / F4 C10：项目工作台「操作日志」查询/渲染上限测试。

覆盖：
1. 超过上限（105 条）：路由只向模板传入最近 100 条、按时间倒序；页签计数显示总数 105，
   面板给出总数与截断提示；更早的 5 条不进入响应；渲染顺序为最新在前；
2. 恰好 100 条 / 3 条：全部显示、计数正确、不出现截断提示；0 条：保留空态与计数 0；
3. 同一时间戳以 id 倒序作为稳定次序；
4. 操作日志按 project_id 隔离，总数计数与截断也只统计本项目；
5. 访问规则保持既有口径：未登录 302 到登录页；创建者/其他工程师/管理员 200 可见日志；
   已关联访客 200 只读且不渲染日志页签；未关联访客 302 回首页。

使用临时 SQLite 与合成数据；不读写生产数据库与真实上传文件。
运行：cd 客户系统 && python -m unittest tests.test_stage7_log_cap -v
"""

import datetime
import os
import re
import tempfile
import unittest


class ProjectLogCapTest(unittest.TestCase):
    PASSWORD = 'LogCapPass123!'
    ITEM_PREFIX = 'LOGCAP-ITEM-'
    OTHER_PREFIX = 'LOGCAP-OTHER-'

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-logcap-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'logcap.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'logcap-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'logcap-test-initial-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False

        from web.app import create_app
        from web.extensions import db
        from web.models import Project, User

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            users = {}
            for key, role in (
                ('owner', 'engineer'),
                ('other', 'engineer'),
                ('admin', 'admin'),
                ('visitor', 'visitor'),
                ('visitor_unassigned', 'visitor'),
            ):
                user = User(username='logcap_%s' % key, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[key] = user
            db.session.flush()

            project = Project(name='操作日志上限测试项目', user_id=users['owner'].id, is_valid=1,
                              author='测试编制人')
            other_project = Project(name='操作日志上限测试另一项目', user_id=users['owner'].id,
                                    is_valid=1, author='测试编制人')
            db.session.add_all([project, other_project])
            db.session.flush()
            users['visitor'].visitor_projects_rel = [project]
            db.session.commit()
            cls.user_ids = {key: user.id for key, user in users.items()}
            cls.project_id = project.id
            cls.other_project_id = other_project.id

    @classmethod
    def tearDownClass(cls):
        from web.config import Config
        from web.extensions import db
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    # ---------- 夹具 ----------
    def setUp(self):
        from web.extensions import db
        from web.models import Log

        self.client = self.app.test_client()
        with self.app.app_context():
            Log.query.delete()
            db.session.commit()

    def _login(self, key):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={
            'username': 'logcap_%s' % key, 'password': self.PASSWORD,
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 302, '登录失败：%s' % key)

    def _create_logs(self, project_id, prefix, count, base=None):
        from web.extensions import db
        from web.models import Log

        base = base or datetime.datetime(2026, 1, 1, 8, 0, 0)
        with self.app.app_context():
            for i in range(count):
                db.session.add(Log(
                    project_id=project_id,
                    user='logcap_user_%03d' % i,
                    content='%s%03d' % (prefix, i),
                    time=base + datetime.timedelta(minutes=i),
                ))
            db.session.commit()

    def _get_detail(self, project_id=None):
        return self.client.get('/project/detail/%d' % (project_id or self.project_id))

    def _get_detail_with_context(self, project_id=None):
        """GET 详情页并捕获项目详情模板实际收到的上下文。"""
        from flask import template_rendered

        captured = []

        def record(sender, template, context, **extra):
            if template.name == 'project_detail.html':
                captured.append(context)

        template_rendered.connect(record, self.app)
        try:
            resp = self._get_detail(project_id)
        finally:
            template_rendered.disconnect(record, self.app)
        self.assertEqual(len(captured), 1, '应只渲染一次 project_detail.html')
        return resp, captured[0]

    def _log_tab_count(self, html):
        match = re.search(
            r'id="tab-logs".*?操作日志\s*<span class="wb-tab-count">\s*(\d+)\s*</span>',
            html, re.S,
        )
        self.assertIsNotNone(match, '未找到操作日志页签计数')
        return int(match.group(1))

    def _item(self, i):
        return '%s%03d' % (self.ITEM_PREFIX, i)

    # ---------- 上限、总数与提示 ----------
    def test_over_limit_returns_latest_100_with_total_and_hint(self):
        self._create_logs(self.project_id, self.ITEM_PREFIX, 105)
        self._login('owner')
        resp, context = self._get_detail_with_context()
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        # 路由上下文：只传最近 100 条（编号 104..005），总数单独为 105
        expected = [self._item(i) for i in range(104, 4, -1)]
        self.assertEqual(context['logs_total'], 105)
        self.assertEqual(len(context['logs']), 100)
        self.assertEqual([row.content for row in context['logs']], expected)
        self.assertTrue(all(row.project_id == self.project_id for row in context['logs']))

        # 页签计数使用总数，而不是截断后的列表长度
        self.assertEqual(self._log_tab_count(html), 105)
        # 明确的中文总数/截断提示
        self.assertIn('id="wbLogCapNote"', html)
        self.assertIn('共 105 条操作记录，仅显示最近 100 条。', html)

        # 最新 100 条进入响应且按时间倒序；更早 5 条（000..004）不进入响应
        self.assertEqual(html.count(self.ITEM_PREFIX), 100)
        for i in (104, 103, 100, 50, 5):
            self.assertIn(self._item(i), html)
        for i in range(5):
            self.assertNotIn(self._item(i), html)
        positions = [html.index(self._item(i)) for i in range(104, 4, -1)]
        self.assertEqual(positions, sorted(positions), '日志应按时间倒序渲染')
        self.assertNotIn('暂无操作日志', html)

    def test_exactly_100_shows_all_without_hint(self):
        self._create_logs(self.project_id, self.ITEM_PREFIX, 100)
        self._login('owner')
        resp, context = self._get_detail_with_context()
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        self.assertEqual(context['logs_total'], 100)
        self.assertEqual(len(context['logs']), 100)
        self.assertEqual(self._log_tab_count(html), 100)
        self.assertEqual(html.count(self.ITEM_PREFIX), 100)
        for i in range(100):
            self.assertIn(self._item(i), html)
        positions = [html.index(self._item(i)) for i in range(99, -1, -1)]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('仅显示最近', html)
        self.assertNotIn('wbLogCapNote', html)
        self.assertNotIn('暂无操作日志', html)

    def test_small_log_set_shows_all_without_hint(self):
        self._create_logs(self.project_id, self.ITEM_PREFIX, 3)
        self._login('owner')
        resp, context = self._get_detail_with_context()
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        self.assertEqual(context['logs_total'], 3)
        self.assertEqual(len(context['logs']), 3)
        self.assertEqual([row.content for row in context['logs']],
                         [self._item(2), self._item(1), self._item(0)])
        self.assertEqual(self._log_tab_count(html), 3)
        self.assertEqual(html.count(self.ITEM_PREFIX), 3)
        for i in (0, 1, 2):
            self.assertIn(self._item(i), html)
        self.assertNotIn('仅显示最近', html)
        self.assertNotIn('wbLogCapNote', html)
        self.assertNotIn('暂无操作日志', html)

    def test_empty_logs_keep_empty_state_and_zero_count(self):
        self._login('owner')
        resp, context = self._get_detail_with_context()
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        self.assertEqual(context['logs_total'], 0)
        self.assertEqual(context['logs'], [])
        self.assertEqual(self._log_tab_count(html), 0)
        self.assertIn('暂无操作日志', html)
        self.assertNotIn('仅显示最近', html)
        self.assertNotIn('wbLogCapNote', html)

    def test_same_timestamp_uses_id_desc_as_stable_tie_breaker(self):
        from web.extensions import db
        from web.models import Log

        same_time = datetime.datetime(2026, 2, 1, 9, 30, 0)
        with self.app.app_context():
            for i in range(3):
                db.session.add(Log(
                    project_id=self.project_id, user='tie_user',
                    content='%sTIE-%d' % (self.ITEM_PREFIX, i), time=same_time,
                ))
            db.session.commit()
        self._login('owner')
        resp, context = self._get_detail_with_context()
        self.assertEqual(resp.status_code, 200)
        # 同一时间戳下后写入（id 更大）的排在前，顺序确定
        self.assertEqual([row.content for row in context['logs']],
                         ['%sTIE-2' % self.ITEM_PREFIX,
                          '%sTIE-1' % self.ITEM_PREFIX,
                          '%sTIE-0' % self.ITEM_PREFIX])

    # ---------- 项目隔离 ----------
    def test_logs_and_total_are_isolated_by_project(self):
        self._create_logs(self.project_id, self.ITEM_PREFIX, 3)
        self._create_logs(self.other_project_id, self.OTHER_PREFIX, 130)
        self._login('owner')

        resp, context = self._get_detail_with_context()
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertEqual(context['logs_total'], 3)
        self.assertEqual(len(context['logs']), 3)
        self.assertEqual([row.content for row in context['logs']],
                         [self._item(2), self._item(1), self._item(0)])
        self.assertEqual(self._log_tab_count(html), 3)
        self.assertEqual(html.count(self.ITEM_PREFIX), 3)
        self.assertNotIn(self.OTHER_PREFIX, html)
        self.assertNotIn('仅显示最近', html)

        resp, context = self._get_detail_with_context(self.other_project_id)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertEqual(context['logs_total'], 130)
        self.assertEqual(len(context['logs']), 100)
        self.assertEqual([row.content for row in context['logs']],
                         ['%s%03d' % (self.OTHER_PREFIX, i) for i in range(129, 29, -1)])
        self.assertEqual(self._log_tab_count(html), 130)
        self.assertIn('共 130 条操作记录，仅显示最近 100 条。', html)
        self.assertEqual(html.count(self.OTHER_PREFIX), 100)
        self.assertNotIn(self.ITEM_PREFIX, html)

    # ---------- 权限/既有行为 ----------
    def test_access_rules_unchanged(self):
        self._create_logs(self.project_id, self.ITEM_PREFIX, 3)
        path = '/project/detail/%d' % self.project_id

        # 未登录：302 到登录页
        anonymous = self.app.test_client()
        resp = anonymous.get(path, follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/auth/login', resp.headers.get('Location', ''))

        # 项目创建者、其他工程师、管理员：200 且可见操作日志
        for key in ('owner', 'other', 'admin'):
            self._login(key)
            resp = self._get_detail()
            self.assertEqual(resp.status_code, 200, key)
            html = resp.get_data(as_text=True)
            self.assertIn('id="tab-logs"', html, key)
            self.assertEqual(self._log_tab_count(html), 3, key)
            self.assertIn(self._item(2), html, key)
            self.assertNotIn('仅显示最近', html, key)

        # 已关联访客：既有规则为只读且不渲染日志页签/日志内容
        self._login('visitor')
        resp = self._get_detail()
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertNotIn('id="tab-logs"', html)
        self.assertNotIn('id="panel-logs"', html)
        self.assertNotIn(self.ITEM_PREFIX, html)
        self.assertNotIn('仅显示最近', html)

        # 未关联访客：既有规则为 flash + 302 回首页
        self._login('visitor_unassigned')
        resp = self._get_detail()
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers.get('Location', '').endswith('/home'))


if __name__ == '__main__':
    unittest.main()

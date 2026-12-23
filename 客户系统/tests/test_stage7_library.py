"""阶段 7 / F3b：标准文件库（/admin/database）UI-001 统一回归测试。

覆盖：
1. 管理员页面：标题/说明/计数、关键词与类型/上传人筛选、语义表格与八列、
   查看/下载/删除按钮、上传模态框字段与文件类型选项、外链静态资源；
   保留既有路由与字段名，模板无内联脚本/样式/事件属性，动态文本走自动转义；
2. 工程师/访客只读访问：可查看下载两份文件，不出现上传入口与删除按钮；
   访客同样可以进入标准文件库；未登录跳转登录页；
3. 服务端筛选：?file_type= 与 ?upload_user= 只显示匹配文件，并保留选中态；
   组合筛选无结果时展示无匹配空态；客户端关键词无匹配提示容器默认 hidden；
4. 空库空态文案、查看/下载路由与下载计数、非管理员删除被拒绝；
5. 静态 JS/CSS 可访问，JS 不含 innerHTML 等不安全写入与原生确认框，
   CSS 含 UI-001 设计令牌、移动端断点、focus-visible 与减弱动效规则。

仅使用临时 SQLite 与临时标准文件目录；不读写生产数据库与真实上传目录，不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_library -v
"""

import datetime
import os
import re
import tempfile
import unittest
from pathlib import Path

PASSWORD = 'LibraryTestPass123!'

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
TEMPLATE_PATH = WEB_DIR / 'templates' / 'database.html'
JS_PATH = WEB_DIR / 'static' / 'js' / 'standard_library.js'
CSS_PATH = WEB_DIR / 'static' / 'css' / 'standard_library.css'


class StandardLibraryPageTest(unittest.TestCase):
    PASSWORD = PASSWORD

    SF1_FILENAME = '建筑防火标准.pdf'
    SF1_STANDARD = '建筑设计防火规范'
    SF1_TYPE = '国家标准'
    SF2_FILENAME = '专项政策汇编.docx'
    SF2_STANDARD = '工程咨询政策汇编'
    SF2_TYPE = '各类政策'

    @classmethod
    def setUpClass(cls):
        from web.config import Config

        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-library-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'library.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'library-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'library-test-initial-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False

        from web.app import create_app
        from web.extensions import db
        from web.models import StandardFile, User

        cls._StandardFile = StandardFile
        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        with cls.app.app_context():
            now = datetime.datetime.utcnow()
            users = {}
            for key, role in (('admin', 'admin'), ('engineer', 'engineer'), ('visitor', 'visitor')):
                user = User(username='lib_%s' % key, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[key] = user
            db.session.flush()

            os.makedirs(Config.STANDARD_FILES_FOLDER, exist_ok=True)
            with open(os.path.join(Config.STANDARD_FILES_FOLDER, 'lib-sf-1.pdf'), 'wb') as fh:
                fh.write(b'%PDF-1.4 synthetic test file')
            with open(os.path.join(Config.STANDARD_FILES_FOLDER, 'lib-sf-2.docx'), 'wb') as fh:
                fh.write(b'PK synthetic test docx')

            sf1 = StandardFile(
                filename=cls.SF1_FILENAME,
                standard_name=cls.SF1_STANDARD,
                version='2018',
                file_type=cls.SF1_TYPE,
                file_path='lib-sf-1.pdf',
                upload_time=datetime.datetime(2026, 12, 22, 10, 30),
                upload_user='lib_admin',
            )
            sf2 = StandardFile(
                filename=cls.SF2_FILENAME,
                standard_name=cls.SF2_STANDARD,
                version='2026版',
                file_type=cls.SF2_TYPE,
                file_path='lib-sf-2.docx',
                upload_time=datetime.datetime(2026, 12, 21, 9, 5),
                upload_user='lib_engineer',
            )
            db.session.add_all([sf1, sf2])
            db.session.commit()
            cls.ids = {
                'users': {key: user.id for key, user in users.items()},
                'sf1': sf1.id,
                'sf2': sf2.id,
            }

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

    # ---------- 辅助 ----------

    def _login_client(self, key):
        client = self.app.test_client()
        response = client.post(
            '/auth/login',
            data={'username': 'lib_%s' % key, 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, '登录失败：%s' % key)
        response.close()
        return client

    def _get_page(self, key, query=''):
        client = self._login_client(key)
        response = client.get('/admin/database' + query)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        response.close()
        return html

    def _tbody(self, html):
        start = html.index('id="standardFileBody"')
        end = html.index('</tbody>', start)
        return html[start:end]

    def _assert_common_shell(self, html):
        self.assertIn('<title>标准文件库</title>', html)
        self.assertIn('<h1>标准文件库</h1>', html)
        self.assertIn(
            '上传、检索并下载标准、定额与政策文件；所有登录用户可查看下载，管理员可上传与删除。',
            html,
        )
        self.assertIn('id="slResultCount"', html)
        self.assertIn('id="searchInput"', html)
        self.assertIn('for="searchInput"', html)
        self.assertIn('placeholder="搜索文件名、标准名称、上传人…"', html)
        self.assertIn('id="slFilterForm"', html)
        self.assertIn('method="get"', html)
        self.assertIn('action="/admin/database"', html)
        self.assertIn('name="file_type"', html)
        self.assertIn('name="upload_user"', html)
        self.assertIn('<option value="">全部文件类型</option>', html)
        self.assertIn('<option value="">全部上传人</option>', html)
        self.assertIn('id="standardFileBody"', html)
        self.assertIn('<caption', html)
        self.assertEqual(html.count('scope="col"'), 8)
        self.assertIn('/static/css/standard_library.css?v=20261223', html)
        self.assertIn('/static/js/standard_library.js?v=20261223', html)
        # 页面正文（<main> 内）由本模板渲染，不应含内联事件或原生确认框；
        # base.html 导航通知的旧内联属性不在此处断言（由 F1/assets 线统一处理）。
        main_html = html[html.index('<main'):html.index('</main>')]
        self.assertNotIn('onclick=', main_html)
        self.assertNotIn('onsubmit=', main_html)
        self.assertNotIn('onchange=', main_html)
        self.assertNotIn('return confirm(', main_html)
        self.assertNotIn('return confirm(', html)

    # ---------- 管理员视图 ----------

    def test_admin_page_renders_library_controls_and_files(self):
        html = self._get_page('admin')
        self._assert_common_shell(html)

        self.assertIn('共 2 份标准文件', html)
        self.assertIn('上传新文件', html)
        self.assertIn('data-bs-toggle="modal"', html)
        self.assertIn('data-bs-target="#uploadModal"', html)

        # 表格列标题与顺序
        for label in ('序号', '文件名称', '标准名称', '文件类型', '版本', '上传人', '上传时间', '操作'):
            self.assertIn('>%s</th>' % label, html)

        # 两份文件与排序（新上传在前）
        for text in (self.SF1_FILENAME, self.SF1_STANDARD, self.SF2_FILENAME, self.SF2_STANDARD):
            self.assertIn(text, html)
        self.assertIn('2026-12-22 10:30', html)
        self.assertIn('2026-12-21 09:05', html)
        tbody = self._tbody(html)
        self.assertLess(
            tbody.index('data-file-id="%d"' % self.ids['sf1']),
            tbody.index('data-file-id="%d"' % self.ids['sf2']),
        )

        # 查看 / 下载 / 删除按钮的路径、语义与可访问名称
        for key in ('sf1', 'sf2'):
            fid = self.ids[key]
            self.assertIn('href="/admin/database/view/%d"' % fid, tbody)
            self.assertIn('href="/admin/database/download/%d"' % fid, tbody)
            self.assertIn('data-delete-url="/admin/database/delete/%d"' % fid, tbody)
        self.assertIn('class="sl-btn sl-btn--ghost"', tbody)
        self.assertIn('class="sl-btn sl-btn--primary-soft"', tbody)
        self.assertIn('class="sl-btn sl-btn--danger js-delete"', tbody)
        self.assertIn('target="_blank" rel="noopener"', tbody)
        self.assertIn('data-filename="%s"' % self.SF1_FILENAME, tbody)
        self.assertIn('aria-label="查看 %s"' % self.SF1_FILENAME, tbody)
        self.assertIn('aria-label="下载 %s"' % self.SF1_FILENAME, tbody)
        self.assertIn('aria-label="删除 %s"' % self.SF1_FILENAME, tbody)
        # 删除必须是 button，不得保留旧的 GET 锚点删除
        self.assertNotIn('href="/admin/database/delete/', html)
        self.assertIn('<button type="button" class="sl-btn sl-btn--danger js-delete"', tbody)

        # 无匹配提示容器默认 hidden，且带真实 colspan=8 空态行
        self.assertRegex(tbody, r'<tr class="sl-empty-row" id="slSearchEmpty" hidden>')
        self.assertIn('colspan="8"', tbody)
        self.assertIn('没有匹配的标准文件，试试更换关键词或筛选条件。', tbody)

        # 上传模态框
        self.assertIn('id="uploadModal"', html)
        self.assertIn('aria-labelledby="uploadModalLabel"', html)
        self.assertIn('id="uploadModalLabel"', html)
        self.assertIn('aria-label="关闭"', html)
        self.assertIn('id="libraryUploadForm"', html)
        self.assertIn('action="/admin/database/upload"', html)
        self.assertIn('enctype="multipart/form-data"', html)
        for field in ('name="standard_name"', 'name="version"', 'name="file_type"', 'name="file"'):
            self.assertIn(field, html)
        for field_id in ('standardName', 'version', 'fileType', 'libraryFile'):
            self.assertIn('id="%s"' % field_id, html)
            self.assertIn('for="%s"' % field_id, html)
        self.assertIn('accept=".pdf,.doc,.docx,.xls,.xlsx,.txt"', html)
        for option in ('建设标准', '国家标准', '地方标准', '各类政策', '常用定额'):
            self.assertIn('<option value="%s">%s</option>' % (option, option), html)
        self.assertIn('id="libraryUploadForm"', html)
        self.assertGreaterEqual(html.count('required'), 4)

    # ---------- 工程师 / 访客只读视图 ----------

    def test_engineer_and_visitor_can_view_and_download_without_admin_controls(self):
        for key in ('engineer', 'visitor'):
            with self.subTest(role=key):
                html = self._get_page(key)
                self._assert_common_shell(html)
                self.assertIn('共 2 份标准文件', html)

                for text in (self.SF1_FILENAME, self.SF1_STANDARD,
                             self.SF2_FILENAME, self.SF2_STANDARD):
                    self.assertIn(text, html)
                for file_key in ('sf1', 'sf2'):
                    fid = self.ids[file_key]
                    self.assertIn('href="/admin/database/view/%d"' % fid, html)
                    self.assertIn('href="/admin/database/download/%d"' % fid, html)

                for forbidden in (
                    'id="uploadModal"', 'data-delete-url', 'js-delete', '上传新文件',
                    'data-bs-target="#uploadModal"', 'action="/admin/database/upload"',
                    'libraryUploadForm', 'data-bs-toggle="modal"',
                ):
                    self.assertNotIn(forbidden, html, '%s 不应出现 %s' % (key, forbidden))

    def test_anonymous_access_redirects_to_login(self):
        client = self.app.test_client()
        response = client.get('/admin/database', follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/auth/login', response.headers.get('Location', ''))
        response.close()

    # ---------- 服务端筛选 / 空态 ----------

    def test_server_side_filters_narrow_list_and_keep_selection(self):
        by_type = self._get_page('admin', '?file_type=' + self.SF1_TYPE)
        self.assertIn('共 1 份标准文件', by_type)
        tbody = self._tbody(by_type)
        self.assertIn(self.SF1_FILENAME, tbody)
        self.assertNotIn(self.SF2_FILENAME, tbody)
        self.assertRegex(by_type, r'<option value="%s"\s+selected>' % re.escape(self.SF1_TYPE))
        # 下拉选项仍由全部文件汇总而来
        self.assertIn('<option value="%s"' % self.SF2_TYPE, by_type)

        by_user = self._get_page('admin', '?upload_user=lib_engineer')
        self.assertIn('共 1 份标准文件', by_user)
        tbody = self._tbody(by_user)
        self.assertIn(self.SF2_FILENAME, tbody)
        self.assertNotIn(self.SF1_FILENAME, tbody)
        self.assertRegex(by_user, r'<option value="lib_engineer"\s+selected>')

        combined = self._get_page(
            'admin', '?file_type=%s&upload_user=lib_engineer' % self.SF1_TYPE)
        self.assertIn('共 0 份标准文件', combined)
        tbody = self._tbody(combined)
        self.assertNotIn(self.SF1_FILENAME, tbody)
        self.assertNotIn(self.SF2_FILENAME, tbody)
        self.assertIn('没有匹配的标准文件，试试更换关键词或筛选条件。', tbody)
        self.assertIn('href="/admin/database"', tbody)
        self.assertIn('sl-table--empty', combined)
        self.assertRegex(tbody, r'<tr class="sl-empty-row" id="slSearchEmpty" hidden>')

        # 服务端未定义的 keyword 参数不应被当作筛选（模板也不伪造该字段）
        ignored = self._get_page('admin', '?keyword=不存在的关键词')
        self.assertIn('共 2 份标准文件', ignored)
        self.assertIn(self.SF1_FILENAME, ignored)
        self.assertIn(self.SF2_FILENAME, ignored)

    def test_empty_library_copy_rendered_by_template(self):
        from flask import render_template

        with self.app.test_request_context('/admin/database'):
            admin_html = render_template(
                'database.html', files=[], file_types=[], upload_users=[],
                selected_file_type='', selected_upload_user='', role='admin',
            )
        self.assertIn('暂无标准文件；管理员可上传第一份标准文件。', admin_html)
        self.assertIn('共 0 份标准文件', admin_html)
        self.assertIn('id="slSearchEmpty"', admin_html)
        self.assertIn('sl-table--empty', admin_html)
        self.assertIn('id="uploadModal"', admin_html)

    # ---------- 既有路由与权限边界保留 ----------

    def test_view_download_and_non_admin_delete_are_unchanged(self):
        client = self._login_client('engineer')
        view_resp = client.get('/admin/database/view/%d' % self.ids['sf1'])
        self.assertEqual(view_resp.status_code, 200)
        self.assertIn('inline', view_resp.headers.get('Content-Disposition', ''))
        view_resp.close()

        download_resp = client.get('/admin/database/download/%d' % self.ids['sf1'])
        self.assertEqual(download_resp.status_code, 200)
        self.assertIn('attachment', download_resp.headers.get('Content-Disposition', ''))
        download_resp.close()

        with self.app.app_context():
            from web.extensions import db
            sf1 = db.session.get(self._StandardFile, self.ids['sf1'])
            self.assertGreaterEqual(sf1.download_count or 0, 2)

        # 工程师/访客删除：后端 admin_required 拦截（重定向），数据不被删除
        for key in ('engineer', 'visitor'):
            other = self._login_client(key)
            resp = other.get('/admin/database/delete/%d' % self.ids['sf2'], follow_redirects=False)
            self.assertEqual(resp.status_code, 302, '%s 不应能删除标准文件' % key)
            resp.close()
        with self.app.app_context():
            from web.extensions import db
            self.assertIsNotNone(db.session.get(self._StandardFile, self.ids['sf2']))

    # ---------- 模板 / JS / CSS 静态检查 ----------

    def test_template_has_no_inline_script_style_or_handlers(self):
        template = TEMPLATE_PATH.read_text(encoding='utf-8')

        self.assertIn('{% extends "base.html" %}', template)
        self.assertIn('{% block title %}标准文件库{% endblock %}', template)
        self.assertIn("filename='css/standard_library.css'", template)
        self.assertIn("filename='js/standard_library.js'", template)
        self.assertIn('?v=20261223', template)
        self.assertNotIn('<style', template.lower())
        self.assertNotIn('|safe', template)
        self.assertNotIn('innerHTML', template)
        self.assertNotIn('name="keyword"', template)
        self.assertNotIn('name="q"', template)

        for forbidden in ('window.confirm', 'return confirm(', 'alert(', 'prompt(', 'javascript:'):
            self.assertNotIn(forbidden, template, forbidden)

        handler_attrs = re.findall(r'\son[a-z]+\s*=', template, flags=re.IGNORECASE)
        self.assertEqual(handler_attrs, [], '模板不应含内联事件属性：%s' % handler_attrs)

        script_tags = re.findall(r'<script\b[^>]*>', template, flags=re.IGNORECASE)
        self.assertTrue(script_tags, '模板应通过外链加载 standard_library.js')
        for tag in script_tags:
            self.assertIn('src=', tag)
        stripped = re.sub(r'<script\b[^>]*>\s*</script>', '', template, flags=re.IGNORECASE)
        self.assertNotIn('<script', stripped.lower())

        self.assertNotIn('http://', template)
        self.assertNotIn('https://', template)
        self.assertNotIn('src="/static/js/standard_library.js"', template)

        for expected in (
            'id="searchInput"', 'id="fileTypeFilter"', 'id="uploadUserFilter"',
            'id="slResultCount"', 'id="slSearchEmpty"', 'id="standardFileBody"',
            'id="uploadModal"', 'id="libraryUploadForm"', 'id="uploadModalLabel"',
            'aria-labelledby="uploadModalLabel"', 'aria-label="关闭"',
            'data-bs-toggle="modal"', 'data-bs-target="#uploadModal"',
            'action="/admin/database"', 'action="/admin/database/upload"',
            'enctype="multipart/form-data"', 'name="standard_name"', 'name="version"',
            'name="file_type"', 'name="upload_user"', 'name="file"',
            'accept=".pdf,.doc,.docx,.xls,.xlsx,.txt"',
            'data-delete-url="/admin/database/delete/{{ file.id }}"',
            'data-filename="{{ file.filename }}"',
            'href="/admin/database/view/{{ file.id }}"',
            'href="/admin/database/download/{{ file.id }}"',
            '暂无标准文件；管理员可上传第一份标准文件。',
            '没有匹配的标准文件，试试更换关键词或筛选条件。',
        ):
            self.assertIn(expected, template, expected)

        for option in ('建设标准', '国家标准', '地方标准', '各类政策', '常用定额'):
            self.assertIn('<option value="%s">%s</option>' % (option, option), template)

    def test_static_js_is_dom_safe_and_uses_shared_confirm(self):
        js = JS_PATH.read_text(encoding='utf-8')

        for forbidden in (
            'innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write',
            'eval(', 'new Function', 'window.confirm(', 'window.alert(',
            'window.prompt(', 'javascript:',
        ):
            self.assertNotIn(forbidden, js, forbidden)

        for keyword in (
            'searchInput', 'standardFileBody', 'slResultCount', 'slSearchEmpty',
            'js-delete', 'data-delete-url', 'data-filename', 'libraryUploadForm',
            'window.UI.confirm', 'await ', 'window.location.assign(deleteUrl)',
            'aria-busy', 'textContent', 'toLocaleLowerCase', 'trim()', 'hidden',
            'sl-table--empty', '上传中…', '删除标准文件？', '将删除「', '删除后不可恢复。',
            'confirmText: \'删除\'', 'cancelText: \'取消\'', 'danger: true',
            'button.focus()', "event.key === 'Enter'", 'event.preventDefault()',
        ):
            self.assertIn(keyword, js, keyword)

        # 保留“UI 未就绪时保守不执行”的防线
        self.assertIn('typeof ui.confirm !== \'function\'', js)
        self.assertIn('return;', js)

    def test_static_css_tokens_responsive_and_reduced_motion(self):
        css = CSS_PATH.read_text(encoding='utf-8')

        for token in ('#1E3A5F', '#2563EB', '#059669', '#F8FAFC', '#FFFFFF',
                      '#0F172A', '#475569', '#E4E7EB', '#DC2626'):
            self.assertIn(token, css, token)

        self.assertIn(
            '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif', css)
        self.assertIn('.sl-page', css)
        self.assertIn('.sl-modal', css)
        self.assertIn('overflow-x: auto', css)
        self.assertIn('-webkit-overflow-scrolling: touch', css)
        self.assertIn('min-width: 1120px', css)
        self.assertIn('@media (max-width: 768px)', css)
        self.assertIn('@media (max-width: 390px)', css)
        self.assertIn('prefers-reduced-motion', css)
        self.assertIn(':focus-visible', css)
        self.assertIn('.sl-table--empty', css)
        self.assertIn('min-height: 44px', css)

        for forbidden in ('fonts.googleapis.com', 'fonts.gstatic.com', '@import',
                          'http://', 'https://'):
            self.assertNotIn(forbidden, css, forbidden)

    def test_static_assets_served(self):
        client = self.app.test_client()
        for path in ('/static/css/standard_library.css', '/static/js/standard_library.js'):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertGreater(len(response.get_data()), 0, path)
            response.close()


if __name__ == '__main__':
    unittest.main()

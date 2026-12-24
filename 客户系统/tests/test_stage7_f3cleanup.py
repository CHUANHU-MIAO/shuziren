"""阶段 7 F3c 收尾清理回归测试（文件查看页 / 计算器 JS 外迁 / 共享财务模态换肤）。

覆盖：
1. file_viewer（仅由 GET /files/<project_id> 渲染）：
   - 模板不再包含 officeapps.live.com 或任何外部链接；Office 类型只显示本地下载提示
     “Office 文件在线预览暂未启用，请下载后查看”与正确的 /files/download/<pid>/<name> 链接；
   - PDF / 图片 / TXT / HTML 通过本地 /files/raw/<pid>/<name> 内联预览（HTML 禁止脚本）；
   - 文件列表使用真实项目文件与正确下载/查看链接；无效 file 参数 404；
   - 匿名跳登录、未授权访客 403（R1 回归）：查看页、raw、download 口径一致；
   - 查看页样式已移到本地 static/css/file_viewer.css，无内联 <style> 与外部资源。
2. 计算器内联 JS 迁出：
   - 4 个计算器页渲染结果只加载本地静态脚本，顺序为（财务）模式常量 → 共享 JS → 页内逻辑，
     （能耗）Chart.js → 能耗脚本；财务选择页无脚本；
   - 7 个 static/js/calculator/*.js 通过 node --check（无 node 时跳过并如实报告）；
   - 共享财务模态带 calc-fin-modal 作用域类只在财务一般/专项债页出现。
3. 共享财务模态皮肤：
   - calculator_skin.css?v=20261224 被财务页引用，包含 .calc-fin-modal 作用域规则；
     原计算器模板内联 <style> 未改动由 test_stage7_calculator_skin 守护。

仅使用临时 SQLite 与临时上传目录，不读取生产数据库，不访问外网。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_f3cleanup -v
"""

import datetime
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import Project, User

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
TEMPLATES_DIR = WEB_DIR / 'templates'
STATIC_DIR = WEB_DIR / 'static'
CALC_JS_DIR = STATIC_DIR / 'js' / 'calculator'
CALC_JS_VERSION = '20261224'

OFFICE_MESSAGE = 'Office 文件在线预览暂未启用，请下载后查看'
OFFICE_EXTS = ('.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx')


class _IsolatedAppMixin:
    """临时 SQLite / 上传目录 / 随机口令的隔离 Flask app。"""

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-f3clean-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + cls._tempdir.name.replace('\\', '/') + '/f3clean.db')
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'F3CleanInit-' + secrets.token_urlsafe(12)
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()


class FileViewerCleanupTest(_IsolatedAppMixin, unittest.TestCase):
    PASSWORD = 'F3CleanPass123!'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            owner = User(username='fv_owner', role='engineer', last_active_time=now)
            owner.set_password(cls.PASSWORD)
            other = User(username='fv_other', role='engineer', last_active_time=now)
            other.set_password(cls.PASSWORD)
            visitor_ok = User(username='fv_visitor_ok', role='visitor', last_active_time=now)
            visitor_ok.set_password(cls.PASSWORD)
            visitor_no = User(username='fv_visitor_no', role='visitor', last_active_time=now)
            visitor_no.set_password(cls.PASSWORD)
            admin = User(username='fv_admin', role='admin', last_active_time=now)
            admin.set_password(cls.PASSWORD)
            db.session.add_all([owner, other, visitor_ok, visitor_no, admin])
            db.session.flush()

            project_a = Project(name='F3c 文件查看项目 A', user_id=owner.id, is_valid=1)
            project_b = Project(name='F3c 文件查看项目 B', user_id=owner.id, is_valid=1)
            db.session.add_all([project_a, project_b])
            db.session.flush()
            visitor_ok.visitor_projects_rel = [project_a]
            db.session.commit()
            cls.project_a_id = project_a.id
            cls.project_b_id = project_b.id

        cls.files_a = {
            'report.pdf': b'%PDF-1.4 synthetic pdf',
            'diagram.png': b'\x89PNG\r\n\x1a\n' + b'synthetic png',
            'notes.txt': '本地文本预览'.encode('utf-8'),
            'page.html': b'<html><body><script>window.parent.pwned=1;</script>html preview</body></html>',
            'archive.zip': b'PK\x03\x04 synthetic zip',
            'hazard.svg': b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        }
        for name, data in cls.files_a.items():
            cls._make_file(cls.project_a_id, name, data)
        for ext in OFFICE_EXTS:
            cls._make_file(cls.project_a_id, 'office%s' % ext, b'synthetic office %s' % ext.encode())
        cls._make_file(cls.project_b_id, 'secret.txt', b'project b secret')

    @classmethod
    def _make_file(cls, project_id, filename, content):
        folder = os.path.join(Config.UPLOAD_FOLDER, str(project_id))
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, filename), 'wb') as handle:
            handle.write(content)

    def setUp(self):
        self.client = self.app.test_client()

    def _login(self, username):
        response = self.client.post(
            '/auth/login',
            data={'username': username, 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        response.close()

    # ------------------------------------------------------------------
    # 权限回归（R1 口径）：未登录跳转、未授权访客 403、授权访客只读可看
    # ------------------------------------------------------------------
    def test_anonymous_and_unauthorized_cannot_view_raw_or_download(self):
        pid_a, pid_b = self.project_a_id, self.project_b_id
        for url in (
            '/files/%d' % pid_a,
            '/files/%d?file=report.pdf' % pid_a,
            '/files/raw/%d/report.pdf' % pid_a,
            '/files/download/%d/report.pdf' % pid_a,
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn('/auth/login', response.headers.get('Location', ''), url)
            response.close()

        self._login('fv_visitor_no')
        for url in (
            '/files/%d' % pid_a,
            '/files/%d?file=report.pdf' % pid_a,
            '/files/raw/%d/report.pdf' % pid_a,
            '/files/download/%d/report.pdf' % pid_a,
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 403, url)
            self.assertNotIn(b'synthetic pdf', response.get_data(), url)
            response.close()

        self._login('fv_visitor_ok')
        viewer = self.client.get('/files/%d?file=report.pdf' % pid_a)
        self.assertEqual(viewer.status_code, 200)
        viewer.close()
        raw = self.client.get('/files/raw/%d/report.pdf' % pid_a)
        self.assertEqual(raw.status_code, 200)
        raw.close()
        download = self.client.get('/files/download/%d/report.pdf' % pid_a)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.get_data(), self.files_a['report.pdf'])
        download.close()
        denied = self.client.get('/files/%d' % pid_b)
        self.assertEqual(denied.status_code, 403)
        denied.close()
        denied_raw = self.client.get('/files/raw/%d/secret.txt' % pid_b)
        self.assertEqual(denied_raw.status_code, 403)
        denied_raw.close()

    def test_authenticated_engineer_can_open_viewer_list(self):
        self._login('fv_other')
        response = self.client.get('/files/%d' % self.project_a_id)
        self.assertEqual(response.status_code, 200)
        response.close()

    # ------------------------------------------------------------------
    # 模板 / 页面内容
    # ------------------------------------------------------------------
    def test_file_list_uses_real_project_files_and_valid_links(self):
        self._login('fv_owner')
        pid = self.project_a_id
        response = self.client.get('/files/%d' % pid)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        response.close()

        self.assertNotIn('officeapps.live.com', html)
        self.assertNotIn('http://', html)
        self.assertNotIn('https://', html)
        self.assertNotIn('/admin/database', html)
        self.assertIn('/static/css/file_viewer.css?v=20261224', html)
        self.assertIn('vendor/bootstrap/5.3.2/css/bootstrap.min.css', html)
        self.assertIn('vendor/bootstrap-icons/1.11.3/font/bootstrap-icons.min.css', html)
        for name in list(self.files_a) + ['office.docx', 'office.pptx']:
            self.assertIn(name, html, '文件列表缺少项目文件: %s' % name)
        self.assertIn('href="/files/download/%d/report.pdf"' % pid, html)
        self.assertIn('href="/files/%d?file=report.pdf"' % pid, html)
        self.assertIn('href="/project/detail/%d"' % pid, html)
        self.assertIn('report.pdf', html)
        self.assertIn('notes.txt', html)

        # 无效 file 参数与跨项目文件名不泄露任何内容
        for bad in ('missing.pdf', '../%d/secret.txt' % self.project_b_id, 'secret.txt', '..%2Fsecret.txt'):
            denied = self.client.get('/files/%d' % pid, query_string={'file': bad})
            self.assertEqual(denied.status_code, 404, bad)
            self.assertNotIn('project b secret', denied.get_data(as_text=True), bad)
            denied.close()

    def test_office_files_show_local_download_notice_only(self):
        self._login('fv_owner')
        pid = self.project_a_id
        for ext in OFFICE_EXTS:
            name = 'office%s' % ext
            response = self.client.get('/files/%d' % pid, query_string={'file': name})
            self.assertEqual(response.status_code, 200, name)
            html = response.get_data(as_text=True)
            response.close()
            self.assertIn(OFFICE_MESSAGE, html, name)
            self.assertIn('href="/files/download/%d/%s"' % (pid, name), html, name)
            self.assertNotIn('officeapps.live.com', html, name)
            self.assertNotIn('http://', html, name)
            self.assertNotIn('https://', html, name)
            self.assertNotIn('<iframe', html, '%s 不应再内嵌预览' % name)
            self.assertNotIn('/files/raw/', html, '%s 不应走 raw 内联' % name)

    def test_pdf_image_txt_html_local_inline_preview_preserved(self):
        self._login('fv_owner')
        pid = self.project_a_id

        pdf = self.client.get('/files/%d' % pid, query_string={'file': 'report.pdf'})
        self.assertEqual(pdf.status_code, 200)
        pdf_html = pdf.get_data(as_text=True)
        pdf.close()
        self.assertIn('<iframe src="/files/raw/%d/report.pdf" title="report.pdf"></iframe>' % pid, pdf_html)
        self.assertIn('href="/files/download/%d/report.pdf"' % pid, pdf_html)
        self.assertNotIn(OFFICE_MESSAGE, pdf_html)
        self.assertNotIn('officeapps', pdf_html)

        image = self.client.get('/files/%d' % pid, query_string={'file': 'diagram.png'})
        self.assertEqual(image.status_code, 200)
        image_html = image.get_data(as_text=True)
        image.close()
        self.assertIn('<img src="/files/raw/%d/diagram.png" alt="diagram.png">' % pid, image_html)
        self.assertNotIn('<iframe', image_html)

        txt = self.client.get('/files/%d' % pid, query_string={'file': 'notes.txt'})
        self.assertEqual(txt.status_code, 200)
        txt_html = txt.get_data(as_text=True)
        txt.close()
        self.assertIn('<iframe src="/files/raw/%d/notes.txt" title="notes.txt"></iframe>' % pid, txt_html)

        html_preview = self.client.get('/files/%d' % pid, query_string={'file': 'page.html'})
        self.assertEqual(html_preview.status_code, 200)
        html_html = html_preview.get_data(as_text=True)
        html_preview.close()
        self.assertIn(
            '<iframe src="/files/raw/%d/page.html" title="page.html" sandbox=""></iframe>' % pid,
            html_html, '上传的 HTML 只能在无脚本沙箱 iframe 中预览')
        self.assertIn('sandbox=""', html_html)

    def test_unsupported_type_shows_download_placeholder(self):
        self._login('fv_owner')
        pid = self.project_a_id
        response = self.client.get('/files/%d' % pid, query_string={'file': 'archive.zip'})
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        response.close()
        self.assertIn('暂不支持在线预览此文件类型', html)
        self.assertIn('href="/files/download/%d/archive.zip"' % pid, html)
        self.assertNotIn('<iframe', html)
        self.assertNotIn('<img', html)
        self.assertNotIn('officeapps', html)

    # ------------------------------------------------------------------
    # raw 内联预览端点：权限与下载一致；只允许白名单类型内联
    # ------------------------------------------------------------------
    def test_raw_endpoint_serves_only_allowlisted_types_inline(self):
        self._login('fv_owner')
        pid = self.project_a_id
        expectations = {
            'report.pdf': ('application/pdf', self.files_a['report.pdf']),
            'diagram.png': ('image/png', self.files_a['diagram.png']),
            'notes.txt': ('text/plain', self.files_a['notes.txt']),
            'page.html': ('text/html', self.files_a['page.html']),
        }
        for name, (content_type, data) in expectations.items():
            response = self.client.get('/files/raw/%d/%s' % (pid, name))
            self.assertEqual(response.status_code, 200, name)
            self.assertIn(content_type, response.headers.get('Content-Type', ''), name)
            self.assertEqual(response.get_data(), data, name)
            self.assertNotIn('attachment', (response.headers.get('Content-Disposition') or '').lower(), name)
            self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff', name)
            if name.endswith('.html'):
                self.assertEqual(response.headers.get('Content-Security-Policy'), 'sandbox')
            response.close()

        for name in ('office.docx', 'office.xlsx', 'office.ppt', 'archive.zip', 'hazard.svg', 'missing.txt'):
            denied = self.client.get('/files/raw/%d/%s' % (pid, name))
            self.assertEqual(denied.status_code, 404, name)
            denied.close()

    # ------------------------------------------------------------------
    # 静态契约：模板无外链/无内联样式/无旧 admin 链接；CSS 本地可服务
    # ------------------------------------------------------------------
    def test_file_viewer_template_and_css_static_contract(self):
        source = (TEMPLATES_DIR / 'file_viewer.html').read_text(encoding='utf-8')
        self.assertNotIn('officeapps', source.lower())
        self.assertNotIn('view.officeapps', source)
        self.assertNotRegex(source, r'https?://')
        self.assertNotIn('<style', source)
        self.assertNotIn('style=', source)
        self.assertNotIn('<script', source)
        self.assertNotIn('/admin/database', source)
        self.assertNotIn('request.host_url', source)
        self.assertIn(OFFICE_MESSAGE, source)
        for token in (
            "url_for('files.raw', project_id=project.id, filename=selected_file.name)",
            "url_for('files.download', project_id=project.id, filename=selected_file.name)",
            "url_for('files.file_viewer', project_id=project.id, file=f.name)",
            "url_for('projects.project_detail', project_id=project.id)",
            "url_for('static', filename='css/file_viewer.css')",
        ):
            self.assertIn(token, source, 'file_viewer.html 缺少本地链接: %s' % token)

        css_path = STATIC_DIR / 'css' / 'file_viewer.css'
        self.assertTrue(css_path.is_file(), '缺少 static/css/file_viewer.css')
        css = css_path.read_text(encoding='utf-8')
        for token in ('.viewer-header', '.viewer-body', '.unsupported-msg', '.office-notice',
                      '.file-list', '#1E3A5F', 'prefers-reduced-motion: reduce', ':focus-visible'):
            self.assertIn(token, css, 'file_viewer.css 缺少约定: %s' % token)
        for forbidden in ('http://', 'https://', 'url(', '@import', '@font-face'):
            self.assertNotIn(forbidden, css, 'file_viewer.css 不应包含外链/远程字体: %s' % forbidden)

        response = self.client.get('/static/css/file_viewer.css')
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/css', response.headers.get('Content-Type', ''))
        self.assertEqual(response.get_data(as_text=True).replace('\r\n', '\n'), css)
        response.close()

    def test_file_routes_are_registered_without_changing_admin_database_routes(self):
        rules = {rule.rule: rule.endpoint for rule in self.app.url_map.iter_rules()}
        self.assertEqual(rules.get('/files/<int:project_id>'), 'files.file_viewer')
        self.assertEqual(rules.get('/files/raw/<int:project_id>/<filename>'), 'files.raw')
        self.assertEqual(rules.get('/files/download/<int:project_id>/<filename>'), 'files.download')
        # 标准文件库接口不变（不把项目查看页的下载链接指到管理员数据库接口）
        self.assertEqual(rules.get('/admin/database/view/<int:file_id>'), 'admin.database_view')
        self.assertEqual(rules.get('/admin/database/raw/<int:file_id>'), 'admin.database_raw')
        self.assertEqual(rules.get('/admin/database/download/<int:file_id>'), 'admin.database_download')


class CalculatorCleanupTest(_IsolatedAppMixin, unittest.TestCase):
    PASSWORD = 'F3CalcPass123!'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            owner = User(username='calc_owner', role='engineer', last_active_time=now)
            owner.set_password(cls.PASSWORD)
            db.session.add(owner)
            db.session.flush()
            project = Project(name='F3c 计算器静态页测试项目', user_id=owner.id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.project_id = project.id

    def setUp(self):
        self.client = self.app.test_client()
        response = self.client.post(
            '/auth/login', data={'username': 'calc_owner', 'password': self.PASSWORD},
            follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        response.close()

    def _page(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        html = response.get_data(as_text=True)
        response.close()
        return html

    def _script_tags(self, html):
        return re.findall(r'<script\b([^>]*)>([\s\S]*?)</script>', html, flags=re.I)

    def test_rendered_pages_load_local_static_scripts_in_expected_order(self):
        pid = self.project_id
        expected = {
            '/project/%d/investment' % pid: [
                'js/calculator/investment_estimate.js',
            ],
            '/project/%d/finance/normal' % pid: [
                'js/calculator/finance_normal_mode.js',
                'js/calculator/finance_shared.js',
                'js/calculator/finance_normal.js',
            ],
            '/project/%d/finance/bond' % pid: [
                'js/calculator/finance_bond_mode.js',
                'js/calculator/finance_shared.js',
                'js/calculator/finance_bond.js',
            ],
            '/project/%d/energy' % pid: [
                'vendor/chart.js/4.4.1/chart.umd.min.js',
                'js/calculator/energy_estimate.js',
            ],
            '/project/%d/finance' % pid: [],
        }
        forbidden_inline = ('function saveInvestmentData', 'function saveData()',
                            'function exportAllData()', 'FINANCE_MODE', 'ENERGY_COLORS',
                            'function generateCashFlowTable', 'function saveEnergyData')
        for path, scripts in expected.items():
            html = self._page(path)
            tags = self._script_tags(html)
            srcs = []
            for attrs, body in tags:
                self.assertNotRegex(attrs, r'\b(?:defer|async)\b', path)
                match = re.search(r'\bsrc="([^"]+)"', attrs)
                if match:
                    srcs.append(match.group(1))
                else:
                    # base.html 自带站内通知的内联脚本不在本批迁移范围；
                    # 这里只保证计算器逻辑没有残留在任意内联 <script> 中。
                    for token in forbidden_inline:
                        self.assertNotIn(token, body, '%s 仍含内联计算逻辑: %s' % (path, token))
            calc_srcs = [s for s in srcs if '/static/js/calculator/' in s or 'js/calculator/' in s]
            expected_calc = [s for s in scripts if s.startswith('js/calculator/')]
            self.assertEqual(len(calc_srcs), len(expected_calc), path)
            self.assertEqual(
                [s.split('/static/')[-1].split('?')[0] for s in calc_srcs], expected_calc, path)
            for src in calc_srcs:
                self.assertTrue(src.startswith('/static/'), '%s 必须为本地静态脚本: %s' % (path, src))
                self.assertTrue(src.endswith('?v=' + CALC_JS_VERSION), '%s 缺少缓存版本: %s' % (path, src))
            if scripts and scripts[0].startswith('vendor/chart.js/'):
                self.assertIn('/static/vendor/chart.js/4.4.1/chart.umd.min.js', srcs, path)
                self.assertLess(html.index('/static/vendor/chart.js/4.4.1/chart.umd.min.js'),
                                html.index('/static/js/calculator/energy_estimate.js'), path)
            for marker in scripts:
                self.assertIn('/static/' + marker, html, path)
            # 旧内联逻辑不得残留在任何无 src 的 <script> 中
            for attrs, body in tags:
                if 'src=' in attrs:
                    continue
                for token in forbidden_inline:
                    self.assertNotIn(token, body, '%s 仍含内联逻辑: %s' % (path, token))
            self.assertNotRegex(html, r'<script[^>]*\bsrc=[\'"]https?://', path)
            self.assertNotIn('officeapps.live.com', html, path)
            # 皮肤仍加载（含共享模态新皮肤版本）
            self.assertIn('/static/css/calculator_skin.css?v=' + CALC_JS_VERSION, html, path)

    def test_static_js_directory_is_complete_and_node_syntax_ok(self):
        expected = {
            'investment_estimate.js', 'energy_estimate.js', 'finance_shared.js',
            'finance_normal_mode.js', 'finance_normal.js',
            'finance_bond_mode.js', 'finance_bond.js',
        }
        actual = {p.name for p in CALC_JS_DIR.glob('*.js')}
        self.assertEqual(actual, expected)
        for name in sorted(expected):
            response = self.client.get('/static/js/calculator/' + name)
            self.assertEqual(response.status_code, 200, name)
            self.assertIn('javascript', response.headers.get('Content-Type', '').lower(), name)
            self.assertEqual(
                response.get_data(as_text=True).replace('\r\n', '\n'),
                (CALC_JS_DIR / name).read_text(encoding='utf-8'), name)
            response.close()

        node = shutil.which('node')
        if not node:
            self.skipTest('本机未找到 node，未执行 node --check')
        for name in sorted(expected):
            result = subprocess.run(
                [node, '--check', str(CALC_JS_DIR / name)],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0,
                             'node --check 失败: %s\n%s' % (name, result.stderr))

    def test_shared_modal_scope_only_on_finance_pages(self):
        pid = self.project_id
        for path in ('/project/%d/finance/normal' % pid, '/project/%d/finance/bond' % pid):
            html = self._page(path)
            self.assertEqual(html.count('calc-fin-modal'), 5, path)
            for modal_id in ('debtModal', 'revItemModal', 'costItemModal', 'nbDepItemModal', 'nbAmortItemModal'):
                self.assertIn('class="modal fade calc-fin-modal" id="%s"' % modal_id, html, path)
            self.assertIn('/static/css/calculator_skin.css?v=' + CALC_JS_VERSION, html, path)
        for path in ('/project/%d/investment' % pid, '/project/%d/energy' % pid,
                     '/project/%d/finance' % pid):
            html = self._page(path)
            self.assertNotIn('calc-fin-modal', html, path)
            self.assertNotIn('debtModal', html, path)

        css = (STATIC_DIR / 'css' / 'calculator_skin.css').read_text(encoding='utf-8')
        for token in ('.calc-fin-modal .modal-content', '.calc-fin-modal .modal-header',
                      '.calc-fin-modal .modal-body', '.calc-fin-modal .modal-footer',
                      '.calc-fin-modal .btn-primary', '.calc-fin-modal .btn-secondary',
                      '.calc-fin-modal .form-control'):
            self.assertIn(token, css, 'calculator_skin.css 缺少共享模态规则: %s' % token)


if __name__ == '__main__':
    unittest.main()

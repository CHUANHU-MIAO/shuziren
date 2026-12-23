"""阶段 7 / F3c-7：项目管理（/admin/projects）UI-001 重构回归测试。

覆盖：
1. 管理员访问 /admin/projects：页面结构（title/h1/面包屑/按钮/搜索筛选字段/导出/新建）、
   22 个合成项目的首屏表格与分页、条件列（已结/未结账款）、空态与筛选空态；
2. 模板静态安全：无内联 style/逻辑 script/on* 事件/|safe/innerHTML，脚本仅外链或
   application/json 数据块，旧元素 id 仍在；
3. admin_projects.js：API 路径与旧查询参数（context=admin/page/per_page/筛选字段）、
   DOM/textContent 构建、真实 button 分页、pushState/replaceState/popstate、
   UI.toast、防重复与 loading、无原生提示框/HTML 字符串注入；
4. admin_projects.css：UI-001 令牌、#EEF2F6 表头、tabular-nums、行 hover、focus-visible、
   减弱动效、≤768 表格容器横滚（overflow-x + contain:paint）、390 响应式；
5. 权限：engineer/visitor 访问仍被 admin_required 302 到 /home，匿名去登录；
6. 静态资源 GET 200。

仅使用临时 SQLite、合成用户/项目与本地 test_client；不读写生产数据、不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_admin_projects_ui -v
"""

import datetime
import json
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
PROJECTS_TEMPLATE = WEB_DIR / 'templates' / 'admin_projects.html'
PROJECTS_CSS = WEB_DIR / 'static' / 'css' / 'admin_projects.css'
PROJECTS_JS = WEB_DIR / 'static' / 'js' / 'admin_projects.js'

UI_COLORS = (
    '#1E3A5F', '#2563EB', '#059669', '#047857', '#F8FAFC',
    '#0F172A', '#475569', '#E4E7EB', '#DC2626', '#B91C1C', '#EEF2F6',
)
FONT_STACK = '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif'
INLINE_EVENT_ATTRS = (
    'onclick=', 'onsubmit=', 'onchange=', 'oninput=', 'onkeydown=',
    'onkeyup=', 'onerror=', 'onload=', 'onfocus=', 'onblur=',
)


class AdminProjectsUiTest(unittest.TestCase):
    PASSWORD = 'SyntheticAdminProjects-138!'
    XSS_PROJECT_NAME = '合成项目 <b>甲</b>'
    XSS_OWNER_NAME = '合成业主 <i>甲</i>'
    TOTAL_PROJECTS = 22

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-admin-projects-ui-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'admin-projects.db').replace('\\', '/')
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
            users = {}
            for username, role in (
                ('ap_admin', 'admin'),
                ('ap_engineer', 'engineer'),
                ('ap_visitor', 'visitor'),
            ):
                user = User(username=username, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[username] = user
            db.session.flush()

            base_date = datetime.date(2026, 12, 22)
            first = Project(
                name=cls.XSS_PROJECT_NAME,
                user_id=users['ap_engineer'].id,
                is_valid=1,
                author='ap_engineer',
                owner='合成业主单位甲',
                location='河北测试区',
                start_date=base_date,
                total_investment=1200.5,
                contract_amount=88.0,
                contract_status='已签订',
                payment_status='部分结清',
                settled_amount=20.0,
                invoice_status='部分开票',
                owner_name=cls.XSS_OWNER_NAME,
                owner_phone='13800000000',
            )
            db.session.add(first)
            for index in range(2, cls.TOTAL_PROJECTS + 1):
                db.session.add(Project(
                    name='合成批量项目%02d' % index,
                    user_id=users['ap_engineer'].id,
                    is_valid=1,
                    author='ap_engineer',
                    owner='合成业主单位乙',
                    location='河北测试区',
                    start_date=base_date - datetime.timedelta(days=index - 1),
                    contract_amount=10.0,
                    contract_status='未签订',
                    payment_status='未结款',
                    invoice_status='未开票',
                ))
            db.session.commit()
            cls.ids = {
                'first_project': first.id,
                'engineer': users['ap_engineer'].id,
                'admin': users['ap_admin'].id,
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

    def _login(self, username):
        client = self.app.test_client()
        response = client.post(
            '/auth/login',
            data={'username': username, 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, '%s 登录未返回 302' % username)
        response.close()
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

    def _row_of(self, main, project_id):
        match = re.search(
            r'<tr\b[^>]*data-project-row="%d"[^>]*>([\s\S]*?)</tr>' % project_id,
            main,
        )
        self.assertIsNotNone(match, '项目列表未找到项目行 %d' % project_id)
        return match.group(0)

    def _assert_no_inline_logic(self, fragment, label):
        lowered = fragment.lower()
        for attr in INLINE_EVENT_ATTRS:
            self.assertNotIn(attr, lowered, '%s 不应包含内联事件 %s' % (label, attr))
        self.assertNotIn('style=', lowered, '%s 不应包含内联 style 属性' % label)
        self.assertNotIn('<style', lowered, '%s 不应包含内联 <style>' % label)
        self.assertNotIn('<script', lowered, '%s 不应包含内联 <script>' % label)

    # ---------- 页面结构与首屏数据 ----------

    def test_admin_projects_page_structure_and_key_anchors(self):
        client = self._login('ap_admin')
        html = self._get_page(client, '/admin/projects')
        main = self._main_of(html)

        self.assertIn('<title>项目管理 - 项目管理系统</title>', html)
        self.assertIn('<h1 class="ap-title">项目管理</h1>', main)
        self.assertIn('id="adminProjectsPage"', main)
        self.assertIn('href="/home"', main)
        self.assertIn('运营管理', main)
        self.assertIn('/static/css/admin_projects.css?v=20261223', html)
        self.assertIn('/static/js/admin_projects.js?v=20261223', html)

        # 标题/统计/导出/新建入口
        self.assertIn('id="projectListTitle"', main)
        self.assertIn('全部项目清单', main)
        self.assertIn('id="admStatsBadge"', main)
        self.assertIn('共 %d 个项目' % self.TOTAL_PROJECTS, main)
        self.assertIn('id="admExportBtn"', main)
        self.assertIn('href="/admin/projects/export"', main)
        self.assertIn('target="_blank"', main)
        self.assertIn('导出Excel', main)
        self.assertIn('href="/project/add"', main)
        self.assertIn('新增项目', main)

        # 搜索与筛选表单：保留旧 id/name 与 GET 回退地址
        form_match = re.search(r'<form\b[^>]*id="adminFilterForm"[^>]*>', main)
        self.assertIsNotNone(form_match, '缺少筛选表单')
        form_tag = form_match.group(0)
        self.assertIn('method="get"', form_tag)
        self.assertIn('action="/admin/projects"', form_tag)
        for fragment in (
            'id="adminKeyword"', 'name="keyword"', 'id="adminStartDate"', 'name="start_date"',
            'id="adminEndDate"', 'name="end_date"', 'id="adminContractStatus"', 'name="contract_status"',
            'id="adminPaymentStatus"', 'name="payment_status"', 'id="adminInvoiceStatus"',
            'name="invoice_status"', 'id="adminPaymentGroup"', 'name="payment_group"',
            'id="adminSearchBtn"', 'id="adminFilterBtn"', 'id="adminResetBtn"',
            'href="/admin/projects"', 'type="submit"',
        ):
            self.assertIn(fragment, main, fragment)
        for label in (
            'for="adminKeyword"', 'for="adminStartDate"', 'for="adminEndDate"',
            'for="adminContractStatus"', 'for="adminPaymentStatus"', 'for="adminInvoiceStatus"',
        ):
            self.assertIn(label, main, label)
        self.assertIn('id="admFilterInfo" hidden', main)
        self.assertIn('id="admFilterChips"', main)
        self.assertIn('id="admCountText"', main)

        # 表格：旧锚点、表头 scope、语义列
        self.assertIn('id="admTableArea"', main)
        self.assertIn('class="ap-table"', main)
        self.assertIn('class="ap-table-wrap"', main)
        self.assertIn('role="region"', main)
        self.assertIn('scope="col"', main)
        thead = re.search(r'<thead\b[^>]*>([\s\S]*?)</thead>', main)
        self.assertIsNotNone(thead)
        for column in (
            '项目开始时间', '项目名称', '总投资(万元)', '合同金额(万元)', '合同情况',
            '结款状态', '已结账款(万元)', '未结账款(万元)', '项目支出(万元)',
            '发票情况', '业主联系人', '联系电话', '操作',
        ):
            self.assertIn(column, thead.group(1), column)
        headers = re.findall(r'<th\b[^>]*>', thead.group(1))
        self.assertGreaterEqual(len(headers), 13)
        for tag in headers:
            self.assertIn('scope="col"', tag, '表头缺少 scope="col": %s' % tag)

        first_id = self.ids['first_project']
        row = self._row_of(main, first_id)
        self.assertIn('合成项目 &lt;b&gt;甲&lt;/b&gt;', row)
        self.assertNotIn('合成项目 <b>甲</b>', html)
        self.assertIn('合成业主 &lt;i&gt;甲&lt;/i&gt;', row)
        self.assertNotIn('合成业主 <i>甲</i>', html)
        self.assertIn('2026-12-22', row)
        self.assertIn('1200.5', row)
        self.assertIn('88.0', row)
        self.assertIn('20.00', row)
        self.assertIn('68.00', row)
        self.assertIn('已签订', row)
        self.assertIn('部分结清', row)
        self.assertIn('部分开票', row)
        self.assertIn('13800000000', row)
        self.assertIn('href="/project/detail/%d"' % first_id, row)
        self.assertIn('href="/project/edit/%d"' % first_id, row)
        self.assertIn('href="/project/%d/investment"' % first_id, row)
        self.assertIn('href="/project/%d/energy"' % first_id, row)

        # 分页：旧容器 + 无 JS 回退链接 + 真实按钮由 JS 接管
        self.assertIn('id="admPaginationContainer"', main)
        self.assertIn('href="?page=2"', main)
        self.assertIn('下一页', main)
        self.assertIn('上一页', main)
        self.assertIn('第 <strong>1</strong> / 2 页', main)
        self.assertIn('共 %d 条' % self.TOTAL_PROJECTS, main)

        # JSON 数据注入：不使用内联逻辑脚本
        data_match = re.search(
            r'<script type="application/json" id="adminProjectsData">([\s\S]*?)</script>', html)
        self.assertIsNotNone(data_match, '缺少 adminProjectsData JSON 数据块')
        data = json.loads(data_match.group(1))
        self.assertEqual(data['pagination']['current_page'], 1)
        self.assertEqual(data['pagination']['total_pages'], 2)
        self.assertEqual(data['pagination']['total'], self.TOTAL_PROJECTS)
        self.assertFalse(data['pagination']['has_prev'])
        self.assertTrue(data['pagination']['has_next'])
        self.assertEqual(data['pagination']['next_num'], 2)
        self.assertEqual(data['pagination']['prev_num'], 1)
        for key in (
            'keyword', 'start_date', 'end_date', 'contract_status',
            'payment_group', 'payment_status', 'invoice_status',
        ):
            self.assertEqual(data['filters'][key], '', key)

        self._assert_no_inline_logic(main, '项目管理 main 内容')

    def test_admin_projects_filter_columns_and_export_url(self):
        client = self._login('ap_admin')

        received_html = self._get_page(client, '/admin/projects?payment_group=received')
        received_main = self._main_of(received_html)
        self.assertIn('已结账款(万元)', received_main)
        self.assertNotIn('未结账款(万元)', received_main)
        self.assertIn('已收账款', received_main)
        self.assertNotIn('id="admFilterInfo" hidden', received_main)
        self.assertIn('href="/admin/projects/export?payment_group=received"', received_main)

        receivable_html = self._get_page(client, '/admin/projects?payment_group=receivable')
        receivable_main = self._main_of(receivable_html)
        self.assertIn('未结账款(万元)', receivable_main)
        self.assertNotIn('已结账款(万元)', receivable_main)
        self.assertIn('应收账款', receivable_main)
        self.assertIn('href="/admin/projects/export?payment_group=receivable"', receivable_main)

        keyword_response = client.get('/admin/projects', query_string={'keyword': '合成批量项目02'})
        self.assertEqual(keyword_response.status_code, 200)
        keyword_html = keyword_response.get_data(as_text=True)
        keyword_response.close()
        keyword_main = self._main_of(keyword_html)
        self.assertIn('data-project-row=', keyword_main)
        self.assertEqual(len(re.findall(r'<tr\b[^>]*data-project-row=', keyword_main)), 1)
        self.assertIn('合成批量项目02', keyword_main)
        self.assertNotIn('合成项目 &lt;b&gt;甲&lt;/b&gt;', keyword_main)
        self.assertIn('关键词：合成批量项目02', keyword_main)

        empty_html = self._get_page(client, '/admin/projects?keyword=__no_such_project__')
        empty_main = self._main_of(empty_html)
        self.assertIn('id="admEmptyState"', empty_main)
        self.assertIn('当前筛选条件下没有找到匹配的项目', empty_main)
        self.assertIn('href="/admin/projects"', empty_main)
        self.assertIn('重置筛选', empty_main)
        self.assertIn('href="/project/add"', empty_main)
        self.assertNotIn('data-project-row=', empty_main)
        self.assertNotIn('ap-pagination', empty_main)
        self.assertNotIn('id="admFilterInfo" hidden', empty_main)
        self.assertIn('关键词：__no_such_project__', empty_main)

    def test_pagination_second_page_and_filter_query_preserved(self):
        client = self._login('ap_admin')
        html = self._get_page(client, '/admin/projects?page=2')
        main = self._main_of(html)
        rows = re.findall(r'<tr\b[^>]*data-project-row="(\d+)"', main)
        self.assertEqual(len(rows), 2, '第 2 页应只有 2 条合成项目')
        self.assertIn('href="?page=1"', main)
        self.assertIn('第 <strong>2</strong> / 2 页', main)

        filtered = self._get_page(client, '/admin/projects?keyword=%E5%90%88%E6%88%90&contract_status=%E6%9C%AA%E7%AD%BE%E8%AE%A2')
        filtered_main = self._main_of(filtered)
        self.assertIn('关键词：合成', filtered_main)
        self.assertIn('未签订', filtered_main)
        self.assertIn('href="/admin/projects/export?keyword=%E5%90%88%E6%88%90&amp;contract_status=%E6%9C%AA%E7%AD%BE%E8%AE%A2"', filtered_main)

        # 含筛选条件时，服务端分页链接/下一页链接同样携带查询串
        page_links = re.findall(r'class="ap-page-btn" href="([^"]+)"', filtered_main)
        for href in page_links:
            self.assertIn('keyword=', href)
            self.assertIn('contract_status=', href)

    def test_empty_project_list_renders_empty_state(self):
        client = self._login('ap_admin')
        with self.app.app_context():
            Project.query.update({Project.is_valid: 0})
            db.session.commit()
            try:
                html = self._get_page(client, '/admin/projects')
                main = self._main_of(html)
                self.assertIn('id="admEmptyState"', main)
                self.assertIn('系统中还没有任何项目记录', main)
                self.assertNotIn('当前筛选条件下没有找到匹配的项目', main)
                self.assertNotIn('data-project-row=', main)
                self.assertNotIn('ap-pagination', main)
                self.assertIn('href="/project/add"', main)
                self.assertIn('共 0 个项目', main)
                self.assertIn('id="admFilterInfo" hidden', main)
            finally:
                Project.query.update({Project.is_valid: 1})
                db.session.commit()
        restored = self._get_page(client, '/admin/projects')
        self.assertIn('data-project-row=', restored)

    # ---------- 模板 / JS / CSS 静态约束 ----------

    def test_admin_projects_template_has_no_inline_logic_or_unsafe_rendering(self):
        template = PROJECTS_TEMPLATE.read_text(encoding='utf-8')
        self.assertIn('{% extends "base.html" %}', template)
        self.assertIn("filename='css/admin_projects.css'", template)
        self.assertIn("filename='js/admin_projects.js'", template)
        self.assertIn('type="application/json" id="adminProjectsData"', template)
        self.assertIn('|tojson', template)
        lowered = template.lower()
        self.assertNotIn('<style', lowered)
        self.assertNotIn('style=', lowered)
        self.assertNotIn('|safe', template)
        self.assertNotIn('innerhtml', lowered)
        for forbidden in INLINE_EVENT_ATTRS + ('javascript:',):
            self.assertNotIn(forbidden, lowered, forbidden)
        self.assertEqual([], re.findall(r'\son[a-z]+\s*=', lowered),
                         '模板不应包含 on* 属性')

        # 所有 script 标签：外链 src，或唯一允许的 application/json 数据块
        script_tags = re.findall(r'<script\b[^>]*>', template, flags=re.IGNORECASE)
        self.assertTrue(script_tags)
        for tag in script_tags:
            if 'src=' in tag:
                continue
            self.assertIn('type="application/json"', tag, '存在内联逻辑脚本: %s' % tag)
            self.assertIn('id="adminProjectsData"', tag, '数据块必须限定在 #adminProjectsData')
        stripped = re.sub(r'<script\b[^>]*>\s*</script>', '', template, flags=re.IGNORECASE)
        stripped = re.sub(r'<script type="application/json"[^>]*>[\s\S]*?</script>', '', stripped)
        self.assertNotIn('<script', stripped.lower())
        self.assertNotIn('http://', template)
        self.assertNotIn('https://', template)

        for anchor in (
            'id="adminProjectsPage"', 'id="adminFilterForm"', 'id="adminKeyword"',
            'id="adminStartDate"', 'id="adminEndDate"', 'id="adminContractStatus"',
            'id="adminPaymentStatus"', 'id="adminInvoiceStatus"', 'id="adminSearchBtn"',
            'id="adminFilterBtn"', 'id="adminResetBtn"', 'id="admExportBtn"',
            'id="admFilterInfo"', 'id="admFilterChips"', 'id="admCountText"',
            'id="admStatsBadge"', 'id="admTableArea"', 'id="admPaginationContainer"',
            'id="adminProjectsNotice"', 'id="admExportBtn"', '/admin/projects/export',
            'href="{{ export_url }}"',
            'href="/project/add"', 'name="keyword"', 'name="payment_group"',
        ):
            self.assertIn(anchor, template, anchor)

    def test_admin_projects_js_contract(self):
        js = PROJECTS_JS.read_text(encoding='utf-8')
        for forbidden in (
            'innerHTML', 'outerHTML', 'document.write', 'insertAdjacentHTML',
            'eval(', 'new Function', 'window.confirm(', 'window.alert(', 'window.prompt(',
            'alert(', 'prompt(', 'onclick', 'javascript:',
        ):
            self.assertNotIn(forbidden, js, forbidden)
        self.assertNotRegex(js, r'(?<!UI\.)\bconfirm\s*\(')
        self.assertNotRegex(js, r'(?<!UI\.)\balert\s*\(')

        for keyword in (
            "'/api/projects/search'", "'/admin/projects/export'", "'/admin/projects'",
            "params.set('context', 'admin')", "params.set('per_page'", "PER_PAGE = 20",
            "'keyword'", "'start_date'", "'end_date'", "'contract_status'",
            "'payment_status'", "'payment_group'", "'invoice_status'",
            'textContent', 'createElement', 'addEventListener', 'popstate',
            'pushState', 'replaceState', 'history', 'fetch(', 'AbortController',
            'window.UI.toast', 'adminProjectsNotice', 'adminProjectsData',
            'adminFilterForm', 'adminKeyword', 'adminStartDate', 'adminEndDate',
            'adminContractStatus', 'adminPaymentStatus', 'adminInvoiceStatus',
            'adminPaymentGroup', 'adminSearchBtn', 'adminFilterBtn', 'adminResetBtn',
            'admExportBtn', 'admStatsBadge', 'admCountText', 'admFilterInfo',
            'admFilterChips', 'admTableArea', 'admPaginationContainer',
            'data-page', 'makePageButton', "button.type = 'button'",
            'preventDefault', 'aria-busy', 'is-disabled', 'abort()',
            '上一页', '下一页', '暂无项目数据', '当前筛选条件下没有找到匹配的项目',
            '系统中还没有任何项目记录', '重置筛选', '新增项目', 'role', 'aria-label',
            'document.createTextNode', 'toFixed(2)', 'encodeURIComponent',
            'URLSearchParams', 'has_prev', 'has_next', 'total_pages',
        ):
            self.assertIn(keyword, js, keyword)

        # 初始化不重绘服务端首屏行：renderRows 只应在查询成功后调用
        self.assertEqual(js.count('renderRows('), 2, 'renderRows 应仅定义一次并在查询成功后调用一次')
        self.assertIn('renderPagination(initialPagination)', js)
        self.assertNotIn('renderRows(initial', js)
        # 失败时保留旧表格：catch 分支不得调用 renderRows/清空表格
        catch_start = js.index('}).catch(function (error) {')
        catch_block = js[catch_start:js.index('}).then(function () {', catch_start)]
        self.assertIn('notifyError(', catch_block)
        self.assertNotIn('renderRows(', catch_block)

    def test_admin_projects_css_contract(self):
        css = PROJECTS_CSS.read_text(encoding='utf-8')
        for token in UI_COLORS:
            self.assertIn(token, css, token)
        self.assertIn(FONT_STACK, css)
        for keyword in (
            '.ap-page', '.ap-table', '.ap-table-wrap', '.ap-badge--success',
            '.ap-badge--warning', '.ap-empty', '.ap-pagination', '.ap-notice',
            'overflow-x: auto', 'contain: paint', 'tabular-nums', ':hover',
            ':focus-visible', 'prefers-reduced-motion', 'background: var(--ap-head-bg)',
            '--ap-head-bg: #EEF2F6', '@media (max-width: 1024px)',
            '@media (max-width: 768px)', '@media (max-width: 600px)',
            '@media (max-width: 390px)', 'min-height: 40px', 'min-height: 44px',
            'border-radius: var(--ap-radius-sm)', 'border-radius: var(--ap-radius-md)',
            '[hidden]', 'text-overflow: ellipsis', 'overflow-wrap: anywhere',
        ):
            self.assertIn(keyword, css, keyword)
        for forbidden in ('fonts.googleapis.com', 'fonts.gstatic.com', '@import', 'http://', 'https://'):
            self.assertNotIn(forbidden, css, forbidden)

    # ---------- 权限 / 静态资源 ----------

    def test_engineer_and_visitor_are_redirected_from_admin_projects(self):
        for username in ('ap_engineer', 'ap_visitor'):
            client = self._login(username)
            response = client.get('/admin/projects', follow_redirects=False)
            self.assertEqual(response.status_code, 302,
                             '%s 访问 /admin/projects 应被 admin_required 拒绝（302）' % username)
            location = response.headers.get('Location', '')
            self.assertTrue(location.endswith('/home'),
                            '%s 访问 /admin/projects 应重定向到 /home，实际 %s' % (username, location))
            response.close()

    def test_anonymous_redirects_to_login(self):
        client = self.app.test_client()
        response = client.get('/admin/projects', follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/auth/login', response.headers.get('Location', ''))
        response.close()

    def test_static_assets_return_200(self):
        client = self.app.test_client()
        for path, minimum in (
            ('/static/css/admin_projects.css?v=20261223', 2000),
            ('/static/js/admin_projects.js?v=20261223', 2000),
        ):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            data = response.get_data()
            self.assertGreater(len(data), minimum, path)
            response.close()


if __name__ == '__main__':
    unittest.main()

"""阶段 7 / F3c-3：经营总览（/home）UI-001 重构回归测试。

覆盖：
1. 管理员页面：标题与首屏标题「经营总览」、说明文案；
   4 张统计卡（项目总数/最近一个月新增/编制人员数/地区分布数）与统计口径；
   #homeData JSON 可解析且与后端上下文一致（month_labels/month_data/area_dict/eng_dict 等）；
   三张本地 ECharts 图表容器与图例、搜索/重置/导出/总数/实时时间、语义表格、服务端分页；
   合成业务数据渲染、恶意项目名与服务端关键词自动转义；
   页面正文无内联脚本逻辑、无内联事件、无内联 style；
2. 管理员分页：第 2 页当前页码 aria-current 与禁用态；关键词查询空态与输入回显；
3. 权限边界：管理员/工程师访问 /home 均 200（按现有权限不限制，仅导航按角色显示）；
   匿名访问 302 登录页；工程师导航不显示「经营总览」；
4. 空项目时 /home 仍 200，展示「暂无项目」空态、零值统计与空图表降级文案；
5. 既有 /api/projects/search 契约（JS 使用的 context/page/per_page/keyword 参数与分页字段）；
6. 静态资源可访问；JS 无 innerHTML/document.write/原生 alert/confirm/prompt，
   含 echarts.init/getInstanceByDom/dispose、三图 id、textContent、addEventListener、popstate 等；
   CSS 含 UI-001 令牌/系统字体/响应式/减弱动效/:focus-visible。

仅使用临时 SQLite 与合成数据；不读取生产数据库、不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_home_ui -v
"""

import datetime
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import Project, User
from web.services.project_service import invalidate_project_stats_cache

PASSWORD = 'HomeUiTestPass123!'

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
TEMPLATE_PATH = WEB_DIR / 'templates' / 'index.html'
JS_PATH = WEB_DIR / 'static' / 'js' / 'home_dashboard.js'
CSS_PATH = WEB_DIR / 'static' / 'css' / 'home_dashboard.css'

CHART_IDS = ('monthChart', 'areaChart', 'engChart')


class HomeDashboardUiTest(unittest.TestCase):
    PASSWORD = PASSWORD
    MALICIOUS_NAME = '<script>alert(1)</script>合成项目'
    MALICIOUS_QUERY = '<script>alert(2)</script>'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-home-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'home.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'home-ui-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'home-ui-test-initial-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        today = datetime.date.today()
        year, month = today.year, today.month

        with cls.app.app_context():
            users = {}
            for key, role in (('admin', 'admin'), ('engineer', 'engineer'), ('visitor', 'visitor')):
                user = User(username='home_%s' % key, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[key] = user
            db.session.flush()

            projects = []
            for i in range(1, 25):
                projects.append(Project(
                    name=cls.MALICIOUS_NAME if i == 24 else '经营总览合成项目 %02d' % i,
                    user_id=users['engineer'].id if i % 2 == 0 else users['admin'].id,
                    is_valid=1,
                    owner='合成业主 %02d' % i,
                    location='河北省' if i % 2 == 0 else '北京市',
                    total_investment=100.0 + i,
                    contract_amount=50.0 + i,
                    contract_status=('已签订' if i % 3 == 0 else ('未签订' if i % 3 == 1 else None)),
                    author='编制甲' if i % 2 == 0 else '编制乙',
                    start_date=datetime.date(year, month, 15),
                    updated_at=now - datetime.timedelta(minutes=30 - i),
                ))
            invalid = Project(
                name='无效项目不应展示',
                user_id=users['engineer'].id,
                is_valid=0,
                owner='无效业主',
                location='河北省',
                total_investment=1.0,
                contract_amount=1.0,
                author='编制甲',
                start_date=datetime.date(year, month, 15),
                updated_at=now,
            )
            db.session.add_all(projects + [invalid])
            db.session.commit()
        invalidate_project_stats_cache()

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        invalidate_project_stats_cache()
        cls._tempdir.cleanup()

    # ---------- 辅助 ----------

    def _login_client(self, username):
        client = self.app.test_client()
        response = client.post(
            '/auth/login',
            data={'username': username, 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, '登录未返回 302：%s' % username)
        response.close()
        return client

    def _get_home(self, client, query='', follow_redirects=False, **kwargs):
        response = client.get('/home' + query, follow_redirects=follow_redirects, **kwargs)
        result = (
            response.status_code,
            response.headers.get('Location', ''),
            response.get_data(as_text=True),
        )
        response.close()
        return result

    def _home_page(self, query='', **kwargs):
        client = self._login_client('home_admin')
        status, _, html = self._get_home(client, query, **kwargs)
        self.assertEqual(status, 200, '管理员访问 /home 应返回 200')
        return html

    def _home_data(self, html):
        match = re.search(
            r'<script type="application/json" id="homeData">([\s\S]*?)</script>', html)
        self.assertIsNotNone(match, '页面缺少 #homeData JSON 配置块')
        return json.loads(match.group(1))

    def _main_html(self, html):
        start = html.index('<main')
        end = html.index('</main>', start)
        return html[start:end]

    def _tbody_html(self, html):
        match = re.search(r'<tbody id="projectTbody">([\s\S]*?)</tbody>', html)
        self.assertIsNotNone(match, '页面缺少 #projectTbody')
        return match.group(1)

    def _nav_html(self, html):
        match = re.search(r'<nav class="navbar[\s\S]*?</nav>', html)
        self.assertIsNotNone(match, '页面缺少顶部导航')
        return match.group(0)

    # ---------- 管理员页面：壳、数据与业务契约 ----------

    def test_admin_home_renders_ui001_shell_data_and_table(self):
        html = self._home_page()

        # 标题与首屏说明
        self.assertIn('<title>经营总览</title>', html)
        self.assertIn('<h1 class="hd-title">经营总览</h1>', html)
        self.assertIn('查看项目总体规模、分布与列表；数据来自有效项目。', html)
        self.assertIn('aria-label="面包屑"', html)

        # 本地资源与顺序：样式、本地 ECharts、页面脚本
        self.assertIn('/static/css/home_dashboard.css?v=20261223', html)
        self.assertIn('/static/vendor/echarts/5.4.3/echarts.min.js', html)
        self.assertIn('/static/js/home_dashboard.js?v=20261223', html)
        self.assertLess(html.index('echarts.min.js'), html.index('home_dashboard.js'))
        self.assertNotIn('cdn.jsdelivr.net', html)
        self.assertNotIn('cdnjs.cloudflare.com', html)
        self.assertNotIn('unpkg.com', html)

        # #homeData 与统计口径
        data = self._home_data(html)
        self.assertEqual(len(data['month_labels']), 12)
        self.assertEqual(len(data['month_data']), 12)
        self.assertEqual(data['month_data'][-1], 24, '最近一个月新增应等于本月开始的有效项目数')
        self.assertEqual(data['year_total'], 24, '项目总数只统计有效项目')
        self.assertEqual(data['area_dict'], {'河北省': 12, '北京市': 12})
        self.assertEqual(data['eng_dict'], {'home_engineer': 12, 'home_admin': 12})
        self.assertEqual(data['keyword'], '')
        self.assertEqual(data['role'], 'admin')
        self.assertEqual(data['page'], 1)

        # 4 张统计卡及服务端初值
        stat_blocks = re.findall(r'<article class="hd-stat (hd-stat--[a-z]+)">', html)
        self.assertEqual(len(stat_blocks), 4, '应渲染 4 张 .hd-stat 统计卡')
        for name in ('hd-stat--projects', 'hd-stat--recent', 'hd-stat--engineers', 'hd-stat--areas'):
            self.assertIn(name, stat_blocks)
        for label in ('项目总数', '最近一个月新增', '编制人员数', '地区分布数'):
            self.assertIn(label, html)
        self.assertIn('id="recent-month-count">24</strong>', html)
        self.assertIn('font-variant-numeric: tabular-nums', CSS_PATH.read_text(encoding='utf-8'))

        # 三张图表容器、图例与降级文案
        for chart_id in CHART_IDS:
            self.assertRegex(html, r'class="hd-chart" id="%s"' % chart_id)
            self.assertIn('data-chart-fallback="%s"' % chart_id, html)
        for legend_id in ('areaLegend', 'engLegend'):
            self.assertIn('id="%s"' % legend_id, html)
        self.assertIn('河北省 12个 (50.0%)', html)
        self.assertIn('home_engineer 12个 (50.0%)', html)
        self.assertIn('单位：个', html)

        # 搜索 / 重置 / 导出 / 总数 / 实时时间
        for element_id in (
            'homeSearchForm', 'searchKeyword', 'searchBtn', 'resetBtn', 'exportBtn',
            'totalBadge', 'current-time', 'homeListMessage', 'homeTableWrap',
        ):
            self.assertIn('id="%s"' % element_id, html, element_id)
        self.assertIn('for="searchKeyword"', html)
        self.assertIn('aria-label="搜索项目"', html)
        self.assertIn('method="get" action="/home"', html)
        self.assertIn('name="keyword"', html)
        self.assertIn('rel="noopener"', html)
        self.assertRegex(
            html,
            r'<a href="/export_projects\?keyword=" target="_blank" rel="noopener" '
            r'class="hd-btn hd-btn--outline" id="exportBtn">',
        )
        self.assertIn('id="totalBadge" aria-live="polite">总数: 24</span>', html)

        # 语义表格：8 列表头、20 行首页服务端渲染数据
        self.assertEqual(html.count('scope="col"'), 8)
        for col in ('项目ID', '项目名称', '业主单位', '总投资(万元)', '合同金额(万元)',
                    '合同情况', '编制人', '开始时间'):
            self.assertIn('>%s</th>' % col, html)
        tbody = self._tbody_html(html)
        self.assertEqual(tbody.count('<tr>'), 20, '第 1 页应按 per_page=20 服务端渲染 20 行')
        for text in ('经营总览合成项目 23', '合成业主 24', '河北省', '已签订', '未签订',
                     '编制甲', '编制乙'):
            self.assertIn(text, html)
        self.assertNotIn('无效项目不应展示', html)
        self.assertNotIn('无效业主', html)
        self.assertIn('共 24 个项目', html)
        self.assertIn('第 1 / 2 页', html)

        # 恶意项目名自动转义；原始标签不出现在 HTML 中
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;合成项目', html)
        self.assertNotIn(self.MALICIOUS_NAME, html)

        # 页面正文无内联事件 / 内联样式
        main_html = self._main_html(html)
        self.assertEqual(re.findall(r'\son[a-z]+\s*=', main_html, flags=re.IGNORECASE), [])
        self.assertNotIn('style=', main_html)
        self.assertNotIn('<style', main_html.lower())

    def test_pagination_keyword_escape_and_empty_search_state(self):
        # 第 2 页：当前页 aria-current、下一页禁用态、4 行数据
        client = self._login_client('home_admin')
        status, _, html = self._get_home(client, '?page=2')
        self.assertEqual(status, 200)
        data = self._home_data(html)
        self.assertEqual(data['page'], 2)
        self.assertEqual(self._tbody_html(html).count('<tr>'), 4)
        self.assertRegex(
            html,
            r'<a class="hd-page-btn is-current" href="\?page=2&keyword=" data-page="2" '
            r'aria-current="page"',
        )
        self.assertIn('title="已是最后一页"', html)
        self.assertIn('is-disabled', html)
        self.assertIn('第 2 / 2 页 · 共 24 个项目', html)
        self.assertNotIn('title="已是第一页"', html)

        # 关键词查询：服务端仅按项目名称过滤，无结果时显示搜索空态
        response = client.get('/home', query_string={'keyword': self.MALICIOUS_QUERY})
        status = response.status_code
        html = response.get_data(as_text=True)
        response.close()
        self.assertEqual(status, 200)
        data = self._home_data(html)
        self.assertEqual(data['keyword'], self.MALICIOUS_QUERY)
        self.assertNotIn(self.MALICIOUS_QUERY, html)
        self.assertIn('&lt;script&gt;alert(2)&lt;/script&gt;', html)
        self.assertRegex(html, r'<div class="hd-empty" id="homeEmptySearch">')
        self.assertRegex(html, r'<div class="hd-empty" id="homeEmptyNone" hidden>')
        self.assertIn('未找到相关项目', html)
        self.assertIn('data-home-reset', html)
        self.assertNotIn('无效项目不应展示', html)
        export_match = re.search(r'<a href="([^"]+)" target="_blank" rel="noopener"[^>]*id="exportBtn"', html)
        self.assertIsNotNone(export_match, '缺少导出链接')
        export_href = export_match.group(1)
        self.assertIn('/export_projects?keyword=', export_href)
        self.assertIn('%3Cscript%3E', export_href)
        self.assertNotIn('<script>', export_href)

    def test_api_search_contract_used_by_home_js(self):
        client = self._login_client('home_admin')
        response = client.get('/api/projects/search', query_string={
            'context': 'index',
            'page': 1,
            'per_page': 20,
            'keyword': '',
        })
        status = response.status_code
        data = response.get_json()
        response.close()
        self.assertEqual(status, 200)
        self.assertTrue(data['success'])
        self.assertEqual(len(data['rows']), 20)
        self.assertEqual(data['pagination']['total'], 24)
        self.assertEqual(data['pagination']['current_page'], 1)
        self.assertEqual(data['pagination']['total_pages'], 2)
        self.assertTrue(data['pagination']['has_next'])
        self.assertFalse(data['pagination']['has_prev'])
        for key in ('id', 'name', 'owner', 'total_investment', 'contract_amount',
                    'contract_status', 'engineer_name', 'start_date'):
            self.assertIn(key, data['rows'][0], '搜索响应缺少 JS 使用的字段：%s' % key)

    # ---------- 权限边界 ----------

    def test_roles_and_anonymous_access(self):
        anonymous = self.app.test_client()
        status, location, _ = self._get_home(anonymous)
        self.assertEqual(status, 302)
        self.assertIn('/auth/login', location)
        self.assertNotIn('/home?', location)

        # 工程师仍可访问 /home（现有权限仅要求登录）；导航不显示经营总览
        client = self._login_client('home_engineer')
        status, _, html = self._get_home(client)
        self.assertEqual(status, 200, '工程师访问 /home 按现有权限仍应返回 200')
        self.assertIn('<h1 class="hd-title">经营总览</h1>', html)
        self.assertEqual(self._home_data(html)['role'], 'engineer')
        nav = self._nav_html(html)
        self.assertNotIn('经营总览', nav)
        self.assertNotIn('href="/home"', nav)
        self.assertIn('我的工作', nav)

        # 管理员导航在 /home 显示「经营总览」高亮
        admin_client = self._login_client('home_admin')
        status, _, admin_html = self._get_home(admin_client)
        self.assertEqual(status, 200)
        admin_nav = self._nav_html(admin_html)
        self.assertIn('经营总览', admin_nav)
        self.assertIn('aria-current="page"', admin_nav)

    # ---------- 模板源码：无内联逻辑 / 样式 / 事件 ----------

    def test_template_source_has_no_inline_logic_style_or_handlers(self):
        template = TEMPLATE_PATH.read_text(encoding='utf-8')

        self.assertIn('{% extends "base.html" %}', template)
        self.assertIn('{% block title %}经营总览{% endblock %}', template)
        self.assertIn('<h1 class="hd-title">经营总览</h1>', template)
        self.assertIn("filename='css/home_dashboard.css'", template)
        self.assertIn("filename='vendor/echarts/5.4.3/echarts.min.js'", template)
        self.assertIn("filename='js/home_dashboard.js'", template)
        self.assertIn('?v=20261223', template)

        # 无内联样式、无 |safe、无标记拼接
        self.assertNotIn('<style', template.lower())
        self.assertNotIn('|safe', template)
        self.assertNotIn('innerHTML', template)
        self.assertNotIn('style="', template)

        # 无内联事件属性
        handler_attrs = re.findall(r'\son[a-z]+\s*=', template, flags=re.IGNORECASE)
        self.assertEqual(handler_attrs, [], '模板不应含内联事件属性：%s' % handler_attrs)

        # 无原生确认框 / 外链 / 旧接口拼接
        for forbidden in ('window.confirm', 'return confirm(', 'alert(', 'prompt(',
                          'javascript:', 'http://', 'https://', 'cdn.', '/api/projects/search'):
            self.assertNotIn(forbidden, template, forbidden)

        # 脚本标签：2 个外链 + 1 个 application/json 配置块，无内联逻辑
        blocks = re.findall(r'<script\b([^>]*)>([\s\S]*?)</script>', template, flags=re.IGNORECASE)
        self.assertEqual(len(blocks), 3, '模板脚本块数量应为 3（ECharts、JSON、页面 JS）')
        external = [(attrs, body) for attrs, body in blocks if 'src=' in attrs]
        inline = [(attrs, body) for attrs, body in blocks if 'src=' not in attrs]
        self.assertEqual(len(external), 2)
        self.assertEqual(len(inline), 1)
        for _, body in external:
            self.assertEqual(body.strip(), '')
        inline_attrs, inline_body = inline[0]
        self.assertIn('type="application/json"', inline_attrs)
        self.assertIn('id="homeData"', inline_attrs)
        self.assertEqual(inline_body.strip(), '{{ home_data|tojson }}')

        # 关键数据变量与契约
        for variable in (
            'month_labels', 'month_data', 'area_dict', 'eng_dict', 'year_total',
            'keyword', 'role', 'page', 'projects',
        ):
            self.assertIn(variable, template, '模板未使用变量：%s' % variable)
        for token in (
            'id="homeData"', 'id="homeSearchForm"', 'id="homeTableWrap"',
            'id="homeEmptyNone"', 'id="homeEmptySearch"', 'id="paginationContainer"',
            'data-home-reset', 'rel="noopener"', 'aria-current="page"',
            'id="monthChart"', 'id="areaChart"', 'id="engChart"',
            'id="areaLegend"', 'id="engLegend"',
        ):
            self.assertIn(token, template, token)

    # ---------- 静态资源：JS / CSS 安全与视觉契约 ----------

    def test_static_assets_served(self):
        client = self.app.test_client()
        for path in (
            '/static/js/home_dashboard.js',
            '/static/css/home_dashboard.css',
            '/static/vendor/echarts/5.4.3/echarts.min.js',
        ):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            data = response.get_data()
            response.close()
            self.assertGreater(len(data), 500, path)
        self.assertTrue(JS_PATH.is_file())
        self.assertTrue(CSS_PATH.is_file())

    def test_static_js_is_dom_safe_and_preserves_charts_and_search(self):
        js = JS_PATH.read_text(encoding='utf-8')

        for forbidden in (
            'innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write',
            'eval(', 'new Function', 'window.confirm', 'window.alert',
            'window.prompt', 'javascript:',
        ):
            self.assertNotIn(forbidden, js, forbidden)
        self.assertNotIn('alert(', js, 'JS 不应调用原生提示框')
        self.assertNotIn('prompt(', js, 'JS 不应调用原生输入框')
        self.assertNotIn('{{', js, 'JS 不应包含 Jinja 变量，数据统一来自 #homeData')
        self.assertNotIn('{%', js)

        for keyword in (
            'window.HOME_DATA', "getElementById('homeData')", 'JSON.parse',
            'console.warn', 'echarts.init', 'getInstanceByDom', 'dispose',
            "'resize'", 'resizeCharts', 'setOption', 'addEventListener',
            'monthChart', 'areaChart', 'engChart', 'areaLegend', 'engLegend',
            'month_labels', 'month_data', 'area_dict', 'eng_dict',
            'tooltip', 'formatter', 'series', 'emphasis', 'graphic',
            '/api/projects/search', 'context', 'per_page', 'keyword',
            'fetch', 'history.pushState', 'popstate', 'URLSearchParams',
            'textContent', 'createElement', 'createTextNode',
            'searchKeyword', 'searchBtn', 'resetBtn', 'exportBtn',
            'projectTbody', 'paginationContainer', 'totalBadge', 'homeTableWrap',
            'homeEmptyNone', 'homeEmptySearch', 'data-home-reset',
            'aria-current', 'data-page', 'disabled',
            'recent-month-count', 'current-time', 'setInterval', 'toLocaleTimeString',
            'window.UI', 'UI.toast', 'normalizeKeyword',
        ):
            self.assertIn(keyword, js, keyword)

        # 保留旧 search API 的四个查询参数与分页字段
        for param in ("params.set('context', 'index')", "params.set('page'", "params.set('per_page'", "params.set('keyword'"):
            self.assertIn(param, js, param)
        for field in ('current_page', 'total_pages', 'has_prev', 'has_next', 'prev_num', 'next_num'):
            self.assertIn(field, js, field)

        # 失败保留旧表：只有在成功分支才渲染行；错误分支走提示
        self.assertIn("showListError(searchErrorMessage(error))", js)
        self.assertIn('renderRows(rows, keyword)', js)
        self.assertIn('setSearchBusy(true)', js)
        self.assertIn('setSearchBusy(false)', js)

    def test_static_css_matches_ui001_tokens_responsive_and_reduced_motion(self):
        css = CSS_PATH.read_text(encoding='utf-8')

        for token in (
            '#1E3A5F', '#2563EB', '#047857', '#059669', '#B91C1C', '#DC2626',
            '#F8FAFC', '#FFFFFF', '#0F172A', '#475569', '#E4E7EB',
        ):
            self.assertIn(token, css, token)

        for expected in (
            '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif',
            '.hd-page', '.hd-head', '.hd-stats', '.hd-stat', '.hd-stat--recent',
            '.hd-charts', '.hd-chart-card--month', '.hd-chart', '.hd-legend',
            '.hd-list', '.hd-search', '.hd-table-scroll', '.hd-table', '.hd-empty',
            '.hd-pagination', '.hd-page-btn', '.hd-page-btn.is-current',
            '.hd-btn:focus-visible', '.hd-page :focus-visible', ':focus-visible',
            'height: 320px', 'min-width: 0', 'overflow-x: auto',
            '-webkit-overflow-scrolling: touch', 'font-variant-numeric: tabular-nums',
            'prefers-reduced-motion', 'min-height: 44px',
            'grid-template-columns: repeat(4, minmax(0, 1fr))',
            'grid-template-columns: repeat(2, minmax(0, 1fr))',
            '@media (max-width: 1024px)', '@media (max-width: 768px)',
            '@media (max-width: 640px)', '@media (max-width: 390px)', '[hidden]',
        ):
            self.assertIn(expected, css, expected)

        for forbidden in (
            'fonts.googleapis', 'fonts.gstatic', 'cdn.jsdelivr.net', 'unpkg.com',
            'cdnjs.cloudflare.com', '@import', 'http://', 'https://',
            'linear-gradient', 'radial-gradient',
        ):
            self.assertNotIn(forbidden, css, forbidden)
        for prefix in ('.ops-', '.mw-', '.rw-', '.sl-'):
            self.assertNotIn(prefix, css, 'CSS 不应复用其它页面前缀：%s' % prefix)


class HomeEmptyPageTest(unittest.TestCase):
    """空库进入 /home：页面仍 200，展示无项目空态与零值图表数据。"""

    PASSWORD = 'HomeEmptyTestPass123!'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-home-empty-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'home-empty.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'home-empty-ui-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'home-empty-ui-test-initial-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)
        with cls.app.app_context():
            now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            admin = User(username='home_empty_admin', role='admin', last_active_time=now)
            admin.set_password(cls.PASSWORD)
            db.session.add(admin)
            db.session.commit()
        invalidate_project_stats_cache()

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        invalidate_project_stats_cache()
        cls._tempdir.cleanup()

    def test_empty_database_home_renders_200_with_empty_states(self):
        client = self.app.test_client()
        login = client.post(
            '/auth/login',
            data={'username': 'home_empty_admin', 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        login.close()

        invalidate_project_stats_cache()
        response = client.get('/home')
        status = response.status_code
        html = response.get_data(as_text=True)
        response.close()
        self.assertEqual(status, 200, '空项目时 /home 应正常返回 200')

        match = re.search(r'<script type="application/json" id="homeData">([\s\S]*?)</script>', html)
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        self.assertEqual(data['year_total'], 0)
        self.assertEqual(len(data['month_labels']), 12)
        self.assertEqual(len(data['month_data']), 12)
        self.assertTrue(all(value == 0 for value in data['month_data']))
        self.assertEqual(data['area_dict'], {})
        self.assertEqual(data['eng_dict'], {})
        self.assertEqual(data['role'], 'admin')

        # 空态区分：无项目态可见；搜索空态隐藏
        self.assertRegex(html, r'<div class="hd-empty" id="homeEmptyNone">')
        self.assertRegex(html, r'<div class="hd-empty" id="homeEmptySearch" hidden>')
        self.assertIn('暂无项目', html)
        self.assertIn('新建项目', html)
        self.assertIn('id="recent-month-count">0</strong>', html)
        self.assertRegex(html, r'<div class="hd-chart" id="areaChart"[^>]* hidden>')
        self.assertRegex(html, r'<div class="hd-chart" id="engChart"[^>]* hidden>')
        self.assertIn('暂无地区分布数据。', html)
        self.assertIn('暂无编制人分布数据。', html)
        self.assertRegex(html, r'id="homeTableWrap"[^>]* hidden')
        self.assertIn('id="paginationContainer" hidden', html)
        self.assertEqual(html.count('class="hd-legend__empty"'), 2)

        # 正文仍无内联事件 / 样式
        start = html.index('<main')
        end = html.index('</main>', start)
        main_html = html[start:end]
        self.assertEqual(re.findall(r'\son[a-z]+\s*=', main_html, flags=re.IGNORECASE), [])
        self.assertNotIn('style=', main_html)


if __name__ == '__main__':
    unittest.main()

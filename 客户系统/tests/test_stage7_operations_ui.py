"""阶段 7 / F3c-2：运营管理（/admin/operations）UI-001 重构回归测试。

覆盖：
1. 管理员页面：标题/首屏标题「运营管理」、说明文案、日期筛选与导出入口；
   4 张统计卡（总收入/总支出/净利润/支出笔数）与统计口径保持；
   opsData JSON 脚本可解析且与后端传入数据一致（收入/支出/6个月趋势/跳转链接）；
   三张 ECharts 图表容器、本地 vendor 引用、脚注金额、两个选项卡与表格；
   新增备用金/新增支出模态框字段、name/action/选项、label for 与 hidden 联动容器；
   删除表单 data-confirm + POST action；动态文本自动转义（含恶意合成项目名）；
   页面正文无内联脚本逻辑、无内联事件、无内联 style；
2. 仅 admin 可访问：工程师/访客被 @admin_required 拒绝（302 → /home + 权限提示），
   未登录跳转登录页；
3. 空数据直接渲染模板：两个空态（图标 + 文案 + 新增入口）与零值统计/空图表数组；
4. 日期筛选：只影响支出列表/支出构成/支出笔数，收入与备用金不受影响；
5. POST 校验失败场景：重定向回 /admin/operations 并显示原 flash，且不写库；
6. 静态资源可访问；JS 无 innerHTML/document.write/原生 alert/confirm/prompt，
   含 echarts.init/getInstanceByDom、三图容器 id、resize、#opsData JSON.parse、
   addEventListener、UI.confirm；CSS 含 UI-001 令牌/系统字体/响应式/减弱动效/焦点。

仅使用临时 SQLite 与合成数据；不读取生产数据库、不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_operations_ui -v
"""

import datetime
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from flask import render_template

from web.app import create_app
from web.config import Config
from web.extensions import db
from web.models import FundRecord, PettyCash, Project, User

PASSWORD = 'OpsUiTestPass123!'

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
TEMPLATE_PATH = WEB_DIR / 'templates' / 'admin_operations.html'
JS_PATH = WEB_DIR / 'static' / 'js' / 'admin_operations.js'
CSS_PATH = WEB_DIR / 'static' / 'css' / 'admin_operations.css'

CONTROL_IDS = (
    'opsStartDate', 'opsEndDate',
    'expenseType', 'projectSelect', 'expenseAmount', 'expenseUseDate',
    'expensePurpose', 'expenseRemark',
    'pettyReceivedTime', 'pettyMethod', 'pettyAmount', 'pettyRemark',
)


class OperationsPageTest(unittest.TestCase):
    PASSWORD = PASSWORD
    MALICIOUS_PROJECT = '<script>alert(1)</script>合成项目'

    @classmethod
    def setUpClass(cls):
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-operations-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'operations.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'ops-ui-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'ops-ui-test-initial-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.utcnow()
        year, month = now.year, now.month
        d_old = datetime.date(year, month, 18)
        d_new = datetime.date(year, month, 20)

        with cls.app.app_context():
            users = {}
            for key, role in (('admin', 'admin'), ('engineer', 'engineer'), ('visitor', 'visitor')):
                user = User(username='ops_%s' % key, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[key] = user
            db.session.flush()

            project = Project(
                name='运营测试合成项目',
                user_id=users['engineer'].id,
                is_valid=1,
                contract_amount=150.0,
                settled_amount=50.0,
                payment_status='部分结款',
                start_date=datetime.date(year, month, 1),
                updated_at=now,
            )
            malicious_project = Project(
                name=cls.MALICIOUS_PROJECT,
                user_id=users['engineer'].id,
                is_valid=1,
                contract_amount=0.0,
                settled_amount=0.0,
                payment_status=None,
                updated_at=now,
            )
            db.session.add_all([project, malicious_project])
            db.session.flush()

            e_new = FundRecord(
                amount=20000.0,
                purpose='办公用品采购',
                remark='',
                use_date=d_new,
                create_time=now,
                create_user='ops_admin',
                expense_type='运营支出',
                project_id=None,
            )
            e_old = FundRecord(
                amount=10000.0,
                purpose='项目调研差旅',
                remark='合成备注',
                use_date=d_old,
                create_time=now,
                create_user='ops_engineer',
                expense_type='项目支出',
                project_id=project.id,
            )
            pc1 = PettyCash(
                amount=800.0,
                method='微信',
                received_time=datetime.datetime(year, month, 21, 9, 30),
                remark='张三',
                create_time=datetime.datetime(year, month, 21, 9, 35),
                create_user='ops_admin',
            )
            pc2 = PettyCash(
                amount=500.0,
                method='现金',
                received_time=datetime.datetime(year, month, 19, 10, 0),
                remark='',
                create_time=datetime.datetime(year, month, 19, 10, 5),
                create_user='ops_engineer',
            )
            db.session.add_all([e_new, e_old, pc1, pc2])
            db.session.commit()

            cls.ids = {
                'project': project.id,
                'malicious_project': malicious_project.id,
                'expense_new': e_new.id,
                'expense_old': e_old.id,
            }
            cls.d_old_str = d_old.strftime('%Y-%m-%d')
            cls.d_new_str = d_new.strftime('%Y-%m-%d')
            cls.range_start = datetime.date(year, month, 19).strftime('%Y-%m-%d')
            cls.range_end = datetime.date(year, month, 21).strftime('%Y-%m-%d')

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

    def _get_operations(self, client, query='', follow_redirects=False):
        response = client.get('/admin/operations' + query, follow_redirects=follow_redirects)
        result = (
            response.status_code,
            response.headers.get('Location', ''),
            response.get_data(as_text=True),
        )
        response.close()
        return result

    def _admin_page(self, query=''):
        client = self._login_client('ops_admin')
        status, _, html = self._get_operations(client, query)
        self.assertEqual(status, 200, '管理员访问 /admin/operations 应返回 200')
        return html

    def _ops_data(self, html):
        match = re.search(
            r'<script type="application/json" id="opsData">([\s\S]*?)</script>', html)
        self.assertIsNotNone(match, '页面缺少 #opsData JSON 配置块')
        return json.loads(match.group(1))

    def _main_html(self, html):
        start = html.index('<main')
        end = html.index('</main>', start)
        return html[start:end]

    # ---------- 管理员页面：壳、数据与业务契约 ----------

    def test_admin_page_renders_ui001_shell_data_and_tables(self):
        html = self._admin_page()

        # 标题与首屏说明
        self.assertIn('<title>运营管理</title>', html)
        self.assertIn('<h1 class="ops-title">运营管理</h1>', html)
        self.assertIn('查看收支构成与经营趋势，登记日常支出与备用金。', html)
        self.assertNotIn('经营管理', html)

        # 本地资源引用
        self.assertIn('/static/css/admin_operations.css?v=20261223', html)
        self.assertIn('/static/js/admin_operations.js?v=20261223', html)
        self.assertIn('/static/vendor/echarts/5.4.3/echarts.min.js', html)

        # 筛选 / 重置 / 导出
        self.assertIn('method="get" action="/admin/operations"', html)
        self.assertIn('href="/admin/operations"', html)
        self.assertIn('href="/admin/operations/export"', html)
        self.assertIn('name="start_date"', html)
        self.assertIn('name="end_date"', html)

        # opsData JSON 结构与口径
        data = self._ops_data(html)
        self.assertEqual(data['revenue'], {'received': 50.0, 'receivable': 100.0, 'total': 150.0})
        self.assertEqual(data['expense'], {'project': 1.0, 'operating': 2.0, 'total': 3.0})
        profit = data['profit']
        for key in ('labels', 'revenues', 'expenses', 'profits'):
            self.assertEqual(len(profit[key]), 6, 'profit.%s 应为 6 个月' % key)
        self.assertEqual(profit['revenues'][-1], 50.0)
        self.assertEqual(profit['expenses'][-1], 3.0)
        self.assertEqual(profit['profits'][-1], 47.0)
        self.assertEqual(data['links'], {
            'received': '/admin/projects?payment_group=received',
            'receivable': '/admin/projects?payment_group=receivable',
        })

        # 4 张统计卡与数值
        stat_blocks = re.findall(
            r'<article class="ops-stat (ops-stat--[^"]+)">([\s\S]*?)</article>', html)
        self.assertEqual(len(stat_blocks), 4, '应渲染 4 张 .ops-stat 统计卡')
        stats = {name.split()[0]: body for name, body in stat_blocks}
        self.assertIn('ops-stat--revenue', stats)
        self.assertIn('ops-stat--expense', stats)
        self.assertIn('ops-stat--profit', stats)
        self.assertIn('ops-stat--count', stats)
        self.assertIn('>150.00</span>', stats['ops-stat--revenue'])
        self.assertIn('>3.00</span>', stats['ops-stat--expense'])
        self.assertIn('>147.00</span>', stats['ops-stat--profit'])
        self.assertIn('>2</span>', stats['ops-stat--count'])
        for label in ('总收入', '总支出', '净利润', '支出笔数'):
            self.assertIn(label, html)

        # 三张图表容器与脚注金额
        for chart_id in ('revenueChart', 'expenseChart', 'profitChart'):
            self.assertRegex(html, r'class="ops-chart" id="%s"' % chart_id)
            self.assertIn('data-chart-fallback="%s"' % chart_id, html)
        self.assertIn('已收账款: ¥50.00万', html)
        self.assertIn('应收账款: ¥100.00万', html)
        self.assertIn('项目支出: ¥1.00万', html)
        self.assertIn('运营支出: ¥2.00万', html)

        # 选项卡与两个 pane
        self.assertIn('id="opsTabs"', html)
        self.assertIn('role="tablist"', html)
        self.assertEqual(html.count('data-bs-toggle="tab"'), 2)
        self.assertIn('data-bs-target="#tab-expense"', html)
        self.assertIn('data-bs-target="#tab-petty"', html)
        for element_id in ('expense-tab', 'petty-tab', 'tab-expense', 'tab-petty', 'opsTabContent'):
            self.assertIn('id="%s"' % element_id, html)
        self.assertEqual(html.count('role="tabpanel"'), 2)
        self.assertIn('aria-controls="tab-expense"', html)
        self.assertIn('aria-controls="tab-petty"', html)

        # 表格列头与响应式滚动容器
        self.assertEqual(html.count('scope="col"'), 13)
        for col in ('日期', '金额', '支出类型', '关联项目', '用途', '创建人', '操作',
                    '收到时间', '方式', '备注', '记录人', '记录时间'):
            self.assertIn('>%s</th>' % col, html)
        self.assertEqual(html.count('class="ops-table-scroll"'), 2)
        self.assertIn('role="region"', html)
        self.assertIn('tabindex="0"', html)

        # 合成业务数据渲染
        for text in ('办公用品采购', '项目调研差旅', '运营测试合成项目',
                     'ops_admin', 'ops_engineer', self.d_old_str, self.d_new_str,
                     '¥20000.00', '¥10000.00', '¥800.00', '¥500.00', '张三',
                     '共 2 条支出记录', '共 2 条备用金记录'):
            self.assertIn(text, html)
        self.assertIn('ops-badge--project">项目支出', html)
        self.assertIn('ops-badge--operating">运营支出', html)
        self.assertIn('ops-badge--success">微信', html)
        self.assertIn('ops-badge--warning">现金', html)

        # 恶意项目名自动转义，JSON 中也不出现原始标签
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;合成项目', html)
        self.assertNotIn(self.MALICIOUS_PROJECT, html)

        # 删除表单：保留 POST action，改为 data-confirm，不内联 onsubmit
        self.assertEqual(html.count('class="ops-delete-form"'), 2)
        for expense_id in (self.ids['expense_new'], self.ids['expense_old']):
            pattern = (
                r'<form class="ops-delete-form" action="/admin/operations/delete/%d" '
                r'method="POST" data-confirm="[^"]+"' % expense_id
            )
            self.assertRegex(html, pattern)
        self.assertIn('data-confirm="确定删除这条支出记录吗？删除后不可恢复。"', html)

        # 页面正文无内联事件 / 内联样式
        main_html = self._main_html(html)
        self.assertEqual(re.findall(r'\son[a-z]+\s*=', main_html, flags=re.IGNORECASE), [])
        self.assertNotIn('style=', main_html)
        self.assertNotIn('<style', main_html.lower())

    def test_modals_preserve_fields_labels_and_actions(self):
        html = self._admin_page()

        # 筛选与新增表单 action 保持
        self.assertEqual(html.count('method="post" action="/admin/operations"'), 2)

        # 模态框语义
        for modal_id in ('addPettyCashModal', 'addExpenseModal'):
            self.assertIn('id="%s"' % modal_id, html)
            self.assertIn('aria-labelledby="%sLabel"' % modal_id, html)
            self.assertIn('id="%sLabel"' % modal_id, html)
        self.assertIn('aria-label="关闭"', html)
        self.assertGreaterEqual(html.count('aria-label="关闭"'), 2)
        self.assertGreaterEqual(html.count('data-bs-dismiss="modal"'), 4)

        # 新增入口按钮
        self.assertIn('data-bs-target="#addExpenseModal"', html)
        self.assertIn('data-bs-target="#addPettyCashModal"', html)
        self.assertIn('新增支出', html)
        self.assertIn('新增备用金', html)

        # 备用金表单字段与选项
        self.assertIn('name="form_type" value="petty_cash"', html)
        self.assertIn('name="received_time"', html)
        self.assertIn('name="method"', html)
        self.assertIn('name="amount"', html)
        self.assertEqual(html.count('name="amount"'), 2)
        self.assertEqual(html.count('name="remark"'), 2)
        for option in ('微信', '现金', '银行卡'):
            self.assertIn('<option value="%s">%s</option>' % (option, option), html)
        self.assertIn('placeholder="请输入金额"', html)
        self.assertIn('placeholder="例如：张三"', html)

        # 支出表单字段、联动容器与项目选项
        self.assertIn('id="expenseType" name="expense_type"', html)
        self.assertIn('<option value="">请选择支出类型</option>', html)
        self.assertIn('<option value="项目支出">项目支出</option>', html)
        self.assertIn('<option value="运营支出">运营支出</option>', html)
        self.assertIn('id="projectSelectGroup" hidden', html)
        self.assertIn('id="projectSelect" name="project_id"', html)
        self.assertIn('<option value="">请选择项目</option>', html)
        self.assertIn('<option value="%d">运营测试合成项目</option>' % self.ids['project'], html)
        self.assertIn(
            '<option value="%d">&lt;script&gt;alert(1)&lt;/script&gt;合成项目</option>'
            % self.ids['malicious_project'], html)
        self.assertIn('id="expenseAmount"', html)
        self.assertIn('id="expenseUseDate"', html)
        self.assertIn('id="expensePurpose"', html)
        self.assertIn('id="expenseRemark"', html)
        for placeholder in ('0.00', '例如：办公用品、差旅费等', '补充说明...'):
            self.assertIn('placeholder="%s"' % placeholder, html)

        # 所有控件均有可见 label for 与对应 id
        for control_id in CONTROL_IDS:
            self.assertIn('for="%s"' % control_id, html, '缺少 label for=%s' % control_id)
            self.assertIn('id="%s"' % control_id, html, '缺少 id=%s' % control_id)

        # 必填字段数量保持（备用金 3 个 + 支出 3 个；关联项目由 JS 按支出类型切换 required）
        self.assertEqual(html.count(' required'), 6)

    def test_template_source_has_no_inline_logic_style_or_handlers(self):
        template = TEMPLATE_PATH.read_text(encoding='utf-8')

        self.assertIn('{% extends "base.html" %}', template)
        self.assertIn('{% block title %}运营管理{% endblock %}', template)
        self.assertIn('<h1 class="ops-title">运营管理</h1>', template)
        self.assertIn("filename='css/admin_operations.css'", template)
        self.assertIn("filename='vendor/echarts/5.4.3/echarts.min.js'", template)
        self.assertIn("filename='js/admin_operations.js'", template)
        self.assertIn('?v=20261223', template)

        # 无内联样式、无 |safe、无标记拼接
        self.assertNotIn('<style', template.lower())
        self.assertNotIn('|safe', template)
        self.assertNotIn('innerHTML', template)
        self.assertNotIn('style="', template)

        # 无内联事件属性
        handler_attrs = re.findall(r'\son[a-z]+\s*=', template, flags=re.IGNORECASE)
        self.assertEqual(handler_attrs, [], '模板不应含内联事件属性：%s' % handler_attrs)

        # 无原生确认框 / 旧绿色页面残留
        for forbidden in ('window.confirm', 'return confirm(', 'alert(', 'prompt(',
                          'javascript:', '经营管理', 'http://', 'https://'):
            self.assertNotIn(forbidden, template, forbidden)

        # 脚本标签：仅 2 个外链 + 1 个 application/json 配置块，无内联逻辑
        blocks = re.findall(r'<script\b([^>]*)>([\s\S]*?)</script>', template, flags=re.IGNORECASE)
        self.assertEqual(len(blocks), 3, '模板脚本块数量应为 3')
        external = [(attrs, body) for attrs, body in blocks if 'src=' in attrs]
        inline = [(attrs, body) for attrs, body in blocks if 'src=' not in attrs]
        self.assertEqual(len(external), 2)
        self.assertEqual(len(inline), 1)
        for _, body in external:
            self.assertEqual(body.strip(), '')
        inline_attrs, inline_body = inline[0]
        self.assertIn('type="application/json"', inline_attrs)
        self.assertIn('id="opsData"', inline_attrs)
        self.assertEqual(inline_body.strip(), '{{ ops_data|tojson }}')

        # 所有后端传入变量仍被使用
        for variable in (
            'total_revenue', 'total_expenses', 'received', 'receivable',
            'project_expenses', 'operating_expenses', 'expense_list', 'petty_cash_list',
            'month_labels', 'month_revenues', 'month_expenses_list', 'month_profits',
            'all_projects', 'start_date', 'end_date',
        ):
            self.assertIn(variable, template, '模板未使用变量：%s' % variable)

        # 关键 action / 字段静态契约
        for token in (
            'action="/admin/operations"',
            'href="/admin/operations/export"',
            'action="/admin/operations/delete/{{ e.id }}"',
            'data-confirm=',
            'name="form_type" value="petty_cash"',
            'name="start_date"', 'name="end_date"', 'name="received_time"',
            'name="method"', 'name="amount"', 'name="remark"',
            'name="expense_type"', 'name="project_id"', 'name="use_date"',
            'name="purpose"', 'id="projectSelectGroup"', 'id="opsTabs"',
            'id="revenueChart"', 'id="expenseChart"', 'id="profitChart"',
            'id="addExpenseModal"', 'id="addPettyCashModal"',
        ):
            self.assertIn(token, template, token)

    def test_rendered_empty_states_and_zero_values(self):
        with self.app.test_request_context('/admin/operations'):
            html = render_template(
                'admin_operations.html',
                expense_list=[], petty_cash_list=[],
                total_revenue=0.0, total_expenses=0.0,
                received=0.0, receivable=0.0,
                project_expenses=0.0, operating_expenses=0.0,
                month_labels=['2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12'],
                month_revenues=[0, 0, 0, 0, 0, 0],
                month_expenses_list=[0, 0, 0, 0, 0, 0],
                month_profits=[0, 0, 0, 0, 0, 0],
                all_projects=[], start_date='', end_date='', role='admin',
            )

        self.assertIn('<h1 class="ops-title">运营管理</h1>', html)
        self.assertEqual(html.count('class="ops-empty"'), 2)
        for text in (
            '暂无支出记录',
            '点击“新增支出”添加第一条记录，或调整日期筛选条件。',
            '暂无备用金记录',
            '点击“新增备用金”添加第一条记录。',
        ):
            self.assertIn(text, html)
        self.assertIn('class="bi bi-inbox"', html)
        self.assertIn('class="bi bi-piggy-bank"', html)
        # 空态下新增入口仍可用
        self.assertIn('data-bs-target="#addExpenseModal"', html)
        self.assertIn('data-bs-target="#addPettyCashModal"', html)
        self.assertNotIn('ops-delete-form', html)
        self.assertNotIn('scope="col"', html)
        self.assertNotIn('ops-table-scroll', html)

        data = self._ops_data(html)
        self.assertEqual(data['revenue'], {'received': 0.0, 'receivable': 0.0, 'total': 0.0})
        self.assertEqual(data['expense'], {'project': 0.0, 'operating': 0.0, 'total': 0.0})
        for key in ('labels', 'revenues', 'expenses', 'profits'):
            self.assertEqual(len(data['profit'][key]), 6)

    # ---------- 权限边界 ----------

    def test_engineer_visitor_and_anonymous_access_control(self):
        anonymous = self.app.test_client()
        status, location, _ = self._get_operations(anonymous)
        self.assertEqual(status, 302)
        self.assertIn('/auth/login', location)
        self.assertNotIn('/admin/operations', location)

        for username in ('ops_engineer', 'ops_visitor'):
            with self.subTest(user=username):
                client = self._login_client(username)
                status, location, _ = self._get_operations(client)
                self.assertEqual(status, 302, '%s 访问运营管理应被拒绝' % username)
                self.assertTrue(
                    location.rstrip('/').endswith('/home'),
                    '%s 应被重定向到 /home，实际：%s' % (username, location),
                )
                self.assertNotIn('/auth/login', location)

                status, _, followed = self._get_operations(client, follow_redirects=True)
                self.assertEqual(status, 200)
                self.assertIn('需要管理员权限', followed)
                self.assertNotIn('id="operationsPage"', followed)
                self.assertNotIn('id="opsData"', followed)

    # ---------- 日期筛选与统计口径 ----------

    def test_date_filter_only_narrows_expense_side(self):
        html = self._admin_page(
            '?start_date=%s&end_date=%s' % (self.range_start, self.range_end))

        self.assertIn('value="%s"' % self.range_start, html)
        self.assertIn('value="%s"' % self.range_end, html)
        self.assertIn('共 1 条支出记录', html)
        self.assertIn('办公用品采购', html)
        self.assertNotIn('项目调研差旅', html)
        self.assertIn('共 2 条备用金记录', html)
        self.assertIn('张三', html)
        self.assertEqual(html.count('class="ops-delete-form"'), 1)

        data = self._ops_data(html)
        self.assertEqual(data['expense'], {'project': 0.0, 'operating': 2.0, 'total': 2.0})
        self.assertEqual(data['revenue'], {'received': 50.0, 'receivable': 100.0, 'total': 150.0})
        profit = data['profit']
        for key in ('labels', 'revenues', 'expenses', 'profits'):
            self.assertEqual(len(profit[key]), 6)
        # 近6个月图口径不随日期筛选变化
        self.assertEqual(profit['expenses'][-1], 3.0)
        self.assertEqual(profit['revenues'][-1], 50.0)

        stat_blocks = re.findall(
            r'<article class="ops-stat (ops-stat--[^"]+)">([\s\S]*?)</article>', html)
        stats = {name.split()[0]: body for name, body in stat_blocks}
        self.assertIn('>2.00</span>', stats['ops-stat--expense'])
        self.assertIn('>1</span>', stats['ops-stat--count'])
        self.assertIn('>150.00</span>', stats['ops-stat--revenue'])

    # ---------- POST 合同：校验失败重定向 + flash，且不写库 ----------

    def test_post_validation_redirects_flashes_and_does_not_write(self):
        client = self._login_client('ops_admin')

        # 支出金额无效
        response = client.post('/admin/operations', data={
            'expense_type': '运营支出',
            'amount': '',
            'use_date': self.d_new_str,
            'purpose': '不应写入',
        }, follow_redirects=True)
        html = response.get_data(as_text=True)
        status = response.status_code
        response.close()
        self.assertEqual(status, 200)
        self.assertIn('请输入有效金额', html)
        self.assertNotIn('不应写入', html)

        # 项目支出未选择关联项目
        response = client.post('/admin/operations', data={
            'expense_type': '项目支出',
            'project_id': '',
            'amount': '100',
            'use_date': self.d_new_str,
            'purpose': '不应写入项目支出',
        }, follow_redirects=True)
        html = response.get_data(as_text=True)
        status = response.status_code
        response.close()
        self.assertEqual(status, 200)
        self.assertIn('项目支出必须选择关联项目', html)

        # 备用金金额无效（form_type = petty_cash）
        response = client.post('/admin/operations', data={
            'form_type': 'petty_cash',
            'received_time': self.d_new_str,
            'method': '微信',
            'amount': '0',
            'remark': '不应写入备用金',
        }, follow_redirects=True)
        html = response.get_data(as_text=True)
        status = response.status_code
        response.close()
        self.assertEqual(status, 200)
        self.assertIn('请输入有效金额', html)

        # 302 重定向合同与页面一致
        response = client.post('/admin/operations', data={
            'expense_type': '运营支出',
            'amount': '',
            'use_date': self.d_new_str,
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers.get('Location', '').endswith('/admin/operations'))
        response.close()

        with self.app.app_context():
            self.assertEqual(FundRecord.query.count(), 2, '校验失败不应写入支出记录')
            self.assertEqual(PettyCash.query.count(), 2, '校验失败不应写入备用金记录')

    # ---------- 静态资源：JS / CSS 安全与视觉契约 ----------

    def test_static_assets_served(self):
        client = self.app.test_client()
        for path in (
            '/static/js/admin_operations.js',
            '/static/css/admin_operations.css',
            '/static/vendor/echarts/5.4.3/echarts.min.js',
        ):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            data = response.get_data()
            response.close()
            self.assertGreater(len(data), 500, path)
        self.assertTrue(JS_PATH.is_file())
        self.assertTrue(CSS_PATH.is_file())

    def test_static_js_is_dom_safe_and_preserves_charts_and_form_logic(self):
        js = JS_PATH.read_text(encoding='utf-8')

        for forbidden in (
            'innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write',
            'eval(', 'new Function', 'window.confirm', 'window.alert',
            'window.prompt', 'javascript:',
        ):
            self.assertNotIn(forbidden, js, forbidden)
        self.assertNotIn('alert(', js, 'JS 不应调用原生提示框')
        self.assertNotIn('prompt(', js, 'JS 不应调用原生输入框')
        self.assertIsNone(
            re.search(r'(?<![.\w])confirm\s*\(', js),
            'JS 不应调用原生 confirm，应使用 UI.confirm',
        )
        self.assertNotIn('{{', js, 'JS 不应包含 Jinja 变量，数据统一来自 #opsData')
        self.assertNotIn('{%', js)

        for keyword in (
            'window.OPS_DATA', "getElementById('opsData')", 'JSON.parse',
            'console.warn', 'echarts.init', 'getInstanceByDom', 'dispose',
            "'resize'", 'resizeCharts', 'addEventListener',
            'revenueChart', 'expenseChart', 'profitChart',
            '已收账款', '应收账款', '项目支出', '运营支出', '经营利润',
            'payment_group=received', 'payment_group=receivable',
            'formatter', 'tooltip', 'legend', 'graphic', 'series',
            'expenseType', 'projectSelectGroup', 'show.bs.modal',
            'addEventListener(\'change\'', 'todayISO',
            'window.UI', 'ui.confirm', 'data-confirm', 'data-confirm-title',
            'confirmText', 'cancelText', 'danger: true',
            'textContent', 'createElement', 'createTextNode',
            'aria-busy', 'HTMLFormElement.prototype.submit.call', 'pageshow',
        ):
            self.assertIn(keyword, js, keyword)

        # 删除确认：UI 未就绪时保守不提交，不退回原生确认框
        self.assertIn("typeof ui.confirm !== 'function'", js)
        self.assertIn("event.preventDefault();", js)

    def test_static_css_matches_ui001_tokens_responsive_and_reduced_motion(self):
        css = CSS_PATH.read_text(encoding='utf-8')

        for token in (
            '#1E3A5F', '#2563EB', '#047857', '#059669', '#B91C1C', '#DC2626',
            '#F8FAFC', '#FFFFFF', '#0F172A', '#475569', '#E4E7EB',
        ):
            self.assertIn(token, css, token)

        for expected in (
            '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif',
            '.ops-page', '.ops-modal', '.ops-stat--expense', '.ops-stat--profit',
            '.ops-stat--count', '.ops-chart', 'height: 320px', 'min-width: 0',
            'font-variant-numeric: tabular-nums', 'overflow-x: auto',
            '-webkit-overflow-scrolling: touch', ':focus-visible',
            'prefers-reduced-motion', 'min-height: 44px',
            'grid-template-columns: repeat(4, minmax(0, 1fr))',
            'grid-template-columns: repeat(2, minmax(0, 1fr))',
            '@media (max-width: 1024px)', '@media (max-width: 900px)',
            '@media (max-width: 640px)', '@media (max-width: 560px)',
            '@media (max-width: 390px)', '[hidden]',
        ):
            self.assertIn(expected, css, expected)

        for forbidden in (
            'fonts.googleapis', 'fonts.gstatic', 'cdn.jsdelivr.net', 'unpkg.com',
            'cdnjs.cloudflare.com', '@import', 'http://', 'https://',
            'linear-gradient', 'radial-gradient',
        ):
            self.assertNotIn(forbidden, css, forbidden)
        for prefix in ('.sl-', '.mw-', '.rw-'):
            self.assertNotIn(prefix, css, 'CSS 不应复用其它页面前缀：%s' % prefix)


if __name__ == '__main__':
    unittest.main()

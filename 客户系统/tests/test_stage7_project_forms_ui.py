"""阶段 7 / F3c-5：项目新增 / 编辑表单 UI-001 重构回归测试。

覆盖：
1. 工程师 / 管理员 GET /project/add 200：标题、h1、说明、面包屑、外链 CSS/JS、
   action="/project/add" + method="post"、17 个既有字段 name/id 与 label 关联、
   原占位提示/下拉选项/默认选中值、必填标记、取消链接、条件字段容器初始隐藏；
2. owner / admin GET /project/edit/<id> 200：action、全部既有预填值、legacy 结款别名
   选中、条件字段按既有值初始显隐、from_dup 隐藏域，项目名特殊字符自动转义；
3. 访问控制沿用现有路由：匿名跳登录；访客新增跳 /home、访客与非 owner 工程师编辑
   跳项目详情；管理员可新增/编辑；
4. flash 由 base.html 统一渲染一次，模板不重复渲染；
5. 静态资产：JS 保留条件联动值/分组 id/change/pageshow/aria-busy/textContent，
   无标记拼接与原生弹窗；CSS 含 UI-001 令牌、系统字体、响应式、focus-visible、
   减弱动效，且所有选择器限定 .pf- 作用域；模板无内联样式/脚本/事件处理器/|safe。

全部使用临时 SQLite 与合成用户/项目；不读写生产数据库、不读取 .env、不访问远程服务。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_project_forms_ui -v
"""

import datetime
import os
import re
import secrets
import tempfile
import unittest
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
ADD_TEMPLATE_PATH = WEB_DIR / 'templates' / 'project_add.html'
EDIT_TEMPLATE_PATH = WEB_DIR / 'templates' / 'project_edit.html'
JS_PATH = WEB_DIR / 'static' / 'js' / 'project_forms.js'
CSS_PATH = WEB_DIR / 'static' / 'css' / 'project_forms.css'

FIELD_NAMES = [
    'name', 'location', 'owner', 'start_date',
    'total_investment', 'contract_amount', 'contract_status',
    'invoice_status', 'invoiced_amount',
    'payment_status', 'settled_amount', 'payment_settlement_status',
    'service_content', 'source', 'owner_name', 'owner_phone', 'remark',
]

SELECT_TEXTS = {
    'contract_status': ['请选择', '已签订', '未签订'],
    'invoice_status': ['请选择', '已开票', '未开票', '部分开票'],
    'payment_status': ['请选择', '已结款', '未结款', '部分结清'],
    'payment_settlement_status': ['未结提成', '已结提成'],
}

FORM_RE = re.compile(r'<form\b([^>]*)>(.*?)</form>', re.S)


def _attrs(raw):
    return dict(re.findall(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)="([^"]*)"', raw))


def _has_bool_attr(raw, name):
    return bool(re.search(
        r'(?:^|\s)' + re.escape(name) + r'(?=\s|/?>|=|$)', raw))


def _parse_form(html):
    match = FORM_RE.search(html)
    if match is None:
        raise AssertionError('响应中未找到 <form>…</form>')
    raw_attrs, inner = match.group(1), match.group(2)
    attrs = _attrs(raw_attrs)
    attrs['_data_project_form'] = _has_bool_attr(raw_attrs, 'data-project-form')

    controls = []
    labels = re.findall(r'<label\b[^>]*\bfor="([^"]+)"', inner)
    options = {}

    token_re = re.compile(
        r'<input\b([^>]*)>'
        r'|<select\b([^>]*)>(.*?)</select>'
        r'|<textarea\b([^>]*)>(.*?)</textarea>',
        re.S,
    )
    for token_match in token_re.finditer(inner):
        if token_match.group(1) is not None:
            control = _attrs(token_match.group(1))
            control['_tag'] = 'input'
            control['_required'] = _has_bool_attr(token_match.group(1), 'required')
            controls.append(control)
        elif token_match.group(2) is not None:
            raw, body = token_match.group(2), token_match.group(3)
            control = _attrs(raw)
            control['_tag'] = 'select'
            control['_required'] = _has_bool_attr(raw, 'required')
            opts = []
            for option_match in re.finditer(r'<option\b([^>]*)>(.*?)</option>', body, re.S):
                option_attrs = _attrs(option_match.group(1))
                opts.append({
                    'value': option_attrs.get('value', ''),
                    'selected': _has_bool_attr(option_match.group(1), 'selected'),
                    'text': option_match.group(2).strip(),
                })
            options[control.get('name', '')] = opts
            controls.append(control)
        else:
            raw, body = token_match.group(4), token_match.group(5)
            control = _attrs(raw)
            control['_tag'] = 'textarea'
            control['_required'] = _has_bool_attr(raw, 'required')
            control['_value'] = body
            controls.append(control)

    return {
        'attrs': attrs,
        'raw_attrs': raw_attrs,
        'inner': inner,
        'controls': controls,
        'labels': labels,
        'options': options,
    }


def _find_control(form, name):
    for control in form['controls']:
        if control.get('name') == name:
            return control
    raise AssertionError('表单缺少控件: %s' % name)


def _group_attrs(form, group_id):
    match = re.search(
        r'<div\b([^>]*\bid="' + re.escape(group_id) + r'"[^>]*)>', form['inner'])
    if match is None:
        raise AssertionError('表单缺少条件字段容器: %s' % group_id)
    return match.group(1)


def _main_content(html):
    if '<main id="main-content"' not in html or '</main>' not in html:
        raise AssertionError('响应缺少 base.html 的 main 区域')
    return html.split('<main id="main-content"', 1)[1].split('</main>', 1)[0]


def _css_block_preludes(css):
    """提取 CSS 规则块的前导文本（@media 内规则同样提取），用于作用域检查。"""
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    stack = []
    buf = []
    i = 0
    while i < len(css):
        ch = css[i]
        if ch == '{':
            prelude = ''.join(buf).strip()
            buf = []
            if prelude.startswith('@'):
                stack.append('at')
            else:
                yield prelude
                stack.append('rule')
        elif ch == '}':
            buf = []
            if stack:
                stack.pop()
        elif ch == ';' and not stack:
            buf = []
        else:
            buf.append(ch)
        i += 1


class ProjectFormsUiTest(unittest.TestCase):

    PASSWORD = 'ProjFormsUiTest123!'
    RICH_NAME = '表单回归测试项目'
    SPECIAL_NAME = '<script>alert("x")</script> & "项目"'

    @classmethod
    def setUpClass(cls):
        from web.config import Config

        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-project-forms-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'FOLLOWUP_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'project_forms_ui.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'ProjectFormsInit-' + secrets.token_urlsafe(12)
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.FOLLOWUP_SCHEDULER_ENABLED = False

        from web.app import create_app
        from web.extensions import db
        from web.models import Project, User

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        cls.usernames = {
            'owner': 'pf_ui_owner',
            'other': 'pf_ui_other',
            'admin': 'pf_ui_admin',
            'visitor': 'pf_ui_visitor',
        }
        with cls.app.app_context():
            now = datetime.datetime.utcnow()
            users = {}
            for key, role in (
                ('owner', 'engineer'), ('other', 'engineer'),
                ('admin', 'admin'), ('visitor', 'visitor'),
            ):
                user = User(username=cls.usernames[key], role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[key] = user
            db.session.flush()

            rich = Project(
                name=cls.RICH_NAME, user_id=users['owner'].id, is_valid=1,
                author=cls.usernames['owner'],
                location='河北省邯郸市', owner='合成业主单位',
                start_date=datetime.date(2026, 12, 1),
                total_investment=1200.5, contract_amount=58.0, contract_status='已签订',
                invoice_status='部分开票', invoiced_amount=30.5,
                payment_status='部分结清', settled_amount=20.5,
                payment_settlement_status='已结提成',
                source='测试来源', owner_name='张三', owner_phone='13800000000',
                service_content='可行性研究报告', remark='合成备注',
            )
            special = Project(
                name=cls.SPECIAL_NAME, user_id=users['owner'].id, is_valid=1,
                author=cls.usernames['owner'],
                contract_status='未签订', invoice_status='已开票', invoiced_amount=12.0,
                payment_status='已结清', settled_amount=10.0,
                payment_settlement_status='未结提成',
            )
            db.session.add_all([rich, special])
            db.session.flush()
            users['visitor'].visitor_projects_rel = [rich]
            db.session.commit()
            cls.rich_id = rich.id
            cls.special_id = special.id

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

    def _login(self, key):
        client = self.app.test_client()
        response = client.post(
            '/auth/login',
            data={'username': self.usernames[key], 'password': self.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, '登录应成功重定向: %s' % key)
        response.close()
        return client

    def _get_page(self, key, path):
        client = self._login(key)
        response = client.get(path, follow_redirects=False)
        self.assertEqual(response.status_code, 200, path)
        html = response.get_data(as_text=True)
        response.close()
        return client, html

    def _assert_ui001_head(self, html, title, h1, lead):
        self.assertIn('<title>%s</title>' % title, html)
        self.assertEqual(html.count('<h1'), 1, '每页只应有一个 h1')
        self.assertIn('<h1 class="pf-title">%s</h1>' % h1, html)
        self.assertIn('<p class="pf-lead">%s</p>' % lead, html)
        self.assertIn('/static/css/project_forms.css?v=20261223', html)
        self.assertIn('/static/js/project_forms.js?v=20261223', html)
        self.assertIn('<li><a href="/my_projects">我的工作</a></li>', html)

    def _assert_fields_and_labels(self, form):
        names = [control.get('name') for control in form['controls']]
        ids = [control.get('id') for control in form['controls']]
        self.assertEqual(names, FIELD_NAMES, '字段 name 集合/顺序应与既有表单一致')
        self.assertEqual(ids, FIELD_NAMES, '每个字段应有与 name 一致的 id')
        self.assertEqual(sorted(form['labels']), sorted(FIELD_NAMES),
                         '每个控件都应有独立的 label[for] 关联')
        for control in form['controls']:
            if control['name'] == 'name':
                self.assertTrue(control['_required'], '项目名称应保留 required')
            else:
                self.assertFalse(control['_required'], control['name'] + ' 不应新增 required')

    def _assert_select_options(self, form):
        for name, expected_texts in SELECT_TEXTS.items():
            opts = form['options'].get(name, [])
            self.assertEqual([o['text'] for o in opts], expected_texts, name)
            self.assertEqual([o['value'] for o in opts],
                             ['' if text == '请选择' else text for text in expected_texts], name)

    def _assert_no_inline_in_main(self, html):
        main_html = _main_content(html)
        self.assertNotIn('<style', main_html.lower())
        self.assertNotIn('<script', main_html.lower())
        self.assertNotIn('style=', main_html.lower())
        self.assertNotIn('javascript:', main_html.lower())
        self.assertIsNone(re.search(r'\son[a-zA-Z]+\s*=', main_html),
                          '主内容区不应包含 on* 内联事件处理器')

    # ---------- 新增页 ----------

    def test_engineer_add_page_renders_ui001_form(self):
        _client, html = self._get_page('owner', '/project/add')

        self._assert_ui001_head(
            html, '新增项目', '新增项目', '填写项目基础、合同与回款信息；带 * 为必填')
        self.assertIn('<li aria-current="page">新增项目</li>', html)

        form = _parse_form(html)
        self.assertEqual(form['attrs'].get('method'), 'post')
        self.assertEqual(form['attrs'].get('action'), '/project/add')
        self.assertEqual(form['attrs'].get('class'), 'pf-form')
        self.assertTrue(form['attrs']['_data_project_form'])
        self.assertEqual(form['attrs'].get('data-mode'), 'create')
        self._assert_fields_and_labels(form)
        self._assert_select_options(form)

        # 必填视觉标记 + 原生 required + 错误描述关联
        self.assertRegex(
            html,
            r'<label class="pf-label" for="name">项目名称 <span class="pf-req" aria-hidden="true">\*</span>',
        )
        name_control = _find_control(form, 'name')
        self.assertTrue(name_control['_required'])
        self.assertEqual(name_control.get('aria-describedby'), 'name_error')
        self.assertIn('id="name_error" role="alert" hidden', html)

        # 字段类型/数值输入属性保持
        self.assertEqual(_find_control(form, 'start_date').get('type'), 'date')
        self.assertEqual(_find_control(form, 'owner_phone').get('type'), 'tel')
        for field in ('total_investment', 'contract_amount', 'invoiced_amount', 'settled_amount'):
            control = _find_control(form, field)
            self.assertEqual(control.get('type'), 'number', field)
            self.assertEqual(control.get('step'), '0.01', field)
            self.assertEqual(control.get('inputmode'), 'decimal', field)
        self.assertIn('<option value="未结提成" selected>未结提成</option>', html)

        # 条件字段容器初始隐藏；选择器通过 aria-controls 关联
        for group_id in ('invoiced_amount_group', 'settled_amount_group'):
            self.assertTrue(_has_bool_attr(_group_attrs(form, group_id), 'hidden'),
                            group_id + ' 新增页应初始隐藏')
        self.assertEqual(_find_control(form, 'invoice_status').get('aria-controls'),
                         'invoiced_amount_group')
        self.assertEqual(_find_control(form, 'payment_status').get('aria-controls'),
                         'settled_amount_group')
        for group_id, field in (
            ('invoiced_amount_group', 'invoiced_amount'),
            ('settled_amount_group', 'settled_amount'),
        ):
            self.assertEqual(_find_control(form, field).get('id'), field)
            self.assertIsNotNone(
                re.search(r'id="%s"[^>]*>.*?name="%s"' % (group_id, field),
                          form['inner'], re.S),
                '%s 应位于条件字段容器 %s 内' % (field, group_id))

        # 原占位提示与帮助文字保留
        for text in (
            '请输入项目全称', '输入到县级XX市XX县', '请输入项目所在地，如：省份+城市',
            '请输入业主单位名称', '请输入项目建议书等（每项服务内容单独新建项目）',
            '如：李路敏等', '请输入业主联系人姓名', '请输入业主联系电话',
            '请输入其他需要说明的信息',
        ):
            self.assertIn(text, html, '缺少原占位/帮助文字: %s' % text)
        self.assertEqual(html.count('placeholder="0.00"'), 4)

        # 底部操作栏：唯一主按钮“创建项目”，取消回 /my_projects
        self.assertIn(
            '<button type="submit" class="pf-btn pf-btn--primary" data-submit-button>', html)
        self.assertIn('<span data-submit-label>创建项目</span>', html)
        self.assertRegex(
            html,
            r'<a class="pf-btn pf-btn--secondary" href="/my_projects">.*?'
            r'<span>取消</span>\s*</a>',
        )
        self.assertIn('为必填项，请核对后再创建', html)
        self.assertIn('文件上传请在项目详情页进行', html)

        self._assert_no_inline_in_main(html)

    # ---------- 编辑页 ----------

    def test_owner_and_admin_edit_page_prefill_and_conditions(self):
        expected_values = {
            'name': self.RICH_NAME,
            'location': '河北省邯郸市',
            'owner': '合成业主单位',
            'start_date': '2026-12-01',
            'total_investment': '1200.5',
            'contract_amount': '58.0',
            'invoiced_amount': '30.5',
            'settled_amount': '20.5',
            'source': '测试来源',
            'owner_name': '张三',
            'owner_phone': '13800000000',
            'service_content': '可行性研究报告',
            'remark': '合成备注',
        }
        expected_selected = {
            'contract_status': '已签订',
            'invoice_status': '部分开票',
            'payment_status': '部分结清',
            'payment_settlement_status': '已结提成',
        }

        for key in ('owner', 'admin'):
            _client, html = self._get_page(key, '/project/edit/%d' % self.rich_id)

            self._assert_ui001_head(
                html, '编辑项目', '编辑项目 · %s' % self.RICH_NAME,
                '修改项目信息后保存，文件与测算数据不受影响')
            self.assertIn('<li aria-current="page">编辑项目</li>', html)

            form = _parse_form(html)
            self.assertEqual(form['attrs'].get('method'), 'post')
            self.assertEqual(form['attrs'].get('action'), '/project/edit/%d' % self.rich_id)
            self.assertEqual(form['attrs'].get('data-mode'), 'edit')
            self._assert_fields_and_labels(form)
            self._assert_select_options(form)

            values = {}
            for control in form['controls']:
                if control['_tag'] == 'textarea':
                    values[control['name']] = control['_value']
                elif control['_tag'] == 'input':
                    values[control['name']] = control.get('value', '')
            self.assertEqual(values, expected_values)

            for name, expected in expected_selected.items():
                selected = [o['value'] for o in form['options'][name] if o['selected']]
                self.assertEqual(selected, [expected], name)

            # 已存在的部分开票/部分结清：初始即显示对应金额，避免脚本前闪烁
            self.assertFalse(
                _has_bool_attr(_group_attrs(form, 'invoiced_amount_group'), 'hidden'))
            self.assertFalse(
                _has_bool_attr(_group_attrs(form, 'settled_amount_group'), 'hidden'))
            self.assertNotIn('name="from_dup"', form['inner'])

            self.assertIn(
                '<button type="submit" class="pf-btn pf-btn--primary" data-submit-button>', html)
            self.assertIn('<span data-submit-label>保存修改</span>', html)
            self.assertRegex(
                html,
                r'<a class="pf-btn pf-btn--secondary" href="/my_projects">.*?'
                r'<span>取消</span>\s*</a>',
            )
            self.assertIn('href="/project/detail/%d"' % self.rich_id, html)
            self.assertIn('查看项目详情', html)
            self.assertIn('文件上传、测算数据', html)
            self._assert_no_inline_in_main(html)

        # 从重复项目视图进入时保留 from_dup 隐藏域
        client = self._login('owner')
        response = client.get(
            '/project/edit/%d?from_dup=1' % self.rich_id, follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        response.close()
        self.assertIn('<input type="hidden" name="from_dup" value="1">', _parse_form(html)['inner'])

    def test_edit_escapes_name_keeps_legacy_alias_and_hides_unmatched_groups(self):
        _client, html = self._get_page('owner', '/project/edit/%d' % self.special_id)
        escaped_name = '&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt; &amp; &#34;项目&#34;'

        self.assertNotIn('<script>alert', html, '项目名中的标签不应原样输出')
        self.assertNotIn(self.SPECIAL_NAME, html, '项目名应以转义形式输出')
        self.assertIn('<h1 class="pf-title">编辑项目 · %s</h1>' % escaped_name, html)
        self.assertIn('value="%s"' % escaped_name, html)

        form = _parse_form(html)
        self.assertEqual(
            [o['value'] for o in form['options']['payment_status'] if o['selected']],
            ['已结款'], '历史值“已结清”应继续选中“已结款”选项')
        self.assertEqual(
            [o['value'] for o in form['options']['invoice_status'] if o['selected']],
            ['已开票'])
        self.assertTrue(_has_bool_attr(_group_attrs(form, 'invoiced_amount_group'), 'hidden'))
        self.assertTrue(_has_bool_attr(_group_attrs(form, 'settled_amount_group'), 'hidden'))

    def test_flash_messages_render_once_through_base(self):
        client = self._login('owner')
        with client.session_transaction() as session:
            session['_flashes'] = [('info', '表单闪讯回归测试')]
        response = client.get('/project/edit/%d' % self.rich_id, follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        response.close()
        self.assertEqual(html.count('表单闪讯回归测试'), 1, 'flash 只应由 base.html 渲染一次')
        self.assertIn('alert alert-info', html)
        template = EDIT_TEMPLATE_PATH.read_text(encoding='utf-8')
        self.assertNotIn('get_flashed_messages', template, '模板不应重复渲染 flash')

    # ---------- 权限沿用现有路由 ----------

    def test_access_control_matches_existing_routes(self):
        anonymous = self.app.test_client()
        for path in ('/project/add', '/project/edit/%d' % self.rich_id):
            response = anonymous.get(path, follow_redirects=False)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn('/auth/login', response.headers.get('Location', ''), path)
            response.close()

        visitor = self._login('visitor')
        response = visitor.get('/project/add', follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers.get('Location', '').endswith('/home'),
                        response.headers.get('Location', ''))
        body = response.get_data(as_text=True)
        response.close()
        self.assertNotIn('class="pf-form"', body)

        response = visitor.get('/project/edit/%d' % self.rich_id, follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/project/detail/%d' % self.rich_id,
                      response.headers.get('Location', ''))
        body = response.get_data(as_text=True)
        response.close()
        self.assertNotIn('class="pf-form"', body)

        # 非创建者工程师按现有路由口径不能编辑项目资料（可协作查看报告），跳回详情
        other = self._login('other')
        response = other.get('/project/edit/%d' % self.rich_id, follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/project/detail/%d' % self.rich_id,
                      response.headers.get('Location', ''))
        body = response.get_data(as_text=True)
        response.close()
        self.assertNotIn('class="pf-form"', body)

        response = other.get('/project/add', follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        response.close()
        self.assertIn('<h1 class="pf-title">新增项目</h1>', body)

        admin = self._login('admin')
        response = admin.get('/project/add', follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        response.close()
        self.assertIn('<h1 class="pf-title">新增项目</h1>', body)

    # ---------- 静态资源 ----------

    def test_static_project_forms_js_contract(self):
        client = self.app.test_client()
        response = client.get('/static/js/project_forms.js?v=20261223')
        self.assertEqual(response.status_code, 200)
        self.assertIn('javascript', response.mimetype)
        js = response.get_data(as_text=True)
        response.close()

        for keyword in (
            'invoice_status', 'payment_status',
            'invoiced_amount_group', 'settled_amount_group',
            "addEventListener('change'", "addEventListener('submit'", 'pageshow',
            'aria-busy', 'disabled', 'textContent', 'data-submit-button',
            'data-submit-label', '保存中', '部分开票', '部分结清',
            'start_date', 'data-mode', 'name_error', 'total_investment_error',
            'contract_amount_error', '项目名称是必填项', '投资金额不能为负数',
            '合同金额不能为负数',
        ):
            self.assertIn(keyword, js, 'project_forms.js 缺少约定实现: %s' % keyword)

        for forbidden in (
            'innerHTML', 'outerHTML', 'document.write', 'insertAdjacentHTML',
            'eval(', 'new Function', 'javascript:', 'document.cookie',
        ):
            self.assertNotIn(forbidden, js, 'project_forms.js 不应包含: %s' % forbidden)
        self.assertIsNone(
            re.search(r'\b(?:alert|confirm|prompt)\s*\(', js),
            'project_forms.js 不应调用原生 alert/confirm/prompt')
        self.assertNotRegex(js, r'\.insertAdjacentText\s*\(')

    def test_static_project_forms_css_tokens_scope_and_responsive(self):
        client = self.app.test_client()
        response = client.get('/static/css/project_forms.css?v=20261223')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'text/css')
        css = response.get_data(as_text=True)
        response.close()

        for token in (
            '#1E3A5F', '#2563EB', '#059669', '#047857', '#F8FAFC',
            '#FFFFFF', '#0F172A', '#475569', '#E4E7EB', '#DC2626',
        ):
            self.assertIn(token, css, 'project_forms.css 缺 UI-001 令牌: %s' % token)
        self.assertIn(
            '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif', css)
        for needle in (
            '.pf-page', '.pf-layout', '.pf-card', '.pf-field', '.pf-label',
            '.pf-input', '.pf-select', '.pf-textarea', '.pf-error', '.pf-aside',
            '.pf-actions', '.pf-btn', '.pf-btn--primary', '.pf-btn--secondary',
            'display: grid', 'grid-template-columns', 'overflow-wrap: anywhere',
            ':focus-visible', 'prefers-reduced-motion', 'min-height: 44px',
            '@media (max-width: 1040px)', '@media (max-width: 720px)',
            '@media (max-width: 390px)', 'aria-busy="true"',
        ):
            self.assertIn(needle, css, 'project_forms.css 缺少: %s' % needle)

        for forbidden in (
            '@import', 'http://', 'https://', 'fonts.googleapis.com',
            'fonts.gstatic.com', 'expression(',
        ):
            self.assertNotIn(forbidden, css, 'project_forms.css 不应包含: %s' % forbidden)
        for foreign_prefix in ('.sealp-', '.sl-', '.mw-', '.wb-'):
            self.assertNotIn(foreign_prefix, css)

        selectors = list(_css_block_preludes(css))
        self.assertGreater(len(selectors), 20, '应能解析出样式规则')
        for prelude in selectors:
            for selector in prelude.split(','):
                selector = selector.strip()
                self.assertTrue(
                    selector.startswith('.pf-'),
                    'CSS 选择器应全部限定在 .pf- 作用域: %s' % selector)

    # ---------- 模板静态约束 ----------

    def test_template_sources_are_scoped_and_free_of_inline_logic(self):
        for template_path, title in (
            (ADD_TEMPLATE_PATH, '新增项目'), (EDIT_TEMPLATE_PATH, '编辑项目'),
        ):
            source = template_path.read_text(encoding='utf-8')
            name = template_path.name

            self.assertTrue(source.startswith('{% extends "base.html" %}'), name)
            self.assertIn('{%% block title %%}%s{%% endblock %%}' % title, source, name)
            self.assertIn('{% block extra_head %}', source, name)
            self.assertIn('{% block extra_scripts %}', source, name)
            self.assertIn("filename='css/project_forms.css'", source, name)
            self.assertIn("filename='js/project_forms.js'", source, name)
            self.assertIn('{% block content %}', source, name)

            lower = source.lower()
            self.assertNotIn('<style', lower, name)
            self.assertNotIn('style=', lower, name)

            script_tags = re.findall(r'<script\b[^>]*>', source, flags=re.IGNORECASE)
            self.assertEqual(len(script_tags), 1, name + ' 只应有一个外链 script')
            self.assertIn('src=', script_tags[0], name)
            self.assertNotRegex(source, r'<script\b(?![^>]*\bsrc=)[^>]*>', name)

            for forbidden in (
                'innerHTML', 'outerHTML', 'document.write', 'insertAdjacentHTML',
                'javascript:', '|safe', 'get_flashed_messages', 'http://', 'https://',
                'alert(', 'confirm(', 'prompt(',
            ):
                self.assertNotIn(forbidden, source, '%s 不应包含: %s' % (name, forbidden))
            self.assertIsNone(
                re.search(r'\son[a-zA-Z]+\s*=', source),
                '%s 不应包含任何 on* 内联事件处理器' % name)

            names = []
            for match in re.finditer(
                r'<(?:input|select|textarea)\b[^>]*\bname="([^"]+)"', source):
                if match.group(1) != 'from_dup':
                    names.append(match.group(1))
            self.assertEqual(names, FIELD_NAMES, name + ' 字段 name 应与既有表单一致')

            labels = re.findall(r'<label\b[^>]*\bfor="([^"]+)"', source)
            self.assertEqual(labels, FIELD_NAMES, name + ' label[for] 应与字段一一对应')

            if title == '新增项目':
                self.assertNotIn('name="from_dup"', source)
        edit_source = EDIT_TEMPLATE_PATH.read_text(encoding='utf-8')
        self.assertIn('{% if from_dup %}', edit_source)
        self.assertIn('action="/project/edit/{{ p.id }}"', edit_source)
        add_source = ADD_TEMPLATE_PATH.read_text(encoding='utf-8')
        self.assertIn('action="/project/add"', add_source)
        self.assertIn('method="post"', add_source)
        self.assertIn('method="post"', edit_source)

        # 本地静态文件存在且非空
        self.assertGreater(JS_PATH.stat().st_size, 0)
        self.assertGreater(CSS_PATH.stat().st_size, 0)


if __name__ == '__main__':
    unittest.main()

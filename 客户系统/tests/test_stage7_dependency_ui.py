"""阶段 7 / F4 C9-1：报告工作区“数据依赖与影响”面板测试。

覆盖：
1. 模板：持久依赖面板锚点位于 #rwReviewBody 之后、#rwPanelReview 之内；CSS/JS 缓存版本升为
   ?v=20261224b；模板无内联样式/事件，脚本仅既有配置数据块与外部 JS；
2. JS 静态契约：GET /api/ai/sections/<sid>/dependencies、POST /api/ai/dependencies/<id>/resolve、
   五个可提交处理结果与只读口径（管理员/项目创建者）、textContent/addEventListener、
   无 innerHTML/原生 alert/confirm/prompt；loadSection 触发依赖加载、clearSectionPane 清空并作废
   在途请求、切章/切报告过期回包忽略；上一批 include_summary=0 与 loadReport 去重不回退；
3. CSS：新增 .rw-dep-* 选择器全部带 rw- 前缀、长文本换行、窄屏规则、focus-visible；
4. API/权限回归（临时 SQLite + ORM 合成数据）：owner/admin GET/POST 合法状态更新依赖；
   非法状态 400 且不改依赖；非 owner engineer GET 200 可读、POST 403；关联访客 GET 200 可读、
   POST 403；未登录 302；章节间依赖隔离；不存在资源 404；
5. 确认保存只改依赖的状态/备注/时间：不新增 AiTask、不改章节正文与审核状态、不生成正式成果。

使用临时 SQLite 与合成数据；不读写生产数据库、真实上传文件或密钥。
运行：cd 客户系统 && python -m unittest tests.test_stage7_dependency_ui -v
"""

import datetime
import json
import os
import re
import secrets
import tempfile
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(BASE_DIR, 'web')
TEMPLATE_PATH = os.path.join(WEB_DIR, 'templates', 'report_workspace.html')
JS_PATH = os.path.join(WEB_DIR, 'static', 'js', 'report_workspace.js')
CSS_PATH = os.path.join(WEB_DIR, 'static', 'css', 'report_workspace.css')

ASSET_VERSION = '?v=20261224b'
DEPENDENCY_STATUSES = ('无影响', '确认受影响', '待重新计算', '待重新编制', '已重新审核')


def _read(path):
    with open(path, 'r', encoding='utf-8') as handle:
        return handle.read()


def _function_body(js, name):
    """提取 JS 具名函数体（按花括号配平，跳过字符串与注释）。"""
    match = re.search(r'function\s+' + re.escape(name) + r'\s*\(', js)
    if not match:
        raise AssertionError('未找到函数定义：%s' % name)
    start = js.find('{', match.end())
    if start < 0:
        raise AssertionError('未找到函数体：%s' % name)
    depth = 0
    i = start
    length = len(js)
    while i < length:
        ch = js[i]
        nxt = js[i + 1] if i + 1 < length else ''
        if ch == '/' and nxt == '/':
            end = js.find('\n', i + 2)
            i = length if end < 0 else end + 1
            continue
        if ch == '/' and nxt == '*':
            end = js.find('*/', i + 2)
            if end < 0:
                raise AssertionError('块注释未闭合：%s' % name)
            i = end + 2
            continue
        if ch in ('"', "'", '`'):
            quote = ch
            i += 1
            while i < length:
                if js[i] == '\\':
                    i += 2
                    continue
                if js[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return js[start:i + 1]
        i += 1
    raise AssertionError('函数体花括号未配平：%s' % name)


def _make_test_credentials():
    return {
        'password': 'DepUi7-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
        'token': 'svc-' + secrets.token_urlsafe(24),
    }


CRED = _make_test_credentials()


class DependencyUiStaticTest(unittest.TestCase):
    """模板 / JS / CSS 静态契约（不依赖数据库）。"""

    def test_template_has_persistent_panel_and_new_asset_versions(self):
        html = _read(TEMPLATE_PATH)
        for anchor in (
            'id="rwDependenciesPanel"', 'id="rwDependencies"', 'id="rwDepSummary"', 'id="rwDepMsg"',
            'id="rwDepHeading"', '数据依赖与影响',
        ):
            self.assertIn(anchor, html, '模板缺少依赖面板锚点：%s' % anchor)
        # 持久面板位于 #rwReviewBody 之后、仍在 #rwPanelReview 之内（#rwPanelAi 之前）
        self.assertLess(html.index('id="rwReviewBody"'), html.index('id="rwDependenciesPanel"'))
        self.assertLess(html.index('id="rwDependenciesPanel"'), html.index('id="rwPanelAi"'))
        self.assertIn("report_workspace.css') }}%s" % ASSET_VERSION, html)
        self.assertIn("report_workspace.js') }}%s" % ASSET_VERSION, html)
        self.assertNotIn("report_workspace.css') }}?v=20261223", html)
        self.assertNotIn("report_workspace.js') }}?v=20261224\"", html)
        # 面板文案明确不承诺自动重编/自动改写正文
        self.assertIn('确认仅记录处理结果，不会自动改写正文', html)
        self.assertIn('如需重新编制请在编辑或 AI 助手处操作', html)
        # 模板不新增内联样式/事件/逻辑脚本：仅有既有配置数据块与外部 JS
        self.assertNotIn('<style', html.lower())
        self.assertNotRegex(html, r'\sstyle\s*=')
        self.assertNotRegex(html, r'<[^>]*\son[a-z]+\s*=')
        script_tags = re.findall(r'<script[^>]*>', html, flags=re.I)
        self.assertEqual(len(script_tags), 2, script_tags)
        self.assertTrue(any('src=' in tag and 'report_workspace.js' in tag for tag in script_tags))
        inline = [tag for tag in script_tags if 'src=' not in tag]
        self.assertEqual(inline, ['<script>'])
        self.assertIn('window.REPORT_WORKSPACE', html)
        self.assertNotIn('innerHTML', html)
        self.assertNotRegex(html, r'\b(alert|prompt|confirm)\s*\(')

    def test_js_dependency_panel_contract_and_safety(self):
        js = _read(JS_PATH)
        # 接口契约：GET 章节依赖列表 + POST 单条依赖确认
        self.assertIn("api('GET', '/api/ai/sections/' + sectionId + '/dependencies')", js)
        self.assertIn("'/api/ai/dependencies/'", js)
        self.assertIn("encodeURIComponent(String(depId)) + '/resolve'", js)
        self.assertIn("api('POST', '/api/ai/dependencies/'", js)
        # 五个可提交处理结果与完整展示状态
        self.assertIn("var DEPENDENCY_RESOLVE_STATUSES = ['无影响', '确认受影响', '待重新计算', '待重新编制', '已重新审核'];", js)
        for status in DEPENDENCY_STATUSES:
            self.assertIn("'%s'" % status, js, status)
        for status in ('可能受影响', '无影响', '确认受影响', '待重新计算', '待重新编制', '已重新审核'):
            self.assertIn("'%s':" % status, js, '缺少影响状态语义映射：%s' % status)
        # 中文映射与未知值回退原值（类型/依赖关系/状态）
        for token in (
            "fact: '项目事实', calculation: '计算记录', file: '资料文件'",
            "direct: '直接依赖', indirect: '间接依赖', logical: '逻辑依赖', template: '模板依赖'",
            "'可能受影响': 'warn'", "'已重新审核': 'success'", "'无影响': 'success'",
            "'确认受影响': 'danger'", "'待重新计算': 'info'", "'待重新编制': 'primary'",
            "return String(type);", "return 'neutral';",
        ):
            self.assertIn(token, js, token)
        # 仅管理员或项目创建者可确认（不能只看 canEdit/canReview）
        gate = _function_body(js, 'canResolveDependencies')
        self.assertIn("cfg.role === 'admin'", gate)
        self.assertIn('cfg.isOwner === true', gate)
        self.assertNotIn('canEdit', gate)
        self.assertNotIn('canReview', gate)
        render_body = _function_body(js, 'renderDependenciesPanel')
        self.assertIn('if (!canResolveDependencies()) {', render_body)
        self.assertIn('仅管理员或项目创建者可确认影响处理结果。', render_body)
        item_body = _function_body(js, 'buildDependencyItem')
        self.assertIn('if (canResolveDependencies() &&', item_body)
        # 加载/空/错误状态与重试：错误态不得误显示“无依赖”，空态文案固定
        load_body = _function_body(js, 'loadDependencies')
        self.assertIn('if (!sectionId || !state.report || state.selectedSectionId !== sectionId) return;', load_body)
        self.assertIn('if (seq !== state.dependenciesSeq || !state.report || state.selectedSectionId !== sectionId || state.dependenciesSectionId !== sectionId) return;', load_body)
        self.assertIn('state.dependenciesLoading = false;', load_body)
        self.assertIn("state.dependenciesError = errorMessage(res, '加载章节数据依赖失败');", load_body)
        self.assertIn("state.dependenciesError = '依赖列表格式异常，请重试。';", load_body)
        self.assertIn('if (state.dependenciesError) {', render_body)
        self.assertLess(render_body.index('if (state.dependenciesError) {'), render_body.index('if (!rows.length) {'))
        self.assertIn("'本章节尚未登记数据依赖。'", render_body)
        self.assertIn("'正在加载本章节的数据依赖…'", render_body)
        self.assertIn("button('重试'", render_body)
        self.assertIn("'rw-btn rw-btn-outline rw-btn-sm rw-dep-retry'", render_body)
        self.assertIn('loadDependencies(sid);', render_body)
        # 成功汇总按“可能受影响”计未处理
        summary_body = _function_body(js, 'updateDependencySummary')
        self.assertIn("dep.impact_status === '可能受影响'", _function_body(js, 'countPendingDependencies'))
        self.assertIn('未处理 ', summary_body)
        self.assertIn("state.dependenciesError", summary_body)
        # 校验/防重复/aria-busy/失败保留输入/过期回包不覆盖新章节
        submit_body = _function_body(js, 'submitDependency')
        self.assertIn('DEPENDENCY_RESOLVE_STATUSES.indexOf(status) < 0', submit_body)
        self.assertIn("errEl.textContent = '请选择处理结果后再保存。';", submit_body)
        self.assertIn('select.setAttribute(\'aria-invalid\', \'true\');', submit_body)
        self.assertIn("form.dataset.rwDepBusy === '1'", submit_body)
        self.assertIn("form.dataset.rwDepBusy = '1';", submit_body)
        self.assertIn("form.setAttribute('aria-busy', 'true');", submit_body)
        self.assertIn('saveBtn.disabled = true;', submit_body)
        self.assertIn("saveBtn.setAttribute('aria-busy', 'true');", submit_body)
        self.assertIn('var payload = { impact_status: status };', submit_body)
        self.assertIn('if (note) payload.impact_note = note;', submit_body)
        self.assertIn('if (!current) return;', submit_body)
        self.assertIn('listSeq === state.dependenciesSeq', submit_body)
        self.assertIn('Number(state.selectedSectionId) === Number(sectionId)', submit_body)
        self.assertIn('Object.assign({}, rows[index], updated)', submit_body)
        self.assertIn('host.replaceChild(newItem, item);', submit_body)
        self.assertIn('updateDependencySummary();', submit_body)
        self.assertIn("setDependencyMessage('已更新影响处理结果。', 'success');", submit_body)
        self.assertIn("toast('已更新影响处理结果', 'success');", submit_body)
        # 失败分支：显示可读错误、恢复按钮但不清空当前选择/备注
        self.assertIn("var msg = errorMessage(res, '保存影响处理结果失败');", submit_body)
        self.assertIn('errEl.textContent = msg;', submit_body)
        self.assertIn('saveBtn.disabled = false;', submit_body)
        self.assertNotIn('select.value =', submit_body)
        self.assertNotIn('noteInput.value =', submit_body)
        # 表单字段：accessibility / maxlength / 初始占位 / 提交按钮类型
        form_body = _function_body(js, 'buildDependencyForm')
        for token in (
            "form.noValidate = true;", "form.autocomplete = 'off';",
            "make('label', 'rw-label', '处理结果')", 'statusLabel.htmlFor = statusId;',
            "make('label', 'rw-label', '处理备注（可选）')", 'noteLabel.htmlFor = noteId;',
            "make('option', '', '请选择处理结果…')",
            "noteInput.setAttribute('maxlength', '500');",
            "noteInput.setAttribute('autocomplete', 'off');",
            "noteInput.setAttribute('placeholder',", "err.setAttribute('role', 'alert');",
            "button('保存确认', 'rw-btn rw-btn-primary rw-btn-sm rw-dep-save', null)",
            'saveBtn.type = \'submit\';',
            "form.addEventListener('submit', function (event) {", 'event.preventDefault();',
            'submitDependency(form, dep.id, Number(sectionId));',
            'DEPENDENCY_RESOLVE_STATUSES.indexOf(dep.impact_status) >= 0 ? dep.impact_status : \'\'',
        ):
            self.assertIn(token, form_body, '依赖表单缺少契约：%s' % token)
        # 选中章节加载，清空章节时清理并作废在途请求
        self.assertIn('loadDependencies(id);', _function_body(js, 'loadSection'))
        clear_body = _function_body(js, 'clearSectionPane')
        self.assertIn('state.dependenciesSeq += 1;', clear_body)
        self.assertIn('state.dependenciesSectionId = null;', clear_body)
        self.assertIn('renderDependenciesPanel();', clear_body)
        # 面板展示文本含备注/时间与不自动改正文的说明
        for token in (
            "'依赖关系'", "'影响备注'", "'标记时间'", "'确认时间'", "'—'",
            "不会自动改写正文", "不会自动改写正文、创建任务或变更审核状态",
            'textContent', 'addEventListener',
        ):
            self.assertIn(token, js, token)
        # 安全：禁用的 HTML 注入 API 与原生弹窗
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write'):
            self.assertNotIn(forbidden, js, '禁止使用 %s' % forbidden)
        self.assertNotRegex(js, r'(?<![\w.])(alert|prompt|confirm)\s*\(')
        for forbidden in ('window.alert', 'window.confirm', 'window.prompt'):
            self.assertNotIn(forbidden, js)

    def test_js_keeps_tasklist_projection_and_load_report_dedupe(self):
        js = _read(JS_PATH)
        # 上一批修复不得回退：include_summary=0 仅列表一处；loadReport 不重复请求最近任务
        self.assertEqual(js.count('include_summary'), 1)
        self.assertEqual(js.count('&include_summary=0'), 1)
        self.assertNotIn('loadRecentTasks', _function_body(js, 'loadReport'))
        init_body = _function_body(js, 'init')
        self.assertEqual(init_body.count('loadRecentTasks()'), 1)
        self.assertEqual(js.count('loadRecentTasks();'), 6)

    def test_css_dependency_styles_are_scoped_and_responsive(self):
        css = _read(CSS_PATH)
        self.assertIn('/* ---------- 右栏：数据依赖与影响（F4 C9-1） ---------- */', css)
        start = css.index('/* ---------- 右栏：数据依赖与影响（F4 C9-1） ---------- */')
        end = css.index('/* ---------- 响应式 ---------- */')
        block = css[start:end]
        for token in (
            '.rw-dep-panel', '.rw-dep-head', '.rw-dep-title', '.rw-dep-summary', '.rw-dep-msg',
            '.rw-dep-list', '.rw-dep-items', '.rw-dep-item', '.rw-dep-item-head', '.rw-dep-object',
            '.rw-dep-status', '.rw-dep-meta', '.rw-dep-meta-row', '.rw-dep-note-text', '.rw-dep-time',
            '.rw-dep-form', '.rw-dep-field', '.rw-dep-select', '.rw-dep-note-input', '.rw-dep-hint',
            '.rw-dep-error', '.rw-dep-actions', '.rw-dep-readonly-note', '.rw-dep-empty',
            '.rw-dep-load-error', '.rw-dep-load-error-text',
        ):
            self.assertIn(token, block, '缺少依赖样式：%s' % token)
        # 重试按钮复用既有 rw-btn 类；脚本里带 rw-dep-retry 标识
        self.assertIn("'rw-btn rw-btn-outline rw-btn-sm rw-dep-retry'", _read(JS_PATH))
        self.assertIn('overflow-wrap: anywhere', block)
        self.assertIn('white-space: pre-wrap', block)
        self.assertIn('@media (max-width: 599.98px)', block)
        self.assertIn('.rw-dep-item { padding: 9px 10px; }', block)
        self.assertIn('max-width: 100%', block)
        self.assertIn(':focus-visible', block)
        self.assertIn('prefers-reduced-motion', css)
        # 新块无动画/过渡；长文本与窄宽可读
        self.assertNotIn('animation', block)
        self.assertNotIn('transition', block)
        # 所有新增选择器带 rw- 前缀（沿用既有测试的作用域检查）
        block_no_comments = re.sub(r'/\*.*?\*/', '', block, flags=re.S)
        selectors = re.findall(r'^([^{}@/][^{}]*)\{', block_no_comments, flags=re.M)
        self.assertGreater(len(selectors), 15)
        for selector in selectors:
            stripped = selector.strip()
            if not stripped or stripped.startswith('@'):
                continue
            self.assertIn('rw-', stripped, '依赖样式未加 rw- 作用域：%s' % stripped[:80])
            self.assertNotIn(':root', stripped)


class DependencyUiApiTest(unittest.TestCase):
    """临时 SQLite + create_app：页面渲染、依赖 GET/POST、权限与无副作用回归。"""

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-depui-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_TASK_RETRY_BACKOFF_SECONDS',
            'AI_TASK_MAX_RETRIES', 'AI_SERVICE_TOKEN',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + cls._tempdir.name.replace('\\', '/') + '/depui.db')
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = 'DepUi7Init-' + secrets.token_urlsafe(12)
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_TASK_RETRY_BACKOFF_SECONDS = 0
        Config.AI_TASK_MAX_RETRIES = 2
        Config.AI_SERVICE_TOKEN = CRED['token']

        from web.app import create_app
        from web.extensions import db
        from web.models import Project, User
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            users = {}
            for key, role in (('owner', 'engineer'), ('other', 'engineer'),
                              ('admin', 'admin'), ('visitor', 'visitor')):
                user = User(username='depui-%s' % key, role=role, last_active_time=now)
                user.set_password(CRED['password'])
                db.session.add(user)
                users[key] = user
            db.session.flush()
            project = Project(name='F4依赖影响面板合成测试项目', user_id=users['owner'].id, is_valid=1)
            db.session.add(project)
            db.session.flush()
            users['visitor'].visitor_projects_rel = [project]
            db.session.commit()
            cls.user_ids = {key: user.id for key, user in users.items()}
            cls.project_id = project.id

    @classmethod
    def tearDownClass(cls):
        from web.config import Config
        from web.extensions import db
        with cls.app.app_context():
            db.session.remove()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    def setUp(self):
        self.client.get('/auth/logout')

    # ---------- 合成数据 ----------

    def _login(self, key):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={
            'username': 'depui-%s' % key, 'password': CRED['password']})
        self.assertEqual(resp.status_code, 302, '登录失败：%s' % key)

    def _make_scene(self, tag, deps=None):
        """创建一个报告 + 一个带正文版本的待审核章节 + 默认 3 条依赖（三类数据/不同状态）。"""
        from web.extensions import db
        from web.report_models import (
            Report, ReportSection, ReportSectionVersion, SectionDataDependency,
        )
        now = datetime.datetime.utcnow()
        with self.app.app_context():
            report = Report(project_id=self.project_id, report_name='合成依赖UI报告-%s' % tag,
                            responsible_user_id=self.user_ids['owner'])
            db.session.add(report)
            db.session.flush()
            section = ReportSection(
                project_id=self.project_id, report_id=report.id, section_code='1.1',
                section_title='项目概况-%s' % tag, section_order=1, section_status='待人工审核')
            db.session.add(section)
            db.session.flush()
            version = ReportSectionVersion(
                section_id=section.id, version_number=1, content='正文保持不变-%s' % tag,
                review_status='未审核', created_by=self.user_ids['owner'])
            db.session.add(version)
            db.session.flush()
            section.current_version_id = version.id
            dep_specs = deps if deps is not None else [
                dict(data_type='fact', data_ref_id=101, dependency_type='direct',
                     impact_status='可能受影响', impact_note='建设规模事实发生变化，请核实', marked_at=now),
                dict(data_type='calculation', data_ref_id=202, dependency_type='indirect',
                     impact_status='无影响', impact_note=None),
                dict(data_type='file', data_ref_id=303, dependency_type='logical',
                     impact_status='待重新编制', impact_note='需补充附件后重新编制',
                     marked_at=now, resolved_at=now),
            ]
            dep_ids = []
            for spec in dep_specs:
                dep = SectionDataDependency(section_id=section.id, **spec)
                db.session.add(dep)
                db.session.flush()
                dep_ids.append(dep.id)
            db.session.commit()
            return {'report_id': report.id, 'section_id': section.id,
                    'version_id': version.id, 'dep_ids': dep_ids}

    def _rows(self, section_id):
        resp = self.client.get('/api/ai/sections/%d/dependencies' % section_id)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertTrue(body['success'])
        return body['data']

    def _dep_row(self, dep_id):
        from web.report_models import SectionDataDependency
        with self.app.app_context():
            dep = SectionDataDependency.query.get(dep_id)
            self.assertIsNotNone(dep)
            return {
                'impact_status': dep.impact_status, 'impact_note': dep.impact_note,
                'resolved_at': dep.resolved_at, 'marked_at': dep.marked_at,
            }

    # ---------- 页面 ----------

    def test_owner_workspace_page_renders_panel_and_new_assets(self):
        scene = self._make_scene('page-owner')
        self._login('owner')
        resp = self.client.get('/project/%d/report/%d' % (self.project_id, scene['report_id']))
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        for anchor in (
            'id="rwDependenciesPanel"', 'id="rwDependencies"', 'id="rwDepSummary"', 'id="rwDepMsg"',
            'report_workspace.css?v=20261224b', 'report_workspace.js?v=20261224b',
        ):
            self.assertIn(anchor, html, '工作区页面缺少：%s' % anchor)
        self.assertLess(html.index('id="rwReviewBody"'), html.index('id="rwDependenciesPanel"'))
        self.assertLess(html.index('id="rwDependenciesPanel"'), html.index('id="rwPanelAi"'))
        matched = re.search(r'window\.REPORT_WORKSPACE = (\{.*?\});', html, re.S)
        self.assertIsNotNone(matched)
        cfg = json.loads(matched.group(1))
        self.assertEqual(cfg['role'], 'engineer')
        self.assertTrue(cfg['isOwner'])
        self.assertTrue(cfg['canReview'])
        self.assertEqual(cfg['projectId'], self.project_id)

    # ---------- GET / POST 与权限 ----------

    def test_owner_and_admin_get_and_resolve_updates_dependency(self):
        scene = self._make_scene('owner-admin')
        sid, rid = scene['section_id'], scene['report_id']
        dep_ids = scene['dep_ids']
        self._login('owner')
        rows = self._rows(sid)
        self.assertEqual([row['id'] for row in rows], dep_ids)
        by_id = {row['id']: row for row in rows}
        self.assertEqual(by_id[dep_ids[0]]['data_type'], 'fact')
        self.assertEqual(by_id[dep_ids[0]]['data_ref_id'], 101)
        self.assertEqual(by_id[dep_ids[0]]['dependency_type'], 'direct')
        self.assertEqual(by_id[dep_ids[0]]['impact_status'], '可能受影响')
        self.assertEqual(by_id[dep_ids[0]]['impact_note'], '建设规模事实发生变化，请核实')
        self.assertEqual(by_id[dep_ids[0]]['marked_at'], rows[0]['marked_at'])
        self.assertIsNone(by_id[dep_ids[0]]['resolved_at'])
        self.assertEqual(by_id[dep_ids[1]]['impact_status'], '无影响')
        self.assertIsNone(by_id[dep_ids[1]]['impact_note'])
        self.assertEqual(by_id[dep_ids[2]]['impact_status'], '待重新编制')
        self.assertIsNotNone(by_id[dep_ids[2]]['resolved_at'])
        self.assertIsNotNone(by_id[dep_ids[0]]['marked_at'])

        # owner 依次提交五个合法处理结果；无影响清空 resolved_at，其余写入 resolved_at
        for status in DEPENDENCY_STATUSES:
            note = '处理说明-%s' % status
            resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_ids[0],
                                    json={'impact_status': status, 'impact_note': note})
            self.assertEqual(resp.status_code, 200, '%s -> %s' % (status, resp.get_data(as_text=True)))
            body = resp.get_json()
            self.assertTrue(body['success'])
            data = body['data']
            self.assertEqual(data['id'], dep_ids[0])
            self.assertEqual(data['section_id'], sid)
            self.assertEqual(data['impact_status'], status)
            self.assertEqual(data['impact_note'], note)
            if status == '无影响':
                self.assertIsNone(data['resolved_at'])
            else:
                self.assertIsNotNone(data['resolved_at'])
            self.assertEqual(self._rows(sid)[0]['impact_status'], status)
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_ids[0],
                                json={'impact_status': '待重新编制', 'impact_note': '请重新编制建设规模段'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['impact_status'], '待重新编制')
        self.assertEqual(resp.get_json()['data']['impact_note'], '请重新编制建设规模段')
        self.assertIsNotNone(resp.get_json()['data']['resolved_at'])
        db_row = self._dep_row(dep_ids[0])
        self.assertEqual(db_row['impact_status'], '待重新编制')
        self.assertEqual(db_row['impact_note'], '请重新编制建设规模段')
        self.assertIsNotNone(db_row['resolved_at'])

        # admin（非项目创建者）同样可确认；省略 impact_note 时后端保留已有备注
        self._login('admin')
        self.assertEqual(len(self._rows(sid)), 3)
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_ids[2],
                                json={'impact_status': '已重新审核', 'impact_note': '管理员复核通过'})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()['data']['impact_status'], '已重新审核')
        self.assertEqual(resp.get_json()['data']['impact_note'], '管理员复核通过')
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_ids[2],
                                json={'impact_status': '确认受影响'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['impact_status'], '确认受影响')
        self.assertEqual(resp.get_json()['data']['impact_note'], '管理员复核通过')
        rows_by_id = {row['id']: row for row in self._rows(sid)}
        self.assertEqual(rows_by_id[dep_ids[0]]['impact_status'], '待重新编制')
        self.assertEqual(rows_by_id[dep_ids[2]]['impact_status'], '确认受影响')

    def test_invalid_status_rejected_without_changing_dependency(self):
        scene = self._make_scene('invalid')
        sid, dep_id = scene['section_id'], scene['dep_ids'][0]
        self._login('owner')
        before = self._dep_row(dep_id)
        for bad in ('可能受影响', '已解决', '', None, '待重新编制 '):
            resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                    json={'impact_status': bad, 'impact_note': '不应写入'})
            self.assertIn(resp.status_code, (400, 422), repr(bad))
            body = resp.get_json()
            self.assertFalse(body['success'])
            self.assertIn('影响状态必须是', body.get('error', ''))
            self.assertEqual(self._dep_row(dep_id), before, '非法状态不得改写依赖：%r' % (bad,))
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id, json={'impact_note': '仅备注'})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self._dep_row(dep_id), before)
        # 不存在资源：400 之外的 404 错误由后端给出，前端按可读错误展示
        missing_section = self.client.get('/api/ai/sections/999999/dependencies')
        self.assertEqual(missing_section.status_code, 404)
        self.assertFalse(missing_section.get_json()['success'])
        missing_dep = self.client.post('/api/ai/dependencies/999999/resolve',
                                       json={'impact_status': '无影响'})
        self.assertEqual(missing_dep.status_code, 404)
        self.assertFalse(missing_dep.get_json()['success'])

    def test_permissions_for_other_engineer_visitor_and_anonymous(self):
        scene = self._make_scene('permissions')
        sid, rid = scene['section_id'], scene['report_id']
        dep_id = scene['dep_ids'][0]
        page_url = '/project/%d/report/%d' % (self.project_id, rid)
        before = self._dep_row(dep_id)

        # 未登录：页面/GET/POST 均 302 到登录页
        self.client.get('/auth/logout')
        for resp in (
            self.client.get(page_url),
            self.client.get('/api/ai/sections/%d/dependencies' % sid),
            self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                             json={'impact_status': '已重新审核'}),
        ):
            self.assertEqual(resp.status_code, 302)
            self.assertIn('/auth/login', resp.headers.get('Location', ''))
        self.assertEqual(self._dep_row(dep_id), before)

        # 非创建者项目负责人：GET 可读 200，POST 403（后端最终权限边界），页面可进但为非 owner
        self._login('other')
        rows = self._rows(sid)
        self.assertEqual([row['id'] for row in rows], scene['dep_ids'])
        self.assertEqual(rows[0]['impact_status'], '可能受影响')
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                json={'impact_status': '待重新编制', 'impact_note': '越权尝试'})
        self.assertEqual(resp.status_code, 403)
        body = resp.get_json()
        self.assertFalse(body['success'])
        self.assertIn('只有管理员或该项目创建者可以确认影响', body.get('error', ''))
        self.assertEqual(self._dep_row(dep_id), before)
        resp = self.client.get(page_url)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('id="rwDependenciesPanel"', html)
        cfg = json.loads(re.search(r'window\.REPORT_WORKSPACE = (\{.*?\});', html, re.S).group(1))
        self.assertEqual(cfg['role'], 'engineer')
        self.assertFalse(cfg['isOwner'])
        self.assertFalse(cfg['canReview'])

        # 关联访客：API GET 200 可读，POST 403；工作区页面 302 回项目工作台
        self._login('visitor')
        rows = self._rows(sid)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]['impact_note'], '建设规模事实发生变化，请核实')
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                json={'impact_status': '已重新审核', 'impact_note': '访客尝试'})
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(resp.get_json()['success'])
        self.assertEqual(self._dep_row(dep_id), before)
        resp = self.client.get(page_url)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers['Location'].endswith('/project/detail/%d' % self.project_id),
                        resp.headers['Location'])

        # 管理员（非创建者）：页面 200、配置 role=admin，可按管理员口径确认（前端门控 & 后端均允许）
        self._login('admin')
        resp = self.client.get(page_url)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        cfg = json.loads(re.search(r'window\.REPORT_WORKSPACE = (\{.*?\});', html, re.S).group(1))
        self.assertEqual(cfg['role'], 'admin')
        self.assertFalse(cfg['isOwner'])
        self.assertTrue(cfg['canReview'])
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                json={'impact_status': '已重新审核', 'impact_note': '管理员确认'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['impact_status'], '已重新审核')

    # ---------- 章节隔离与无副作用 ----------

    def test_dependencies_are_isolated_per_section(self):
        scene_a = self._make_scene('iso-a')
        scene_b = self._make_scene('iso-b')
        self._login('other')
        rows_a = self._rows(scene_a['section_id'])
        rows_b = self._rows(scene_b['section_id'])
        self.assertEqual([row['id'] for row in rows_a], scene_a['dep_ids'])
        self.assertEqual([row['id'] for row in rows_b], scene_b['dep_ids'])
        self.assertTrue(all(row['section_id'] == scene_a['section_id'] for row in rows_a))
        self.assertTrue(all(row['section_id'] == scene_b['section_id'] for row in rows_b))
        self.assertTrue(set(scene_a['dep_ids']).isdisjoint(set(scene_b['dep_ids'])))

    def test_resolve_only_updates_dependency_not_section_content_or_tasks(self):
        scene = self._make_scene('no-side-effect')
        sid, rid, vid, dep_id = (scene['section_id'], scene['report_id'],
                                 scene['version_id'], scene['dep_ids'][0])
        self._login('owner')
        from web.ai_models import AiTask
        from web.extensions import db
        from web.report_models import (
            AiReviewRecord, Report, ReportDeliverable, ReportSection,
            ReportSectionVersion, ReportSnapshot, SectionDataDependency,
        )

        def snapshot():
            with self.app.app_context():
                section = ReportSection.query.get(sid)
                version = ReportSectionVersion.query.get(vid)
                report = Report.query.get(rid)
                dep = SectionDataDependency.query.get(dep_id)
                return {
                    'tasks': AiTask.query.filter_by(project_id=self.project_id).count(),
                    'section_status': section.section_status,
                    'section_version_id': section.current_version_id,
                    'section_versions': ReportSectionVersion.query.filter_by(section_id=sid).count(),
                    'version_content': version.content,
                    'version_review_status': version.review_status,
                    'report_status': report.report_status,
                    'report_current_version': report.current_version,
                    'review_records': AiReviewRecord.query.filter_by(section_version_id=vid).count(),
                    'deliverables': ReportDeliverable.query.filter_by(report_id=rid).count(),
                    'snapshots': ReportSnapshot.query.filter_by(report_id=rid).count(),
                    'dep_status': dep.impact_status,
                    'dep_note': dep.impact_note,
                    'dep_marked_at': dep.marked_at,
                    'dep_resolved_at': dep.resolved_at,
                }

        before = snapshot()
        self.assertEqual(before['dep_status'], '可能受影响')
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                json={'impact_status': '待重新编制', 'impact_note': '确认需重新编制，待人工另行发起'})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(resp.get_json()['data']['impact_status'], '待重新编制')
        after = snapshot()
        # 仅依赖状态/备注/确认时间变化（marked_at 保留）
        self.assertEqual(after['dep_status'], '待重新编制')
        self.assertEqual(after['dep_note'], '确认需重新编制，待人工另行发起')
        self.assertEqual(after['dep_marked_at'], before['dep_marked_at'])
        self.assertNotEqual(after['dep_resolved_at'], before['dep_resolved_at'])
        self.assertIsNotNone(after['dep_resolved_at'])
        for key in ('tasks', 'section_status', 'section_version_id', 'section_versions',
                    'version_content', 'version_review_status', 'report_status',
                    'report_current_version', 'review_records', 'deliverables', 'snapshots'):
            self.assertEqual(after[key], before[key], '确认依赖不应改变 %s' % key)
        self.assertEqual(after['section_status'], '待人工审核')
        self.assertEqual(after['version_content'], '正文保持不变-no-side-effect')
        self.assertEqual(after['version_review_status'], '未审核')

        # 无影响仅记录处理结果：resolved_at 按既有服务口径置空
        resp = self.client.post('/api/ai/dependencies/%d/resolve' % dep_id,
                                json={'impact_status': '无影响', 'impact_note': '人工核实后无影响'})
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(self._dep_row(dep_id)['resolved_at'])
        final = snapshot()
        for key in ('tasks', 'section_status', 'section_version_id', 'section_versions',
                    'version_content', 'version_review_status', 'report_status',
                    'report_current_version', 'review_records', 'deliverables', 'snapshots'):
            self.assertEqual(final[key], before[key], '确认依赖不应改变 %s' % key)


if __name__ == '__main__':
    unittest.main()

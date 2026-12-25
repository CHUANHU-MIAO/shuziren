"""F1 报告工作区（report_workspace）静态与模板渲染测试。

说明：
- 路由（GET /project/<pid>/report[/<rid>]）与共享 window.UI 由主会话合并后提供，
  本文件不依赖路由存在，也不依赖 ui.js/ui.css 文件存在。
- 静态用例校验三个新文件存在、关键锚点、安全输出约束（无原生 alert/prompt/confirm、
  无 HTML 字符串拼接）与设计令牌/响应式断点。
- 渲染用例使用临时目录创建 Flask 应用，在 test_request_context 中直接渲染模板，
  不访问任何真实数据库/网络。
"""

import datetime
import json
import os
import re
import secrets
import tempfile
import unittest
from types import SimpleNamespace

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(BASE_DIR, 'web')
TEMPLATE_PATH = os.path.join(WEB_DIR, 'templates', 'report_workspace.html')
JS_PATH = os.path.join(WEB_DIR, 'static', 'js', 'report_workspace.js')
CSS_PATH = os.path.join(WEB_DIR, 'static', 'css', 'report_workspace.css')


def _read(path):
    with open(path, 'r', encoding='utf-8') as handle:
        return handle.read()


class ReportWorkspaceStaticTest(unittest.TestCase):

    def test_three_files_exist_and_are_not_empty(self):
        for path in (TEMPLATE_PATH, JS_PATH, CSS_PATH):
            self.assertTrue(os.path.isfile(path), '文件不存在：%s' % path)
            self.assertGreater(os.path.getsize(path), 1000, '文件内容过少：%s' % path)

    def test_template_extends_base_and_references_local_assets(self):
        html = _read(TEMPLATE_PATH)
        self.assertTrue(html.lstrip().startswith('{% extends "base.html" %}'))
        for block in ('{% block title %}', '{% block extra_head %}', '{% block content %}', '{% block extra_scripts %}'):
            self.assertIn(block, html)
        self.assertIn("url_for('static', filename='css/report_workspace.css')", html)
        self.assertIn("url_for('static', filename='js/report_workspace.js')", html)
        self.assertIn('?v=20261224e', html)
        # 不自行引入外部字体/脚本/样式
        self.assertNotRegex(html, r'<link[^>]+href="https?://')
        self.assertNotRegex(html, r'<script[^>]+src="https?://')

    def test_template_has_key_anchors_and_config_injection(self):
        html = _read(TEMPLATE_PATH)
        for anchor in (
            'id="rwReportSelect"', 'id="rwNewReportBtn"', 'id="rwCreateForm"', 'id="rwCreateName"',
            'id="rwCreateTemplate"', 'id="rwReportStatus"', 'id="rwAdvanceBtn"', 'id="rwAdvanceMenu"',
            'id="rwOutline"', 'id="rwOutlineProgress"', 'id="rwOutlineToggle"',
            'id="rwSectionEmpty"', 'id="rwSectionPane"', 'id="rwSectionTitle"', 'id="rwSectionStatus"',
            'id="rwEditBtn"', 'id="rwSendBtn"', 'id="rwVersionSelect"', 'id="rwReader"', 'id="rwContent"',
            'id="rwEditForm"', 'id="rwEditContent"', 'id="rwSaveBtn"', 'id="rwEditCancel"',
            'id="rwReviewBody"', 'id="rwPanelAi"', 'id="rwPanelOutput"',
            'id="rwDraftBtn"', 'id="rwQualityBtn"', 'id="rwDraftJob"', 'id="rwQualityJob"', 'id="rwQualityResult"',
            'id="rwRecentTasks"', 'id="rwConsistencyBtn"', 'id="rwGenerateBtn"', 'id="rwDeliverables"',
            'id="rwFollowups"', 'id="rwFollowupRefresh"',
        ):
            self.assertIn(anchor, html, '缺少关键锚点：%s' % anchor)
        self.assertIn('role="tablist"', html)
        self.assertEqual(html.count('role="tab"'), 3)
        self.assertEqual(html.count('role="tabpanel"'), 3)
        self.assertIn('window.REPORT_WORKSPACE', html)
        self.assertIn('|tojson', html)
        self.assertIn('/project/detail/{{ p.id }}#reportCard', html)
        self.assertIn('value="government"', html)
        self.assertIn('value="enterprise"', html)
        self.assertIn('推进下一阶段', html)
        self.assertIn('AI 起草本章', html)
        self.assertIn('质量审查（全篇）', html)
        self.assertIn('新建报告', html)
        # 不把 Jinja 变量拼进 JS 字符串 / 内联事件
        self.assertNotIn('{{ p.', html.split('window.REPORT_WORKSPACE')[1])
        self.assertNotRegex(html, r'\son(click|change|submit|input)=')
        self.assertNotRegex(html, r'\b(alert|prompt|confirm)\s*\(')

    def test_js_uses_safe_dom_apis_and_expected_contract(self):
        js = _read(JS_PATH)
        self.assertIn('window.REPORT_WORKSPACE', js)
        self.assertIn('REPORT_WORKSPACE || {}', js)
        for token in (
            "'/api/ai/projects/'", "'/api/ai/tasks'", "'/api/ai/reports/'", "'/api/ai/sections/'",
            "'/api/ai/followups/'", 'wf-11-report-section-drafting', 'wf-12-report-quality-review',
            'PATCH', 'visibilitychange', 'replaceState', "'#sec-'", 'textContent',
            'function api(', 'withBusy', 'ui.confirm(', 'ui.busy(',
        ):
            self.assertIn(token, js, 'JS 缺少契约标识：%s' % token)
        # 原生弹窗与 HTML 字符串拼接一律禁止
        self.assertNotRegex(js, r'(?<![\w.])(alert|prompt|confirm)\s*\(')
        self.assertNotIn('window.confirm', js)
        self.assertNotIn('window.alert', js)
        self.assertNotIn('window.prompt', js)
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write'):
            self.assertNotIn(forbidden, js, '禁止使用 %s' % forbidden)
        # 轮询终态集合与 3 秒间隔
        self.assertIn("var JOB_STOP = ['已完成', '失败', '已取消', '等待人工'];", js)
        self.assertIn('var POLL_MS = 3000;', js)
        # 关键三栏/哈希/权限状态标识
        for token in ('rwOutline', 'rwSectionPane', 'rwReviewBody', 'state.filter', 'hashchange', 'canReview', 'canEdit'):
            self.assertIn(token, js)
        # 保存时沿用当前版本 source_reference，而不是无条件传空数组
        self.assertIn('payload.source_reference = Array.isArray(currentVersion.source_reference)', js)
        self.assertIn("content_format: 'markdown'", js)

    def test_css_tokens_three_columns_and_responsive_stack(self):
        css = _read(CSS_PATH)
        lower = css.lower()
        for color in ('#1e3a5f', '#2563eb', '#059669', '#f8fafc', '#0f172a', '#475569', '#e4e7eb', '#dc2626'):
            self.assertIn(color, lower, '缺少 UI-001 令牌：%s' % color)
        self.assertIn('@media (min-width: 1200px)', css)
        self.assertIn('@media (max-width: 1199.98px)', css)
        self.assertIn('grid-template-columns: minmax(250px, 300px) minmax(0, 1fr) minmax(300px, 360px)', css)
        self.assertIn('prefers-reduced-motion', css)
        self.assertNotIn('@import', css)
        self.assertNotRegex(css, r'url\(\s*["\']?https?://')
        # 所有样式规则限定在 rw- 前缀/ .rw-page 下，避免污染其他页面
        css_no_comments = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
        selectors = re.findall(r'^([^{}@/][^{}]*)\{', css_no_comments, flags=re.M)
        for selector in selectors:
            stripped = selector.strip()
            if not stripped or stripped.startswith('@'):
                continue
            self.assertIn('rw-', stripped, '发现未加 rw- 作用域的选择器：%s' % stripped[:80])


class ReportWorkspaceTemplateRenderTest(unittest.TestCase):
    """轻量模板渲染：不依赖 report_workspace 路由是否存在。"""

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-rw-render-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER', 'STANDARD_FILES_FOLDER',
            'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD', 'AI_TASK_SCHEDULER_ENABLED',
            'AI_TASK_RETRY_BACKOFF_SECONDS', 'AI_TASK_MAX_RETRIES', 'AI_SERVICE_TOKEN',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name.replace('\\', '/') + '/rw_render.db'
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'Rw7Init-' + secrets.token_urlsafe(12)
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_TASK_RETRY_BACKOFF_SECONDS = 0
        Config.AI_TASK_MAX_RETRIES = 2
        Config.AI_SERVICE_TOKEN = 'svc-' + secrets.token_urlsafe(24)
        try:
            from web.app import create_app
            cls.app = create_app()
            cls.app.config['TESTING'] = True
            cls._created = True
        except Exception as error:  # 环境无法初始化临时应用时跳过渲染用例并写明原因
            cls._created = False
            cls._skip_reason = '%s: %s' % (type(error).__name__, error)

    @classmethod
    def tearDownClass(cls):
        from web.config import Config
        if getattr(cls, '_created', False):
            try:
                from web.extensions import db
                with cls.app.app_context():
                    db.session.remove()
                    db.engine.dispose()
            except Exception:
                pass
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    def setUp(self):
        if not getattr(self.__class__, '_created', False):
            self.skipTest('临时应用初始化失败：' + getattr(self.__class__, '_skip_reason', ''))

    def _render(self, **overrides):
        from flask import render_template
        context = dict(
            p=SimpleNamespace(id=4242, name='合成测试项目'),
            initial_report_id=77,
            role='engineer',
            is_owner=True,
            can_edit=True,
            can_review=True,
            active_page='my',
        )
        context.update(overrides)
        with self.app.test_request_context('/project/4242/report/77'):
            return render_template('report_workspace.html', **context)

    def _config(self, html):
        match = re.search(r'window\.REPORT_WORKSPACE = (\{.*?\});', html, flags=re.S)
        self.assertIsNotNone(match, '未找到 window.REPORT_WORKSPACE 配置')
        return json.loads(match.group(1))

    def test_render_editor_owner(self):
        html = self._render()
        config = self._config(html)
        self.assertEqual(config['projectId'], 4242)
        self.assertEqual(config['initialReportId'], 77)
        self.assertEqual(config['role'], 'engineer')
        self.assertTrue(config['isOwner'])
        self.assertTrue(config['canEdit'])
        self.assertTrue(config['canReview'])
        self.assertIn('id="rwNewReportBtn"', html)
        self.assertIn('id="rwAdvanceBtn"', html)
        self.assertIn('id="rwDraftBtn"', html)
        self.assertIn('id="rwGenerateBtn"', html)
        self.assertIn('report_workspace.css', html)
        self.assertIn('report_workspace.js', html)
        self.assertNotRegex(html, r'\b(alert|prompt)\s*\(')

    def test_render_readonly_visitor_hides_edit_controls(self):
        html = self._render(role='visitor', is_owner=False, can_edit=False, can_review=False, initial_report_id=None)
        config = self._config(html)
        self.assertFalse(config['canEdit'])
        self.assertFalse(config['canReview'])
        self.assertIsNone(config['initialReportId'])
        for hidden_control in ('rwNewReportBtn', 'rwCreateForm', 'rwAdvanceBtn', 'rwDraftBtn', 'rwGenerateBtn'):
            self.assertNotIn('id="%s"' % hidden_control, html, '只读用户不应看到编辑控件：%s' % hidden_control)
        self.assertIn('仅管理员或项目负责人可发起 AI 起草与质量审查。', html)
        self.assertIn('请选择左侧章节', html)

    def test_render_escapes_project_name(self):
        html = self._render(p=SimpleNamespace(id=4242, name='<b>测试</b> & "引号"'))
        self.assertNotIn('<b>测试</b>', html)
        self.assertIn('&lt;b&gt;测试&lt;/b&gt;', html)

    def test_render_other_engineer_can_edit_but_not_review_panel(self):
        # can_edit=True、can_review=False：模板仍输出编辑按钮；审核权限由 JS 读取 canReview 控制
        html = self._render(role='engineer', is_owner=False, can_edit=True, can_review=False)
        config = self._config(html)
        self.assertTrue(config['canEdit'])
        self.assertFalse(config['canReview'])
        self.assertIn('id="rwDraftBtn"', html)


if __name__ == '__main__':
    unittest.main()

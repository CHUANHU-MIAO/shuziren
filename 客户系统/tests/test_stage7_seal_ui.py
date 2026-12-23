"""阶段 7 / F3c-1：签章页 UI-001 重构回归测试。

覆盖：
1. 工程师 / 管理员登录后 GET /seal/ 200：页面标题、“签章”h1、说明文案、关键锚点、
   字段 name、资质/印章单选控件（role=radiogroup/radio + aria-checked 默认值）、
   reviewer_options 下拉渲染、seal.css / seal.js 外链、无内联脚本与内联事件；
2. 模板静态约束：extends base.html、无 <style>、无内联脚本逻辑、无 on* 处理器、
   无标记字符串拼接关键字、无内联 style 属性；
3. 静态资产：/static/js/seal.js 与 /static/css/seal.css 200，JS 保留原接口路径与
   表单字段名、无原生弹窗与标记字符串写入、使用 textContent / addEventListener /
   aria-checked；CSS 含 UI-001 令牌、系统字体栈、媒体查询、焦点与减弱动效规则；
4. 访客 GET /seal/ 302 到 /home 且不渲染签章页；匿名访问跳转登录；
5. 极小集成：原 /seal/api/parse 与 /seal/api/generate 对“无文件”的校验返回保持不变
   （不上传真实文件、不调用 Dify、不连外网）。

全部使用临时 SQLite 与合成用户；不读写生产数据库、不读取密钥。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_seal_ui -v
"""

import datetime
import os
import re
import secrets
import tempfile
import unittest
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1] / 'web'
TEMPLATE_PATH = WEB_DIR / 'templates' / 'seal.html'
JS_PATH = WEB_DIR / 'static' / 'js' / 'seal.js'
CSS_PATH = WEB_DIR / 'static' / 'css' / 'seal.css'

REVIEWERS = ('马立亚', '杨亚杰', '吴梦莹', '张喆')


class Stage7SealUiTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config

        cls._password = 'SealUi-' + secrets.token_urlsafe(15)
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-seal-ui-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'FOLLOWUP_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'seal_ui.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = secrets.token_urlsafe(32)
        Config.ADMIN_INITIAL_PASSWORD = 'SealUiInit-' + secrets.token_urlsafe(12)
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.FOLLOWUP_SCHEDULER_ENABLED = False

        from web.app import create_app
        from web.extensions import db
        from web.models import User

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        cls.usernames = {
            'engineer': 'seal_ui_eng',
            'admin': 'seal_ui_admin',
            'visitor': 'seal_ui_visitor',
        }
        with cls.app.app_context():
            now = datetime.datetime.utcnow()
            for key, role in (('engineer', 'engineer'), ('admin', 'admin'), ('visitor', 'visitor')):
                user = User(
                    username=cls.usernames[key],
                    role=role,
                    last_active_time=now,
                )
                user.set_password(cls._password)
                db.session.add(user)
            db.session.commit()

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
            data={'username': self.usernames[key], 'password': self._password},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, '登录应成功重定向')
        response.close()
        return client

    def _get_seal_page(self, key):
        client = self._login_client(key)
        response = client.get('/seal/', follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        response.close()
        return client, html

    # ---------- 工程师 / 管理员页面 ----------

    def test_engineer_page_renders_ui001_structure_and_anchors(self):
        _client, html = self._get_seal_page('engineer')

        self.assertIn('<title>签章 · 项目管理系统</title>', html)
        self.assertIn('<h1 class="sealp-title">签章</h1>', html)
        self.assertIn('上传报告封面，核对信息并选择资质印章，生成签章成稿', html)
        self.assertIn('原报告格式零改动', html)

        # 外链样式与脚本（由 extra_head / extra_scripts 引入）
        self.assertIn('/static/css/seal.css?v=20261223', html)
        self.assertIn('/static/js/seal.js?v=20261223', html)

        # 关键锚点
        for anchor in (
            'id="sealPage"', 'id="errBox"', 'id="uploadStep"', 'id="drop"', 'id="file"',
            'id="fileInfo"', 'id="infoStep"', 'id="projectName"', 'id="reportType"',
            'id="reviewer"', 'id="choiceStep"', 'id="goBtn"', 'id="goLabel"',
            'id="progressWrap"', 'id="progressBar"', 'id="progressText"',
            'id="progressHint"', 'id="result"', 'id="okLine"', 'id="savedName"',
            'id="pdfLink"', 'id="threeLink"',
        ):
            self.assertIn(anchor, html, '页面缺少锚点: %s' % anchor)

        # 接口地址经 data-* 传入，不在脚本里硬编码模板变量
        self.assertIn('data-api-parse="/seal/api/parse"', html)
        self.assertIn('data-api-generate="/seal/api/generate"', html)

        # 表单字段：可见 label + 与 API 对齐的 name
        self.assertIn('<label class="sealp-label" for="projectName">', html)
        self.assertIn('<label class="sealp-label" for="reportType">', html)
        self.assertIn('<label class="sealp-label" for="reviewer">', html)
        self.assertIn('id="projectName" name="project_name"', html)
        self.assertIn('id="reportType" name="report_type"', html)
        self.assertIn('id="reviewer" name="reviewer"', html)
        self.assertIn('aria-required="true"', html)
        self.assertIn('accept=".pdf,.docx"', html)
        self.assertIn('200MB', html)

        # 无障碍语义
        self.assertRegex(html, r'<div id="errBox" class="sealp-alert" role="alert" tabindex="-1" hidden>')
        self.assertRegex(html, r'id="progressWrap" role="progressbar"')
        self.assertIn('aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"', html)
        self.assertIn('id="fileInfo" role="status" aria-live="polite"', html)
        self.assertIn('id="progressHint" role="status" aria-live="polite"', html)
        self.assertIn('aria-labelledby="uploadTitle" aria-busy="false"', html)
        self.assertIn('id="drop" aria-describedby="uploadDesc fileInfo" aria-busy="false"', html)

        # 资质 / 印章选择：可访问的单选按钮组，默认乙级 + 公章（与原模板一致）
        self.assertEqual(html.count('role="radiogroup"'), 2)
        self.assertEqual(html.count('role="radio"'), 4)
        self.assertIn('role="radiogroup" aria-label="资质等级"', html)
        self.assertIn('role="radiogroup" aria-label="印章类型"', html)
        self.assertIn('role="radio" aria-checked="false" data-level="甲级"', html)
        self.assertIn('role="radio" aria-checked="true" data-level="乙级"', html)
        self.assertIn('role="radio" aria-checked="true" data-seal="公章"', html)
        self.assertIn('role="radio" aria-checked="false" data-seal="技术成果章"', html)
        self.assertEqual(html.count('class="sealp-option active"'), 2)
        self.assertIn('甲032024011415', html)
        self.assertIn('乙032025010063', html)

        # 中文步骤与操作文案
        for text in ('选择报告文件', '选择文件后自动识别', '核对封面信息', '选择资质与印章',
                     '资质等级', '印章类型', '生成盖章成稿', '使用说明', '下载成稿',
                     '下载三页文档（核对用）'):
            self.assertIn(text, html, '页面缺少文案: %s' % text)

        # reviewer_options 已由后端渲染，默认选中马立亚
        for name in REVIEWERS:
            self.assertIn('value="%s"' % name, html, '缺少校对人员选项: %s' % name)
        self.assertIn('<option value="马立亚" selected>马立亚</option>', html)

    def test_admin_page_renders_and_has_no_inline_handlers_in_main(self):
        _client, html = self._get_seal_page('admin')

        self.assertIn('<h1 class="sealp-title">签章</h1>', html)
        self.assertIn('id="goBtn"', html)

        main_html = html.split('<main id="main-content"', 1)[1].split('</main>', 1)[0]
        self.assertIsNone(
            re.search(r'\son[a-zA-Z]+\s*=', main_html),
            '主内容区不应包含 onclick/onerror/onchange 等内联事件处理器',
        )
        for forbidden in ('onclick=', 'onerror=', 'onchange=', 'javascript:'):
            self.assertNotIn(forbidden, main_html, forbidden)

    # ---------- 访客 / 匿名 ----------

    def test_visitor_is_redirected_without_rendering_page(self):
        client = self._login_client('visitor')
        response = client.get('/seal/', follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers['Location'].endswith('/home'),
                        response.headers['Location'])
        response.close()

    def test_anonymous_is_redirected_to_login(self):
        client = self.app.test_client()
        response = client.get('/seal/', follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/auth/login', response.headers['Location'])
        response.close()

    # ---------- 静态资源 ----------

    def test_static_seal_js_served_dom_safe_and_keeps_contract(self):
        client = self.app.test_client()
        response = client.get('/static/js/seal.js')
        self.assertEqual(response.status_code, 200)
        js = response.get_data(as_text=True)
        response.close()

        for keyword in (
            '/seal/api/parse', '/seal/api/generate',
            'addEventListener', 'aria-checked', 'role', 'FormData', 'fetch(',
            "append('file'", "append('original_name'", "append('project_name'",
            "append('report_type'", "append('reviewer'", "append('level'",
            "append('seal_type'", 'setTimeout', 'clearTimeout', 'visibilitychange',
            'pagehide', 'pageshow', 'safeHref', 'textContent', 'classList',
            'data-level', 'data-seal', '乙级', '公章', 'AbortController',
            '正在识别封面', '正在生成', '重新生成', '识别完成', '请手动填写',
        ):
            self.assertIn(keyword, js, 'seal.js 缺少约定实现: %s' % keyword)

        for forbidden in ('innerHTML', 'outerHTML', 'document.write',
                          'insertAdjacentHTML', 'eval(', 'new Function', 'javascript:'):
            self.assertNotIn(forbidden, js, 'seal.js 不应包含: %s' % forbidden)
        self.assertIsNone(
            re.search(r'\b(?:alert|confirm|prompt)\s*\(', js),
            'seal.js 不应调用原生 alert/confirm/prompt',
        )
        # 动态文本只用 textContent / value / 属性写入
        self.assertNotRegex(js, r'\.insertAdjacentText\s*\(')

    def test_static_seal_css_matches_ui001_tokens_and_accessibility(self):
        client = self.app.test_client()
        response = client.get('/static/css/seal.css')
        self.assertEqual(response.status_code, 200)
        css = response.get_data(as_text=True)
        response.close()

        for token in ('#1E3A5F', '#2563EB', '#059669', '#047857', '#F8FAFC',
                      '#FFFFFF', '#0F172A', '#475569', '#E4E7EB', '#DC2626'):
            self.assertIn(token, css, 'seal.css 缺 UI-001 令牌: %s' % token)
        self.assertIn('"Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif', css)
        self.assertIn('.sealp-page', css)
        self.assertIn('@media (max-width: 980px)', css)
        self.assertIn('@media (max-width: 640px)', css)
        self.assertIn('@media (max-width: 390px)', css)
        self.assertIn(':focus-visible', css)
        self.assertIn('prefers-reduced-motion', css)
        self.assertIn('.sealp-option[aria-checked="true"]', css)
        self.assertIn('overflow-wrap: anywhere', css)
        self.assertIn('min-height: 44px', css)
        # 专属前缀边界：不定义标准文件库 (.sl-) 或其它页面组件
        self.assertNotRegex(css, r'\.sl-')
        self.assertNotRegex(css, r'(^|\s)\.mw-')
        for forbidden in ('@import', 'http://', 'https://', 'fonts.googleapis.com',
                          'fonts.gstatic.com'):
            self.assertNotIn(forbidden, css, 'seal.css 不应包含: %s' % forbidden)

    # ---------- 模板静态约束 ----------

    def test_template_has_no_inline_style_script_or_event_handlers(self):
        template = TEMPLATE_PATH.read_text(encoding='utf-8')

        self.assertIn('{% extends "base.html" %}', template)
        self.assertIn('{% block title %}签章 · 项目管理系统{% endblock %}', template)
        self.assertIn("filename='css/seal.css'", template)
        self.assertIn("filename='js/seal.js'", template)
        self.assertNotIn('<style', template.lower())
        self.assertNotIn('style=', template.lower())

        script_tags = re.findall(r'<script\b[^>]*>', template, flags=re.IGNORECASE)
        self.assertEqual(len(script_tags), 1, '只应通过一个外链 script 加载 seal.js')
        for tag in script_tags:
            self.assertIn('src=', tag)
        self.assertNotRegex(template, r'<script\b(?![^>]*\bsrc=)[^>]*>')

        for forbidden in ('innerHTML', 'outerHTML', 'document.write', 'insertAdjacentHTML',
                          'onclick=', 'onsubmit=', 'onchange=', 'oninput=', 'onerror=',
                          'onload=', 'onkeydown=', 'onkeyup=', 'javascript:', 'http://',
                          'https://'):
            self.assertNotIn(forbidden, template, 'seal.html 不应包含: %s' % forbidden)
        self.assertIsNone(re.search(r'\son[a-zA-Z]+\s*=', template),
                          '模板不应包含任何 on* 内联事件处理器')

        # 服务端数据注入方式：reviewer_options 用 Jinja 自动转义，接口地址走 data-* 属性
        self.assertIn('{% for name in reviewer_options %}', template)
        self.assertIn('<option value="{{ name }}"', template)
        self.assertIn("{{ url_for('seal.parse_cover') }}", template)
        self.assertIn("{{ url_for('seal.generate') }}", template)

    # ---------- 极小集成：既有 API 的校验行为未变 ----------

    def test_parse_api_without_file_keeps_original_validation(self):
        client = self._login_client('engineer')
        response = client.post('/seal/api/parse', data={})
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        response.close()
        self.assertEqual(payload, {'ok': False, 'error': '请先选择报告文件（PDF 或 Word）'})

    def test_generate_api_rejects_unsupported_extension(self):
        import io

        client = self._login_client('engineer')
        response = client.post(
            '/seal/api/generate',
            data={'file': (io.BytesIO(b'not a pdf'), 'note.txt')},
            content_type='multipart/form-data',
        )
        payload = response.get_json()
        code = response.status_code
        response.close()
        if not payload or payload.get('error') == '签章引擎未就绪，请联系管理员安装依赖':
            self.skipTest('当前环境未安装签章引擎依赖，跳过上传校验集成断言')
        self.assertEqual(code, 200)
        self.assertEqual(payload, {'ok': False, 'error': '仅支持 .pdf 或 .docx 格式'})

    def test_parse_api_without_file_for_visitor_is_forbidden(self):
        client = self._login_client('visitor')
        response = client.post('/seal/api/parse', data={})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json(), {'ok': False, 'error': '访客账号无签章权限'})
        response.close()


if __name__ == '__main__':
    unittest.main()

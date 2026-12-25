"""阶段 7：报告工作区中栏正文阅读渲染与清洗测试。

覆盖：
1. 静态契约：中间区把版本内容交给 renderReportContent（DOM API + textContent），
   不再把原始 Markdown 直接写入 #rwContent；无 HTML 字符串注入 API；
   模板 #rwContent 为可承载块级正文的容器并启用 CSS 版本 20261224e；
   CSS 具备正文首行缩进/分级标题/列表/表格等阅读排版；
2. Node 轻量执行清洗/渲染辅助纯函数：来源标记剥离、来源引用块剔除、
   “待确认事项”整节剔除（含嵌套标题）、过程话术按句剔除、标题/表格标注处理、
   重复章节标题跳过、表格行拆分等（与 Word 侧 report_document_cleaner 同口径）；
3. 原始内容不被修改：清洗函数是纯函数（输入字符串不原地变化），
   阅读分支不改 state.versions / 版本内容。

运行：cd 客户系统 && python -m unittest tests.test_stage7_report_body_render -v
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(BASE_DIR, 'web')
TEMPLATE_PATH = os.path.join(WEB_DIR, 'templates', 'report_workspace.html')
JS_PATH = os.path.join(WEB_DIR, 'static', 'js', 'report_workspace.js')
CSS_PATH = os.path.join(WEB_DIR, 'static', 'css', 'report_workspace.css')


def _read(path):
    with open(path, 'r', encoding='utf-8') as handle:
        return handle.read()


NODE_HARNESS = r"""
'use strict';
const fs = require('fs');
const vm = require('vm');
const jsPath = process.argv[2];
let src = fs.readFileSync(jsPath, 'utf8');
const hook = '\nwindow.__RW_TEST__ = { cleanReportMarkdown: cleanReportMarkdown, cleanReportInlineText: cleanReportInlineText, cleanReportTokenText: cleanReportTokenText, splitReportTableRow: splitReportTableRow, isReportTableSeparatorRow: isReportTableSeparatorRow, isDuplicateSectionHeading: isDuplicateSectionHeading };\n';
src = src.replace(/\}\)\(\);\s*$/, hook + '})();');
const sandbox = {
    window: {},
    document: {
        readyState: 'loading',
        addEventListener: function () {},
        createElement: function (tag) { return { tagName: tag }; },
        createTextNode: function (text) { return { nodeValue: text }; }
    },
    console: console
};
vm.createContext(sandbox);
vm.runInContext(src, sandbox, { filename: 'report_workspace.js' });
const api = sandbox.window.__RW_TEST__;
const section = { section_code: '1.2', section_title: '项目单位概况' };
const md = [
    '### 1.2 项目单位概况',
    '【已有事实】项目单位为磁县民政局（已确认）。项目联系人待确认。',
    '【AI分析】项目单位现有干部职工 42 人。',
    '## 1.2.1 基本情况',
    '项目单位财务管理制度健全（项目事实待确认）。项目单位已开展前期调研。',
    '在任务授权材料与检索资料中均无记载，暂无法列示，须由项目单位提供证明材料后补充：项目总建筑面积、总投资。',
    '核验状态为"待确认"。',
    '项目总投资 12,600 万元（已确认）。',
    '【来源引用】',
    '· [knowledge] 304号知识库',
    '· [file] 建设方案0422.docx',
    '',
    '## 待确认事项',
    '### 子项一',
    '待确认事项内容。',
    '#### 更深的子项',
    '仍然属于待确认整节。',
    '## 后续章节',
    '- 保留列表项（已确认）',
    '- 待确认的列表项。',
    '- 保留第二项',
    '| 指标 | 数值 | 状态 |',
    '| --- | --- | --- |',
    '| 总建筑面积 | 18600 ㎡（待确认） | 正常 |',
    '| 总投资 | 待确认 | 待确认 |',
    '| 床位 | 320 张 | 正常 |',
    '1. 第一项（已确认）',
    '2. 第二项',
    '**加粗**与*斜体*',
    '### 1.2 项目单位概况'
].join('\n');
const plainPending = [
    '正常开头。',
    '**待确认事项**',
    '待确认说明。',
    '仍未结束。',
    '### 下一节标题',
    '下一节正文（已确认）。'
].join('\n');
const sourceInline = [
    '正文保留【来源引用】后续引用内容',
    '第二行引用条目',
    '',
    '下一段正常内容。'
].join('\n');
const result = {
    cleaned: api.cleanReportMarkdown(md, section),
    plain_pending: api.cleanReportMarkdown(plainPending, null),
    inline_source: api.cleanReportMarkdown(sourceInline, null),
    inline_text: api.cleanReportInlineText('项目单位财务管理制度健全（项目事实待确认）。项目单位已开展前期调研。'),
    token_cell: api.cleanReportTokenText('18600 ㎡（待确认）'),
    token_heading: api.cleanReportTokenText('### 建设规模（待确认）'),
    marker_only: api.cleanReportInlineText('【已有事实】项目选址已明确（已确认）。'),
    table_cells: api.splitReportTableRow('| 指标 | 数值 |'),
    table_sep: api.isReportTableSeparatorRow(['---', ':---:', '---:']),
    table_sep_bad: api.isReportTableSeparatorRow(['---', '数值']),
    dup_heading: [
        api.isDuplicateSectionHeading('1.2 项目单位概况', section),
        api.isDuplicateSectionHeading('项目单位概况：', section),
        api.isDuplicateSectionHeading('1.2.1 基本情况', section)
    ]
};
process.stdout.write(JSON.stringify(result));
"""


class ReportBodyRenderStaticTest(unittest.TestCase):

    def test_reader_uses_dom_rendering_not_raw_markdown(self):
        js = _read(JS_PATH)
        self.assertIn('function renderReportContent(host, content, section)', js)
        self.assertIn('renderReportContent(content, viewVersion.content, section)', js)
        self.assertIn('function cleanReportMarkdown(text, section)', js)
        self.assertIn('function appendReportInline(parent, text)', js)
        self.assertIn("make('table', 'rw-md-table')", js)
        self.assertIn("document.createElement(best.tag)", js)
        self.assertIn("document.createTextNode", js)
        # 不再把阅读版本原文直接 textContent 到 #rwContent（编辑仍写 textarea 原 Markdown）
        self.assertNotIn("content.textContent = (viewVersion && viewVersion.content) ? viewVersion.content", js)
        self.assertNotIn("content.textContent = viewVersion.content", js)
        self.assertIn("content.textContent = '（本版本暂无正文内容）'", js)
        # 安全：禁止任何 HTML 字符串注入；加粗/斜体只用 DOM 节点
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write'):
            self.assertNotIn(forbidden, js, '禁止使用 %s' % forbidden)
        # 仍保留文本编辑模式写入原始 Markdown
        self.assertIn("ta.value = state.editing.originalContent", js)

    def test_template_reader_container_and_asset_version(self):
        html = _read(TEMPLATE_PATH)
        self.assertIn('<div id="rwContent" class="rw-content rw-prose"></div>', html)
        self.assertNotIn('<pre id="rwContent"', html)
        self.assertIn("report_workspace.js') }}?v=20261224e", html)
        self.assertIn("report_workspace.css') }}?v=20261224e", html)
        self.assertNotIn('20261224d', html)

    def test_css_has_report_prose_styles_and_rw_scope(self):
        css = _read(CSS_PATH)
        for token in (
            '.rw-content.rw-prose', '.rw-content .rw-md-p', 'text-indent: 2em',
            '.rw-content .rw-md-heading', '.rw-content .rw-md-h1', '.rw-content .rw-md-h4',
            '.rw-content .rw-md-list', '.rw-content .rw-md-table-wrap', '.rw-content .rw-md-table',
            'border-collapse: collapse', 'border: 1px solid var(--rw-border-strong)',
            '.rw-content .rw-md-table th', '.rw-content .rw-md-quote',
        ):
            self.assertIn(token, css, '缺少阅读排版规则：%s' % token)
        content_block = re.search(r'\.rw-content \{.*?\}', css, flags=re.S).group(0)
        self.assertNotIn('white-space: pre-wrap', content_block)
        css_no_comments = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
        selectors = re.findall(r'^([^{}@/][^{}]*)\{', css_no_comments, flags=re.M)
        for selector in selectors:
            stripped = selector.strip()
            if not stripped or stripped.startswith('@'):
                continue
            self.assertIn('rw-', stripped, '发现未加 rw- 作用域的选择器：%s' % stripped[:80])


class ReportBodyRenderBehaviorTest(unittest.TestCase):

    @unittest.skipUnless(shutil.which('node'), '本机无 node，跳过 JS 清洗规则执行测试')
    def test_clean_rules_execute_in_node(self):
        with tempfile.TemporaryDirectory(prefix='xmglxtv5-rw-clean-') as tempdir:
            harness = os.path.join(tempdir, 'run_clean.cjs')
            with open(harness, 'w', encoding='utf-8') as handle:
                handle.write(NODE_HARNESS)
            proc = subprocess.run(
                ['node', harness, JS_PATH],
                capture_output=True, text=True, encoding='utf-8', timeout=30,
            )
        self.assertEqual(proc.returncode, 0, 'node 执行失败：%s\n%s' % (proc.stdout, proc.stderr))
        data = json.loads(proc.stdout)
        expected_cleaned = '\n'.join([
            '项目单位为磁县民政局。',
            '项目单位现有干部职工 42 人。',
            '## 1.2.1 基本情况',
            '项目单位已开展前期调研。',
            '项目总投资 12,600 万元。',
            '',
            '## 后续章节',
            '- 保留列表项',
            '- 保留第二项',
            '| 指标 | 数值 | 状态 |',
            '| --- | --- | --- |',
            '| 总建筑面积 | 18600 ㎡ | 正常 |',
            '| 总投资 |  |  |',
            '| 床位 | 320 张 | 正常 |',
            '1. 第一项',
            '2. 第二项',
            '**加粗**与*斜体*',
        ])
        self.assertEqual(data['cleaned'], expected_cleaned)
        # 普通行“待确认事项”标题跳到下一个 Markdown 标题；只去（已确认）保留真实内容
        self.assertEqual(data['plain_pending'], '正常开头。\n### 下一节标题\n下一节正文。')
        # 行内【来源引用】之后的引用内容剥离，空行后恢复
        self.assertEqual(data['inline_source'], '正文保留\n\n下一段正常内容。')
        self.assertEqual(data['inline_text'], '项目单位已开展前期调研。')
        self.assertEqual(data['token_cell'], '18600 ㎡')
        self.assertEqual(data['token_heading'], '### 建设规模')
        self.assertEqual(data['marker_only'], '项目选址已明确。')
        self.assertEqual(data['table_cells'], ['指标', '数值'])
        self.assertIs(data['table_sep'], True)
        self.assertIs(data['table_sep_bad'], False)
        self.assertEqual(data['dup_heading'], [True, True, False])


if __name__ == '__main__':
    unittest.main()

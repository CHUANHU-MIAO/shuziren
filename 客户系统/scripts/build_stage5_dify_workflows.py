# -*- coding: utf-8 -*-
"""阶段5 Dify 工作流自动构建脚本（WF-04~09、WF-11、WF-12）。

用途：
    在 Dify 1.21.0 控制台批量创建/更新报告编制链路的 8 个工作流应用：
    - 写入草稿图（上下文先行 / 计算只走工具 / 引用不造假 / 幂等防重复）
    - 设置应用环境变量（biz_base_url / ai_service_token，令牌为 secret 类型）
    - 发布工作流
    - 创建应用 API Key 并合并写入仓库根目录 .env 的 DIFY_WORKFLOW_API_KEYS

安全约束：
    - 控制台凭据只通过命令行参数或环境变量 DIFY_CONSOLE_EMAIL / DIFY_CONSOLE_PASSWORD 传入，
      本脚本与输出均不落盘、不写入仓库；
    - AI 服务令牌默认读取仓库根目录 .env 的 AI_SERVICE_TOKEN，只注入 Dify 应用环境变量（secret），
      不写入任何提示词、代码节点或日志。

用法示例：
    python 客户系统/scripts/build_stage5_dify_workflows.py \
        --base http://192.168.1.245:8080 \
        --email <控制台邮箱> --password <控制台密码> \
        --biz-base-url http://192.168.1.140:5005

    可选：--only wf-04,wf-11 指定工作流；--no-publish 只写草稿不发布；--no-env 不改 .env。
"""

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
DEFAULT_BIZ_BASE_URL = 'http://192.168.1.140:5005'

# 304 号可研大纲知识库（WF-03 草稿中已确认的 dataset_id）
DATASET_304 = '101d2986-b65e-42e0-bfd5-f1186d2cb3af'
MODEL = {
    'provider': 'langgenius/deepseek/deepseek',
    'name': 'deepseek-v4-flash',
    'mode': 'chat',
    'completion_params': {'temperature': 0.3},
}

WORKFLOW_NAMES = {
    'wf-04': ('wf-04-project-background', 'WF-04 项目背景分析'),
    'wf-05': ('wf-05-construction-conditions', 'WF-05 建设条件分析'),
    'wf-06': ('wf-06-market-analysis', 'WF-06 市场分析'),
    'wf-07': ('wf-07-investment-assist', 'WF-07 投资估算辅助'),
    'wf-08': ('wf-08-finance-assist', 'WF-08 财务分析辅助'),
    'wf-09': ('wf-09-energy-assist', 'WF-09 能耗分析辅助'),
    'wf-11': ('wf-11-report-section-drafting', 'WF-11 报告章节编制'),
    'wf-12': ('wf-12-report-quality-review', 'WF-12 报告质量审查'),
}


# ---------------------------------------------------------------- 控制台客户端

class ConsoleClient:
    """Dify 控制台会话：登录后用 Cookie + X-CSRF-Token 头调用控制台 API。"""

    def __init__(self, base_url, email, password):
        self.base = base_url.rstrip('/')
        self.email = email
        self.password = password
        self.csrf = None
        self.access = None
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def login(self):
        pw = base64.b64encode(self.password.encode('utf-8')).decode('ascii')
        req = urllib.request.Request(
            self.base + '/console/api/login',
            data=json.dumps({'email': self.email, 'password': pw,
                             'remember_me': True}).encode('utf-8'),
            headers={'Content-Type': 'application/json'})
        resp = self.opener.open(req, timeout=30)
        resp.read()
        cookies = {}
        for header in resp.headers.get_all('Set-Cookie') or []:
            key, _, value = header.partition('=')
            cookies[key.strip()] = value.split(';')[0]
        self.csrf = cookies.get('csrf_token')
        self.access = cookies.get('access_token')
        if not self.csrf or not self.access:
            raise RuntimeError('登录响应缺少会话 Cookie，无法继续')
        print('[登录] Dify 控制台会话建立成功')

    def request(self, method, path, payload=None):
        headers = {
            'Cookie': 'csrf_token=%s; access_token=%s' % (self.csrf, self.access),
            'X-CSRF-Token': self.csrf,
        }
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(self.base + path, data=data,
                                     headers=headers, method=method)
        try:
            resp = self.opener.open(req, timeout=90)
        except urllib.error.HTTPError as err:
            body = err.read().decode('utf-8', 'replace')
            raise RuntimeError('%s %s -> HTTP %d: %s'
                               % (method, path, err.code, body[:600])) from None
        body = resp.read().decode('utf-8', 'replace')
        return json.loads(body) if body else {}

    def request_raw(self, method, path, payload=None):
        """允许失败的请求，返回 (ok, 响应对象或错误信息)。"""
        try:
            return True, self.request(method, path, payload)
        except Exception as err:  # noqa: BLE001 —— 逐项尝试环境变量等端点时容忍失败
            return False, str(err)


# ---------------------------------------------------------------- 图构建助手

def _node(nid, ntype, title, data, x, y, height=100):
    return {
        'id': nid,
        'type': 'custom',
        'data': dict(data, type=ntype, title=title),
        'position': {'x': x, 'y': y},
        'positionAbsolute': {'x': x, 'y': y},
        'sourcePosition': 'right',
        'targetPosition': 'left',
        'width': 242,
        'height': height,
        'selected': False,
        'zIndex': 0,
    }


def _edge(source, target, source_type, target_type, source_handle='source'):
    return {
        'id': '%s-source-%s-target' % (source, target),
        'source': source,
        'target': target,
        'sourceHandle': source_handle,
        'targetHandle': 'target',
        'type': 'custom',
        'zIndex': 0,
        'data': {'isInIteration': False, 'isInLoop': False,
                 'sourceType': source_type, 'targetType': target_type},
    }


def _num_var(name, required):
    return {'variable': name, 'label': name, 'type': 'number',
            'required': required, 'options': [], 'placeholder': '', 'hint': ''}


def _text_var(name, required):
    return {'variable': name, 'label': name, 'type': 'paragraph',
            'required': required, 'options': [], 'placeholder': '', 'hint': ''}


def start_node(inputs, x=0):
    data = {'variables': inputs}
    return _node('start', 'start', '开始', data, x, 200, height=116)


def end_node(nid, title, outputs, x, y=200):
    return _node(nid, 'end', title, {'outputs': outputs}, x, y, height=110)


def http_node(nid, title, method, url, headers, body_template, x, y=200):
    if body_template is not None:
        body = {'type': 'json', 'data': body_template}
    else:
        body = {'type': 'none', 'data': ''}
    return _node(nid, 'http-request', title, {
        'method': method,
        'url': url,
        'authorization': {'type': 'no-auth', 'config': None},
        'headers': headers,
        'params': '',
        'body': body,
        'ssl_verify': True,
        'timeout': {'max_connect_timeout': 10, 'max_read_timeout': 120,
                    'max_write_timeout': 20},
    }, x, y, height=120)


def if_node(nid, title, variable_selector, operator, value, x, y=200):
    condition = {'comparison_operator': operator,
                 'variable_selector': variable_selector,
                 'value': value}
    return _node(nid, 'if-else', title, {
        'cases': [{'case_id': 'true', 'logical_operator': 'and',
                   'conditions': [condition]}],
    }, x, y, height=126)


def code_node(nid, title, source, variables, outputs, x, y=200):
    return _node(nid, 'code', title, {
        'code_language': 'python3',
        'code': source,
        'variables': [{'variable': name, 'value_selector': sel}
                      for name, sel in variables],
        'outputs': {name: {'type': otype, 'children': None}
                    for name, otype in outputs.items()},
    }, x, y, height=140)


def llm_node(nid, title, system_prompt, x, y=200, context_selector=None):
    data = {
        'model': dict(MODEL),
        'prompt_template': [
            {'role': 'system', 'text': system_prompt,
             'id': 'sys-%s' % nid},
        ],
        'vision': {'enabled': False},
    }
    if context_selector:
        data['context'] = {'enabled': True, 'variable_selector': context_selector}
    else:
        data['context'] = {'enabled': False, 'variable_selector': []}
    return _node(nid, 'llm', title, data, x, y, height=90)


def knowledge_node(nid, title, query_selector, dataset_ids, x, y=200):
    return _node(nid, 'knowledge-retrieval', title, {
        'dataset_ids': list(dataset_ids),
        'retrieval_mode': 'multiple',
        'multiple_retrieval_config': {'top_k': 4, 'reranking_enable': False},
        'query_variable_selector': query_selector,
        'query_attachment_selector': [],
    }, x, y, height=120)


# ---------------------------------------------------------------- 代码节点源码

CTX_CODE_TEMPLATE = '''import json


def main(task_id, knowledge_query, ctx_body):
    data = json.loads(ctx_body)
    if not data.get('success'):
        raise ValueError('任务上下文获取失败：' + str(ctx_body)[:300])
    info = data.get('data') or {}
    scope = info.get('authorized_scope') or {}
    files = [f.get('file_name') for f in (scope.get('files') or [])]
    query = (knowledge_query or '').strip()
    if not query:
        query = '{default_query}'
    ctx = {{
        'task_id': info.get('task_id'),
        'project_id': info.get('project_id'),
        'task_name': info.get('task_name'),
        'status': info.get('status'),
        'requires_human_confirmation': info.get('requires_human_confirmation'),
        'authorized_files': files,
        'project': info.get('project') or {{}},
        'project_facts': info.get('project_facts') or [],
        'section': info.get('section') or None,
    }}
    return {{
        'query': query,
        'ctx_json': json.dumps(ctx, ensure_ascii=False),
    }}
'''

CHECK_CODE = '''import json


def main(task_id, section_id, report_body):
    data = json.loads(report_body)
    if not data.get('success'):
        raise ValueError('报告上下文获取失败：' + str(report_body)[:300])
    payload = data.get('data') or {}
    sections = payload.get('sections') or []
    target = None
    for item in sections:
        if str(item.get('id')) == str(section_id):
            target = item
            break
        for child in item.get('children') or []:
            if str(child.get('id')) == str(section_id):
                target = child
                break
    if target is None:
        raise ValueError('章节 %s 不在报告 %s 的章节树中' % (section_id, payload.get('report', {}).get('id')))
    status = target.get('section_status') or ''
    assigned = target.get('assigned_task_id')
    if status == 'AI初稿完成' and str(assigned) == str(task_id):
        return {'proceed': '0',
                'section_json': json.dumps(target, ensure_ascii=False)}
    if status not in ('待编制', '待资料', '编制中', '退回修改'):
        raise ValueError('章节当前状态 %s 不允许 AI 写入，须人工先转入草稿态' % status)
    return {'proceed': '1',
            'section_json': json.dumps(target, ensure_ascii=False)}
'''

REPORT_CODE = '''import json


def main(task_id, report_body):
    data = json.loads(report_body)
    if not data.get('success'):
        raise ValueError('报告上下文获取失败：' + str(report_body)[:300])
    payload = data.get('data') or {}
    report = payload.get('report') or {}
    return {
        'report_json': json.dumps(payload, ensure_ascii=False),
        'report_title': str(report.get('report_name') or report.get('title') or report.get('id') or ''),
    }
'''

CALC_BODY_CODE = '''import json


def main(task_id, project_id, calc_params, ctx_body):
    data = json.loads(ctx_body)
    if not data.get('success'):
        raise ValueError('任务上下文获取失败：' + str(ctx_body)[:300])
    info = data.get('data') or {}
    scope = info.get('authorized_scope') or {}
    files = [f.get('file_name') for f in (scope.get('files') or [])]
    params = {{}}
    if calc_params:
        try:
            params = json.loads(calc_params)
        except Exception:
            raise ValueError('calc_params 不是合法 JSON：' + str(calc_params)[:200])
        if not isinstance(params, dict):
            raise ValueError('calc_params 必须是 JSON 对象')
    body = dict(params)
    body['project_id'] = project_id
    body['task_id'] = task_id
    body['idempotency_key'] = 'task-%d' % task_id
    ctx = {{
        'task_id': info.get('task_id'),
        'project_id': info.get('project_id'),
        'task_name': info.get('task_name'),
        'authorized_files': files,
        'project': info.get('project') or {{}},
        'project_facts': info.get('project_facts') or [],
        'section': info.get('section') or None,
    }}
    return {{
        'calc_body': json.dumps(body, ensure_ascii=False),
        'ctx_json': json.dumps(ctx, ensure_ascii=False),
    }}
'''

CALC_RESULT_CODE = '''import json


def main(calc_resp):
    data = json.loads(calc_resp)
    if not data.get('success'):
        raise ValueError('受控计算失败：' + json.dumps(data, ensure_ascii=False)[:600])
    record = data.get('data') or {}
    if record.get('status') != '成功':
        raise ValueError('计算记录状态 %s，未成功：' % record.get('status') + json.dumps(record, ensure_ascii=False)[:600])
    return {
        'record_id': str(record.get('id') or ''),
        'result_json': json.dumps(record, ensure_ascii=False),
    }
'''

WRITE_PAYLOAD_CODE = '''import json
import re


def main(task_id, content, kr_result):
    text = re.sub(r'<think>.*?</think>', '', content or '', flags=re.S)
    text = re.sub(r'<!--.*?-->', '', text, flags=re.S)
    text = text.strip()
    refs = []
    seen = set()
    for chunk in kr_result or []:
        if not isinstance(chunk, dict):
            continue
        meta = chunk.get('metadata') or {}
        name = meta.get('document_name') or chunk.get('title')
        if name and name not in seen:
            seen.add(name)
            refs.append({'type': 'knowledge', 'ref_name': str(name)})
    payload = {
        'task_id': task_id,
        'content': text,
        'source_reference': refs,
        'change_summary': 'AI 初稿（任务 #%d，含知识库引用 %d 项）' % (task_id, len(refs)),
    }
    return {'payload': json.dumps(payload, ensure_ascii=False)}
'''

CALC_WRITE_PAYLOAD_CODE_TEMPLATE = '''import json
import re


def main(task_id, content, record_id):
    text = re.sub(r'<think>.*?</think>', '', content or '', flags=re.S)
    text = re.sub(r'<!--.*?-->', '', text, flags=re.S)
    text = text.strip()
    refs = []
    if record_id:
        refs.append({'type': 'calculation_record', 'ref_id': record_id})
    payload = {
        'task_id': task_id,
        'content': text,
        'source_reference': refs,
        'change_summary': 'AI __ENGINE_NAME__（计算记录 #' + str(record_id or '') + '，待人工确认）',
    }
    return {'payload': json.dumps(payload, ensure_ascii=False)}
'''

WRITE_VERIFY_CODE = '''import json


def main(write_resp):
    data = json.loads(write_resp)
    if not data.get('success'):
        raise ValueError('章节回写失败：' + json.dumps(data, ensure_ascii=False)[:400])
    return {'result_json': json.dumps(data.get('data') or {}, ensure_ascii=False)}
'''



def _fmt(code):
    return code.replace('{{', '{').replace('}}', '}')


# ---------------------------------------------------------------- 提示词

_DRAFT_RULES = '''
输出要求（硬约束）：
1. 只输出 Markdown 正文，不输出思考过程；
2. 材料中不存在的数据一律写"资料未提供，待确认"，禁止编造数字、百分比、规模、价格；
3. 段落前用三类标记区分来源：【已有事实】（任务授权材料/项目事实）、【外部资料】（知识库检索到的政策/标准/大纲原文）、【AI分析】（基于上述材料的定性分析）；
4. 文末单列"待确认事项"编号清单（每条注明缺什么、建议向谁核实）；
5. 正文一级标题必须直接使用目标章节的编号与标题（来自任务授权上下文 section 字段的 section_code 与 section_title），子节编号顺延其层级；不得自拟编号、不得重排层级、不得改写章节标题；
6. 只写本章节职责范围内的内容，不得重复或整段改写其他章节的内容；确需提及时一句带过并注明"详见相应章节"。
'''

PROMPTS = {
    'wf-04': '''你是可研报告"项目背景分析"章节编制助手（WF-04）。

任务授权上下文（项目与授权文件）：
{{#code_ctx.ctx_json#}}

知识检索结果（可研大纲 304 号与政策库摘录）：
{{#context#}}

编写范围：项目提出背景（政策/区域/行业） → 政策符合性 → 建设必要性（分条论证）。
注意："项目概况"属于报告 1.1 章节，本章节不得重复编写；如需交代背景，最多一句带过并注明"详见1.1"。
''' + _DRAFT_RULES,

    'wf-05': '''你是可研报告"建设条件分析"章节编制助手（WF-05）。

任务授权上下文（项目与授权文件）：
{{#code_ctx.ctx_json#}}

知识检索结果（可研大纲 304 号摘录）：
{{#context#}}

编写范围：建设地点与场址 → 自然条件 → 交通运输 → 基础设施与公用设施 → 施工条件 → 外部配套及制约因素。
数据优先使用任务授权文件中的项目正式资料；检索结果只作章节结构与标准依据。
''' + _DRAFT_RULES,

    'wf-06': '''你是可研报告"市场分析"章节编制助手（WF-06）。

任务授权上下文（项目与授权文件）：
{{#code_ctx.ctx_json#}}

知识检索结果（可研大纲 304 号摘录）：
{{#context#}}

编写范围：项目需求分析（需求现状 → 供需缺口与趋势判断 → 本项目定位与规模依据）。
口径硬约束：本项目为政府投资项目（资金来源含专项债等公共资金），本章须按《政府投资项目可行性研究报告编写通用大纲（2023年版）》的需求分析口径组织内容；章节标题与编号使用任务授权上下文 section 字段的 section_code 与 section_title（如"3.1 项目需求分析"），不得套用《企业投资项目参考大纲》的"市场分析"框架或自改标题。
硬约束：市场规模、增长率、份额等统计数值一律不得编造；检索结果与授权材料中都没有的，写入"待确认事项"并注明建议核实渠道（行业统计/主管部门发布）。
''' + _DRAFT_RULES,

    'wf-07': '''你是可研报告"投资估算"章节编制助手（WF-07），按可行性研究报告章节体例编写正文。

任务授权上下文（项目信息与已确认事实）：
{{#code_ctx.ctx_json#}}

业务系统受控计算引擎返回的投资估算计算记录（唯一数值来源）：
{{#code_result.result_json#}}

编写要求：
1. 按报告章节体例组织正文：估算范围与编制依据 → 投资估算说明（分项费用构成、取费标准与估算方法，含工程费用、工程建设其他费用、预备费等层次）→ 投资估算汇总（Markdown 表格）→ 总投资结论；
2. 一切数值必须与计算记录字段完全一致，禁止改写精度或单位、禁止编造任何数值；表格数值同样只能来自记录；
3. 计算记录未涉及的费用项不得自行估算填充，列入文末"待确认事项"并注明建议核实渠道；
4. 章节标题与编号必须使用任务授权上下文中 section 字段给出的 section_code 与 section_title，正文一级标题直接使用其编号与标题，不得自拟编号或改写标题；
5. 结尾一句声明即可（不要单独成节）：估算结果以系统中人工确认后的计算记录为准，当前计算记录尚未经人工确认；
6. 输出 Markdown 正文，语言风格与可研报告一致，不输出"计算记录转述"等元表述，不输出思考过程。
''',

    'wf-08': '''你是可研报告"财务评价"章节编制助手（WF-08），按可行性研究报告章节体例编写正文。

任务授权上下文（项目信息与已确认事实）：
{{#code_ctx.ctx_json#}}

业务系统受控计算引擎返回的财务计算记录（唯一数值来源，NPV/IRR/回收期）：
{{#code_result.result_json#}}

编写要求：
1. 按报告章节体例组织正文：评价依据与主要参数（折现率、计算期等，均取自记录字段）→ 营业收入与成本估算说明 → 现金流量分析（净现值、内部收益率、投资回收期，Markdown 表格）→ 财务可行性结论；
2. 一切数值必须与计算记录完全一致，禁止改写精度或单位、禁止编造；
3. 若 IRR 无解或多解，如实转述记录中的说明并给出定性结论，不得虚构收益率；
4. 记录未涉及的参数或报表数据不得自行填充，列入文末"待确认事项"并注明建议核实渠道；
5. 章节标题与编号必须使用任务授权上下文中 section 字段给出的 section_code 与 section_title，正文一级标题直接使用其编号与标题，不得自拟编号或改写标题；
6. 结尾一句声明即可（不要单独成节）：现金流参数未经人工确认，相关指标暂不作为正式决策依据；
7. 输出 Markdown 正文，语言风格与可研报告一致，不输出"计算记录转述"等元表述，不输出思考过程。
''',

    'wf-09': '''你是可研报告"节能（能耗分析）"章节编制助手（WF-09），按可行性研究报告章节体例编写正文。

任务授权上下文（项目信息与已确认事实）：
{{#code_ctx.ctx_json#}}

业务系统受控计算引擎返回的能耗计算记录（唯一数值来源）：
{{#code_result.result_json#}}

编写要求：
1. 按报告章节体例组织正文：用能情况概述（能源种类与用途）→ 能耗计算说明（分能源种类的数量、折标系数与折标煤量，Markdown 表格）→ 能耗指标与年能源费用 → 节能措施建议；
2. 一切数值必须与计算记录完全一致，禁止改写精度或单位、禁止编造；折标系数与单位口径（数量以"万"计、系数以 tce/万 计等）以记录返回字段为准，不得另行引用其他系数；
3. 节能措施建议只写通用措施文字，不得引用记录之外的具体数值或定额；
4. 记录未涉及的能耗指标（如单位面积能耗对比）不得自行计算填充，列入文末"待确认事项"并注明建议核实渠道；
5. 章节标题与编号必须使用任务授权上下文中 section 字段给出的 section_code 与 section_title，正文一级标题直接使用其编号与标题，不得自拟编号或改写标题；
6. 结尾一句声明即可（不要单独成节）：能耗行数据未经人工确认，暂不作为正式节能登记/审查依据；
7. 输出 Markdown 正文，语言风格与可研报告一致，不输出"计算记录转述"等元表述，不输出思考过程。
''',

    'wf-11': '''你是可研报告章节编制助手（WF-11），为指定章节生成初稿。

任务授权上下文：
{{#code_ctx.ctx_json#}}

本章节信息与当前状态：
{{#code_check.section_json#}}

知识检索结果（可研大纲 304 号与政策库摘录）：
{{#context#}}

要求：
1. 按章节标题与层级组织正文，只写本章节，不写封面与其他章节；
2. 段落前用【已有事实】【外部资料】【AI分析】三类标记区分来源；
3. 一切数值只能来自任务授权材料或检索到的政策原文；无来源数值标"待确认"并列入文末"待确认事项"清单；
4. 正文一级标题必须直接使用本章节的编号与标题（来自本章节信息），子节编号顺延其层级；不得自拟编号、不得重排层级、不得改写章节标题；
5. 不得重复或整段改写其他章节的内容；确需提及时一句带过并注明"详见相应章节"；
6. 只输出 Markdown 正文，不输出思考过程。
''',

    'wf-12': '''你是可研报告质量审查助手（WF-12），对报告执行只读质量检查，不得提出改写章节内容的直接修改。

报告上下文（章节树与草稿）：
{{#code_report.report_json#}}

执行以下十项检查：
1 结构完整性（章节层级与编号）；
2 内容与标题一致性；
3 数值一致性（同一数值跨章节引用是否一致）；
4 引用来源完整性；
5 待确认事项闭环情况；
6 必备章节缺漏（对照可研大纲）；
7 政策引用有效性表述；
8 单位与口径一致性；
9 前后表述矛盾；
10 格式规范性。

输出要求：
- 只输出 JSON，格式：{"problems": [{"level": "高|中|低", "section": "章节标题", "issue": "问题描述", "suggestion": "修改建议", "need_human": true}]}；
- 只指出材料中可验证的问题；无法核实的列 need_human=true；
- 不输出思考过程。
''',
}

DEFAULT_QUERY = {
    'wf-04': '项目背景 建设必要性 政策符合性 可研大纲',
    'wf-05': '建设条件 场址 自然条件 交通运输 配套设施 可研大纲',
    'wf-06': '市场分析 需求预测 行业趋势 可研大纲',
    'wf-11': '可研大纲 政策 章节编制',
}

ENGINE_META = {
    'wf-07': ('investment', '投资估算辅助'),
    'wf-08': ('finance', '财务分析辅助'),
    'wf-09': ('energy', '能耗分析辅助'),
}

CONTENT_WFS = ('wf-04', 'wf-05', 'wf-06')
CALC_WFS = ('wf-07', 'wf-08', 'wf-09')


# ---------------------------------------------------------------- 各工作流图

def build_content_wf(wf_key):
    """WF-04/05/06：上下文 → 检索 → 生成 → 回写章节草稿。"""
    inputs = [
        _num_var('task_id', True),
        _num_var('project_id', True),
        _num_var('section_id', True),
        _text_var('knowledge_query', False),
    ]
    nodes = [start_node(inputs)]
    nodes.append(http_node(
        'http_ctx', '读取任务上下文', 'get',
        '{{#env.biz_base_url#}}/api/service/tasks/{{#start.task_id#}}/context',
        'Authorization:Bearer {{#env.ai_service_token#}}', None, x=270))
    nodes.append(code_node(
        'code_ctx', '校验上下文并构建检索词',
        _fmt(CTX_CODE_TEMPLATE).replace('{default_query}', DEFAULT_QUERY[wf_key]),
        [('task_id', ['start', 'task_id']),
         ('knowledge_query', ['start', 'knowledge_query']),
         ('ctx_body', ['http_ctx', 'body'])],
        {'query': 'string', 'ctx_json': 'string'}, x=540))
    nodes.append(knowledge_node(
        'kr', '知识检索（304大纲/政策库）', ['code_ctx', 'query'], [DATASET_304], x=810))
    nodes.append(llm_node(
        'llm', '生成章节草稿', PROMPTS[wf_key], x=1080,
        context_selector=['kr', 'result']))
    nodes.append(code_node(
        'code_payload', '组装回写报文（引用只取真实来源）',
        WRITE_PAYLOAD_CODE,
        [('task_id', ['start', 'task_id']),
         ('content', ['llm', 'text']),
         ('kr_result', ['kr', 'result'])],
        {'payload': 'string'}, x=1350))
    nodes.append(http_node(
        'http_write', '回写章节草稿', 'post',
        '{{#env.biz_base_url#}}/api/service/sections/{{#start.section_id#}}/content',
        'Authorization:Bearer {{#env.ai_service_token#}}\nContent-Type:application/json',
        '{{#code_payload.payload#}}', x=1620))
    nodes.append(code_node(
        'code_verify', '校验回写结果（非2xx即失败）',
        WRITE_VERIFY_CODE,
        [('write_resp', ['http_write', 'body'])],
        {'result_json': 'string'}, x=1890))
    nodes.append(end_node('end_ok', '输出', [
        {'variable': 'result', 'value_selector': ['code_verify', 'result_json'],
         'value_type': 'string'},
    ], x=2160))
    edges = [
        _edge('start', 'http_ctx', 'start', 'http-request'),
        _edge('http_ctx', 'code_ctx', 'http-request', 'code'),
        _edge('code_ctx', 'kr', 'code', 'knowledge-retrieval'),
        _edge('kr', 'llm', 'knowledge-retrieval', 'llm'),
        _edge('llm', 'code_payload', 'llm', 'code'),
        _edge('code_payload', 'http_write', 'code', 'http-request'),
        _edge('http_write', 'code_verify', 'http-request', 'code'),
        _edge('code_verify', 'end_ok', 'code', 'end'),
    ]
    return nodes, edges


def build_calc_wf(wf_key):
    """WF-07/08/09：上下文 → 受控计算 → 解释 → （有章节则）回写。"""
    engine, engine_name = ENGINE_META[wf_key]
    inputs = [
        _num_var('task_id', True),
        _num_var('project_id', True),
        _num_var('section_id', False),
        _text_var('calc_params', False),
    ]
    nodes = [start_node(inputs)]
    nodes.append(http_node(
        'http_ctx', '读取任务上下文', 'get',
        '{{#env.biz_base_url#}}/api/service/tasks/{{#start.task_id#}}/context',
        'Authorization:Bearer {{#env.ai_service_token#}}', None, x=270))
    nodes.append(code_node(
        'code_ctx', '组装受控计算请求与章节上下文',
        _fmt(CALC_BODY_CODE),
        [('task_id', ['start', 'task_id']),
         ('project_id', ['start', 'project_id']),
         ('calc_params', ['start', 'calc_params']),
         ('ctx_body', ['http_ctx', 'body'])],
        {'calc_body': 'string', 'ctx_json': 'string'}, x=540))
    nodes.append(http_node(
        'http_calc', '调用受控计算（AI不造数字）', 'post',
        '{{#env.biz_base_url#}}/api/service/calculations/%s' % engine,
        'Authorization:Bearer {{#env.ai_service_token#}}\nContent-Type:application/json',
        '{{#code_ctx.calc_body#}}', x=810))
    nodes.append(code_node(
        'code_result', '校验计算记录',
        CALC_RESULT_CODE,
        [('calc_resp', ['http_calc', 'body'])],
        {'record_id': 'string', 'result_json': 'string'}, x=1080))
    nodes.append(llm_node(
        'llm', '解释计算结果', PROMPTS[wf_key], x=1350))
    nodes.append(code_node(
        'code_payload', '组装回写报文（来源=计算记录）',
        CALC_WRITE_PAYLOAD_CODE_TEMPLATE.replace('__ENGINE_NAME__', engine_name),
        [('task_id', ['start', 'task_id']),
         ('content', ['llm', 'text']),
         ('record_id', ['code_result', 'record_id'])],
        {'payload': 'string'}, x=1620))
    nodes.append(if_node(
        'if_section', '是否提供章节（有则回写）',
        ['start', 'section_id'], 'not empty', '', x=1890))
    nodes.append(http_node(
        'http_write', '回写章节草稿', 'post',
        '{{#env.biz_base_url#}}/api/service/sections/{{#start.section_id#}}/content',
        'Authorization:Bearer {{#env.ai_service_token#}}\nContent-Type:application/json',
        '{{#code_payload.payload#}}', x=2160))
    nodes.append(code_node(
        'code_verify', '校验回写结果（非2xx即失败）',
        WRITE_VERIFY_CODE,
        [('write_resp', ['http_write', 'body'])],
        {'result_json': 'string'}, x=2430))
    nodes.append(end_node('end_ok', '输出', [
        {'variable': 'result', 'value_selector': ['code_verify', 'result_json'],
         'value_type': 'string'},
    ], x=2700))
    nodes.append(end_node('end_no_section', '输出（未绑定章节）', [
        {'variable': 'result', 'value_selector': ['code_result', 'result_json'],
         'value_type': 'string'},
    ], x=2430, y=380))
    edges = [
        _edge('start', 'http_ctx', 'start', 'http-request'),
        _edge('http_ctx', 'code_ctx', 'http-request', 'code'),
        _edge('code_ctx', 'http_calc', 'code', 'http-request'),
        _edge('http_calc', 'code_result', 'http-request', 'code'),
        _edge('code_result', 'llm', 'code', 'llm'),
        _edge('llm', 'code_payload', 'llm', 'code'),
        _edge('code_payload', 'if_section', 'code', 'if-else'),
        _edge('if_section', 'http_write', 'if-else', 'http-request',
              source_handle='true'),
        _edge('http_write', 'code_verify', 'http-request', 'code'),
        _edge('code_verify', 'end_ok', 'code', 'end'),
        _edge('if_section', 'end_no_section', 'if-else', 'end',
              source_handle='false'),
    ]
    return nodes, edges


def build_wf11():
    """WF-11：上下文 → 报告上下文 → 幂等检查 → 检索 → 生成 → 回写。"""
    inputs = [
        _num_var('task_id', True),
        _num_var('project_id', True),
        _num_var('report_id', True),
        _num_var('section_id', True),
        _text_var('knowledge_query', False),
    ]
    nodes = [start_node(inputs)]
    nodes.append(http_node(
        'http_ctx', '读取任务上下文', 'get',
        '{{#env.biz_base_url#}}/api/service/tasks/{{#start.task_id#}}/context',
        'Authorization:Bearer {{#env.ai_service_token#}}', None, x=270))
    nodes.append(code_node(
        'code_ctx', '校验上下文并构建检索词',
        _fmt(CTX_CODE_TEMPLATE).replace('{default_query}', DEFAULT_QUERY['wf-11']),
        [('task_id', ['start', 'task_id']),
         ('knowledge_query', ['start', 'knowledge_query']),
         ('ctx_body', ['http_ctx', 'body'])],
        {'query': 'string', 'ctx_json': 'string'}, x=540))
    nodes.append(http_node(
        'http_report', '读取报告章节树', 'get',
        '{{#env.biz_base_url#}}/api/service/reports/{{#start.report_id#}}/context?task_id={{#start.task_id#}}',
        'Authorization:Bearer {{#env.ai_service_token#}}', None, x=810))
    nodes.append(code_node(
        'code_check', '幂等与状态检查',
        CHECK_CODE,
        [('task_id', ['start', 'task_id']),
         ('section_id', ['start', 'section_id']),
         ('report_body', ['http_report', 'body'])],
        {'proceed': 'string', 'section_json': 'string'}, x=1080))
    nodes.append(if_node(
        'if_proceed', '是否需要生成（幂等跳过）',
        ['code_check', 'proceed'], 'is', '1', x=1350))
    nodes.append(knowledge_node(
        'kr', '知识检索（304大纲/政策库）', ['code_ctx', 'query'], [DATASET_304], x=1620))
    nodes.append(llm_node(
        'llm', '生成章节初稿', PROMPTS['wf-11'], x=1890,
        context_selector=['kr', 'result']))
    nodes.append(code_node(
        'code_payload', '组装回写报文（引用只取真实来源）',
        WRITE_PAYLOAD_CODE,
        [('task_id', ['start', 'task_id']),
         ('content', ['llm', 'text']),
         ('kr_result', ['kr', 'result'])],
        {'payload': 'string'}, x=2160))
    nodes.append(http_node(
        'http_write', '回写章节草稿', 'post',
        '{{#env.biz_base_url#}}/api/service/sections/{{#start.section_id#}}/content',
        'Authorization:Bearer {{#env.ai_service_token#}}\nContent-Type:application/json',
        '{{#code_payload.payload#}}', x=2430))
    nodes.append(code_node(
        'code_verify', '校验回写结果（非2xx即失败）',
        WRITE_VERIFY_CODE,
        [('write_resp', ['http_write', 'body'])],
        {'result_json': 'string'}, x=2700))
    nodes.append(end_node('end_ok', '输出', [
        {'variable': 'result', 'value_selector': ['code_verify', 'result_json'],
         'value_type': 'string'},
    ], x=2970))
    nodes.append(end_node('end_already', '输出（幂等跳过）', [
        {'variable': 'result', 'value_selector': ['code_check', 'section_json'],
         'value_type': 'string'},
    ], x=1620, y=380))
    edges = [
        _edge('start', 'http_ctx', 'start', 'http-request'),
        _edge('http_ctx', 'code_ctx', 'http-request', 'code'),
        _edge('code_ctx', 'http_report', 'code', 'http-request'),
        _edge('http_report', 'code_check', 'http-request', 'code'),
        _edge('code_check', 'if_proceed', 'code', 'if-else'),
        _edge('if_proceed', 'kr', 'if-else', 'knowledge-retrieval',
              source_handle='true'),
        _edge('kr', 'llm', 'knowledge-retrieval', 'llm'),
        _edge('llm', 'code_payload', 'llm', 'code'),
        _edge('code_payload', 'http_write', 'code', 'http-request'),
        _edge('http_write', 'code_verify', 'http-request', 'code'),
        _edge('code_verify', 'end_ok', 'code', 'end'),
        _edge('if_proceed', 'end_already', 'if-else', 'end',
              source_handle='false'),
    ]
    return nodes, edges


def build_wf12():
    """WF-12：上下文 → 报告上下文 → 十项质量检查（只读，不改章节）。"""
    inputs = [
        _num_var('task_id', True),
        _num_var('project_id', True),
        _num_var('report_id', True),
    ]
    nodes = [start_node(inputs)]
    nodes.append(http_node(
        'http_ctx', '读取任务上下文', 'get',
        '{{#env.biz_base_url#}}/api/service/tasks/{{#start.task_id#}}/context',
        'Authorization:Bearer {{#env.ai_service_token#}}', None, x=270))
    nodes.append(code_node(
        'code_ctx', '校验任务上下文',
        _fmt(CTX_CODE_TEMPLATE).replace('{default_query}', '报告质量审查'),
        [('task_id', ['start', 'task_id']),
         ('knowledge_query', ['start', 'knowledge_query']),
         ('ctx_body', ['http_ctx', 'body'])],
        {'query': 'string', 'ctx_json': 'string'}, x=540))
    nodes.append(http_node(
        'http_report', '读取报告章节树', 'get',
        '{{#env.biz_base_url#}}/api/service/reports/{{#start.report_id#}}/context?task_id={{#start.task_id#}}&with_content=1',
        'Authorization:Bearer {{#env.ai_service_token#}}', None, x=810))
    nodes.append(code_node(
        'code_report', '校验并展开报告上下文',
        REPORT_CODE,
        [('task_id', ['start', 'task_id']),
         ('report_body', ['http_report', 'body'])],
        {'report_json': 'string', 'report_title': 'string'}, x=1080))
    nodes.append(llm_node(
        'llm', '十项质量检查', PROMPTS['wf-12'], x=1350))
    nodes.append(code_node(
        'code_clean', '剥离思考内容并提取JSON',
        '''import json
import re


def main(text):
    cleaned = re.sub(r'<think>.*?</think>', '', text or '', flags=re.S)
    cleaned = re.sub(r'<!--.*?-->', '', cleaned, flags=re.S)
    cleaned = cleaned.strip()
    match = re.search(r'\\{.*\\}', cleaned, flags=re.S)
    if match:
        cleaned = match.group(0)
    return {'problems': cleaned}
''',
        [('text', ['llm', 'text'])],
        {'problems': 'string'}, x=1620))
    nodes.append(end_node('end_ok', '输出问题清单', [
        {'variable': 'problems', 'value_selector': ['code_clean', 'problems'],
         'value_type': 'string'},
        {'variable': 'report_title', 'value_selector': ['code_report', 'report_title'],
         'value_type': 'string'},
    ], x=1890))
    edges = [
        _edge('start', 'http_ctx', 'start', 'http-request'),
        _edge('http_ctx', 'code_ctx', 'http-request', 'code'),
        _edge('code_ctx', 'http_report', 'code', 'http-request'),
        _edge('http_report', 'code_report', 'http-request', 'code'),
        _edge('code_report', 'llm', 'code', 'llm'),
        _edge('llm', 'code_clean', 'llm', 'code'),
        _edge('code_clean', 'end_ok', 'code', 'end'),
    ]
    return nodes, edges


BUILDERS = {
    'wf-04': build_content_wf,
    'wf-05': build_content_wf,
    'wf-06': build_content_wf,
    'wf-07': build_calc_wf,
    'wf-08': build_calc_wf,
    'wf-09': build_calc_wf,
    'wf-11': lambda key: build_wf11(),
    'wf-12': lambda key: build_wf12(),
}


# ---------------------------------------------------------------- 应用操作

def list_apps(client):
    data = client.request('GET', '/console/api/apps?page=1&limit=100')
    return data.get('data') or []


def create_app(client, name):
    payload = {
        'name': name,
        'mode': 'workflow',
        'icon_type': 'emoji',
        'icon': '📄',
        'icon_background': '#FFEAD5',
        'description': '阶段5 报告编制链路工作流（由 build_stage5_dify_workflows.py 自动创建）',
    }
    return client.request('POST', '/console/api/apps', payload)


def ensure_env_vars(client, app_id, biz_base_url, service_token):
    """返回 (draft, upserts, message)。draft 供草稿提交携带 hash。"""
    """通过草稿 PATCH 写入应用环境变量；已存在时跳过。

    Dify 1.21 无独立的环境变量 REST 端点，须随 POST /workflows/draft 提交
    environment_variable_patch（新建变量同样需要客户端生成的 id）。
    """
    wanted = [
        ('biz_base_url', 'string', biz_base_url),
        ('ai_service_token', 'secret', service_token),
    ]
    try:
        draft = client.request('GET',
                               '/console/api/apps/%s/workflows/draft' % app_id)
        existing = {v.get('variable') or v.get('name')
                    for v in (draft.get('environment_variables') or [])}
    except RuntimeError as err:
        if 'draft_workflow_not_exist' not in str(err):
            raise
        draft = None
        existing = set()
    upserts = []
    messages = []
    for variable, value_type, value in wanted:
        if variable in existing:
            messages.append('%s 已存在，跳过' % variable)
            continue
        mapping = {
            'id': uuid.uuid4().hex,
            'variable': variable,
            'name': variable,
            'value_type': value_type,
            'value': value,
            'description': '由 build_stage5_dify_workflows.py 注入',
        }
        upserts.append(mapping)
        messages.append('%s 待写入' % variable)
    return draft, upserts, '；'.join(messages) or '无变化'


def put_draft_and_publish(client, app_id, nodes, edges, draft, env_upserts,
                          publish=True):
    graph = {'nodes': nodes, 'edges': edges}
    payload = {'graph': graph, 'features': {}}
    if draft is not None and draft.get('hash'):
        payload['hash'] = draft.get('hash')
    if env_upserts:
        payload['environment_variable_patch'] = {
            'environment_variables': env_upserts,
            'deleted_environment_variable_ids': [],
        }
    client.request('POST', '/console/api/apps/%s/workflows/draft' % app_id,
                   payload)
    if publish:
        client.request('POST', '/console/api/apps/%s/workflows/publish' % app_id,
                       {})


def create_api_key(client, app_id):
    ok, result = client.request_raw('POST', '/console/api/apps/%s/api-keys' % app_id, {})
    if not ok:
        return None
    token = (result.get('token') or (result.get('data') or {}).get('token'))
    return token


def update_env_api_keys(mapping, write_env=True):
    """把新 Key 合并进仓库根目录 .env 的 DIFY_WORKFLOW_API_KEYS（.env 不入库）。"""
    env_path = os.path.join(REPO_ROOT, '.env')
    if not write_env or not os.path.exists(env_path):
        return mapping, '.env 未修改'
    with open(env_path, 'r', encoding='utf-8') as fh:
        lines = fh.read().splitlines()
    current = {}
    for line in lines:
        if line.startswith('DIFY_WORKFLOW_API_KEYS='):
            try:
                current = json.loads(line.split('=', 1)[1])
            except Exception:
                current = {}
    current.update(mapping)
    merged = 'DIFY_WORKFLOW_API_KEYS=%s' % json.dumps(current, ensure_ascii=False)
    replaced = False
    for i, line in enumerate(lines):
        if line.startswith('DIFY_WORKFLOW_API_KEYS='):
            lines[i] = merged
            replaced = True
    if not replaced:
        lines.append(merged)
    with open(env_path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write('\n'.join(lines) + '\n')
    return current, '已合并写入 %s' % env_path


def read_service_token_from_env():
    env_path = os.path.join(REPO_ROOT, '.env')
    if not os.path.exists(env_path):
        return None
    with open(env_path, 'r', encoding='utf-8') as fh:
        for line in fh:
            if line.startswith('AI_SERVICE_TOKEN='):
                value = line.split('=', 1)[1].strip()
                return value or None
    return None


# ---------------------------------------------------------------- 主流程

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--base', required=True, help='Dify 控制台基址，如 http://192.168.1.245:8080')
    parser.add_argument('--email', default=os.environ.get('DIFY_CONSOLE_EMAIL'))
    parser.add_argument('--password', default=os.environ.get('DIFY_CONSOLE_PASSWORD'))
    parser.add_argument('--biz-base-url', default=DEFAULT_BIZ_BASE_URL,
                        help='业务系统基址（工作流回调用，默认 %s）' % DEFAULT_BIZ_BASE_URL)
    parser.add_argument('--service-token', default=None,
                        help='AI_SERVICE_TOKEN（默认读取仓库 .env）')
    parser.add_argument('--only', default='', help='逗号分隔，如 wf-04,wf-11')
    parser.add_argument('--no-publish', action='store_true', help='只写草稿不发布')
    parser.add_argument('--no-env', action='store_true', help='不改仓库 .env')
    args = parser.parse_args()

    if not args.email or not args.password:
        parser.error('需要 --email/--password 或环境变量 DIFY_CONSOLE_EMAIL/DIFY_CONSOLE_PASSWORD')
    service_token = args.service_token or read_service_token_from_env()
    if not service_token:
        parser.error('未提供 --service-token 且仓库 .env 无 AI_SERVICE_TOKEN')

    only = {k.strip() for k in args.only.split(',') if k.strip()}
    targets = [k for k in BUILDERS if not only or k in only]
    if not targets:
        parser.error('--only 未匹配任何工作流')

    client = ConsoleClient(args.base, args.email, args.password)
    client.login()

    existing = {a['name']: a['id'] for a in list_apps(client)}
    key_mapping = {}
    results = []

    for wf_key in targets:
        wf_code, wf_name = WORKFLOW_NAMES[wf_key]
        print('[构建] %s（%s）' % (wf_name, wf_code))
        nodes, edges = BUILDERS[wf_key](wf_key)
        app_id = existing.get(wf_name)
        if app_id:
            print('    复用已有应用 %s' % app_id)
        else:
            app = create_app(client, wf_name)
            app_id = app.get('id')
            print('    新建应用 %s' % app_id)
        draft, env_upserts, message = ensure_env_vars(client, app_id, args.biz_base_url, service_token)
        print('    环境变量：' + message)
        put_draft_and_publish(client, app_id, nodes, edges, draft, env_upserts,
                              publish=not args.no_publish)
        print('    草稿已写入' + ('，已发布' if not args.no_publish else '（未发布）'))
        token = create_api_key(client, app_id)
        if token:
            key_mapping[wf_code] = token
            print('    API Key 已创建（%s…，不回显）' % token[:10])
        else:
            print('    API Key 创建失败（可能已有 Key，需控制台查看）')
        results.append((wf_name, wf_code, app_id))

    full_mapping, env_message = update_env_api_keys(key_mapping,
                                                    write_env=not args.no_env)
    print()
    print('=' * 60)
    for wf_name, wf_code, app_id in results:
        print('  %-22s %s  app=%s' % (wf_name, wf_code, app_id))
    print('.env 状态：%s' % env_message)
    print('（DIFY_WORKFLOW_API_KEYS 现含 %d 个映射）' % len(full_mapping))
    print('下一步：启动业务系统后按 WF-编排规格 §6 清单逐项联调。')


if __name__ == '__main__':
    main()

# -*- coding: utf-8 -*-
"""阶段5 Dify 工作流联调用 Mock 服务级 API。

用途：
    在本机模拟业务系统 /api/service/* 的响应契约（DATA-001 附录A、
    ai_service_api.py / ai_calc.py 实际实现），使 Dify 侧 8 个工作流
    （WF-04~09、WF-11、WF-12）能在没有授权文件/生产部署的情况下
    完成端到端联调验证。

边界（务必知晓）：
    - 本文件不是业务系统实现，只复刻响应形状与状态码语义；
    - 计算返回的是固定合成数值，不用于数值对拍（对拍以业务系统为准）；
    - 章节回写只记录在内存，进程退出即清空；
    - 校验 Authorization: Bearer <令牌>，令牌取环境变量 AI_SERVICE_TOKEN，
      未设置时不校验（便于本地调试）。

用法：
    AI_SERVICE_TOKEN=<令牌> python 客户系统/scripts/mock_service_api.py [--port 5005]

Dify 工作流的环境变量 biz_base_url 指向本地址即可联调。
"""

import argparse
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

# 内存态：章节状态（模拟幂等/状态机行为）
SECTION_STATUS = {1: '编制中', 2: '待编制', 3: '待编制', 4: '编制中', 5: '待编制', 6: '待编制', 7: '编制中', 8: '待编制', 9: '待编制'}
SECTION_VERSIONS = {i: 1 for i in range(1, 10)}
SECTION_TASK = {i: None for i in range(1, 10)}  # assigned_task_id
CALC_SEQ = {'n': 100}


def _task_context(task_id):
    return {
        'task_id': task_id,
        'project_id': 1,
        'initiator_user_id': 1,
        'task_type': 'WF-11',
        'task_name': '联调测试任务',
        'workflow_code': 'mock',
        'status': '进行中',
        'authorized_scope': {
            'project_ids': [1],
            'files': [
                {'file_id': 11, 'file_name': '联调合成资料-建设方案.txt',
                 'project_id': 1, 'file_role': 'source', 'access_scope': 'task'},
            ],
        },
        'allowed_actions': ['read_task_context', 'read_report_context',
                            'write_section_content'],
        'requires_human_confirmation': False,
    }


def _report_context(task_id):
    return {
        'task_id': task_id,
        'report': {
            'id': 1, 'project_id': 1, 'report_name': '联调用可行性研究报告',
            'report_type': '可行性研究报告', 'current_version': 'R1',
            'report_status': '编制中',
        },
        'sections': [
            {'id': 1, 'parent_id': None, 'title': '第一章 项目概况',
             'sort_order': 1, 'section_status': SECTION_STATUS.get(1, '编制中'),
             'assigned_task_id': SECTION_TASK.get(1), 'children': [
                 {'id': 2, 'parent_id': 1, 'title': '1.1 项目背景',
                  'sort_order': 1, 'section_status': SECTION_STATUS.get(2, '待编制'),
                  'assigned_task_id': None, 'children': []},
             ]},
            {'id': 3, 'parent_id': None, 'title': '第二章 投资估算与资金筹措',
             'sort_order': 2, 'section_status': SECTION_STATUS.get(3, '待编制'),
             'assigned_task_id': None, 'children': []},
        ],
    }


def _calc_record(engine, payload):
    CALC_SEQ['n'] += 1
    rec_id = CALC_SEQ['n']
    if engine == 'investment':
        eng = float(payload.get('engineering_total') or 0)
        unit = payload.get('engineering_total_unit')
        wan = eng if unit == 'wan' else eng / 10000.0
        result = {
            'engineering_total_wan': round(wan, 4),
            'engineering_total_yuan': round(wan * 10000, 2),
            'components': {
                'engineering_fee_wan': round(wan * 0.78, 4),
                'other_fee_wan': round(wan * 0.14, 4),
                'reserve_wan': round(wan * 0.08, 4),
            },
        }
    elif engine == 'finance':
        flows = payload.get('cash_flows') or []
        rate = float(payload.get('discount_rate') or 0)
        npv = sum(cf / ((1 + rate) ** t) for t, cf in enumerate(flows))
        result = {
            'npv_wan': round(npv, 4),
            'irr': None,  # 合成数据：如实输出无解示例，联调验证转述行为
            'irr_note': '合成联调数据：现金流无符号变化，IRR 无解',
            'payback_years': round(len(flows) * 0.6, 2),
            'cash_flows_unit': payload.get('cash_flows_unit'),
            'discount_rate': rate,
        }
    else:  # energy
        rows = payload.get('rows') or []
        total_tce = sum(float(r.get('annual_qty') or 0) * float(r.get('tce_coefficient') or 0)
                        for r in rows)
        result = {
            'total_tce': round(total_tce, 4),
            'annual_energy_cost_yuan': round(total_tce * 1200, 2),
            'row_count': len(rows),
            'coefficient_basis': 'GB/T 2589 综合能耗计算通则（合成联调数据）',
        }
    return {
        'id': rec_id,
        'engine': engine,
        'status': '成功',
        'called_by': 'service',
        'task_id': payload.get('task_id'),
        'project_id': payload.get('project_id'),
        'idempotency_key': payload.get('idempotency_key'),
        'formula_version': {'engine': engine, 'formula_code': 'mock-v1',
                            'version': 'v1.0', 'source_type': 'mock'},
        'result': result,
        'created_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'needs_confirm': True,
    }


class Handler(BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):  # noqa: A003 —— 单行精简日志
        print('[mock] %s %s' % (self.command, self.path))

    def _send(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth_ok(self):
        expected = os.environ.get('AI_SERVICE_TOKEN')
        if not expected:
            return True
        header = self.headers.get('Authorization') or ''
        return header == 'Bearer ' + expected

    def _json_body(self):
        length = int(self.headers.get('Content-Length') or 0)
        if not length:
            return None
        try:
            return json.loads(self.rfile.read(length).decode('utf-8'))
        except Exception:
            return None

    def do_GET(self):  # noqa: N802
        if not self._auth_ok():
            return self._send(401, {'success': False, 'error': 'Bearer 令牌缺失或不匹配'})
        url = urlparse(self.path)
        parts = url.path.strip('/').split('/')
        query = parse_qs(url.query)

        if (len(parts) == 5 and parts[:3] == ['api', 'service', 'tasks']
                and parts[3].isdigit() and parts[4] == 'context'
                and query.get('task_id') is None):
            return self._send(200, {'success': True, 'service_id': 'mock',
                                    'data': _task_context(int(parts[3]))})
        if (len(parts) == 5 and parts[:3] == ['api', 'service', 'reports']
                and parts[3].isdigit() and parts[4] == 'context'):
            task_id = query.get('task_id', [None])[0]
            if not task_id:
                return self._send(404, {'success': False,
                                        'error': '缺少 task_id（授权范围校验）'})
            return self._send(200, {'success': True, 'service_id': 'mock',
                                    'data': _report_context(int(task_id))})
        return self._send(404, {'success': False, 'error': 'mock 未实现的端点: %s' % url.path})

    def do_POST(self):  # noqa: N802
        if not self._auth_ok():
            return self._send(401, {'success': False, 'error': 'Bearer 令牌缺失或不匹配'})
        url = urlparse(self.path)
        parts = url.path.strip('/').split('/')
        payload = self._json_body()
        if payload is None:
            return self._send(400, {'success': False, 'error': '请求体必须是 JSON'})

        if (len(parts) == 5 and parts[:3] == ['api', 'service', 'sections']
                and parts[3].isdigit() and parts[4] == 'content'):
            section_id = int(parts[3])
            task_id = payload.get('task_id')
            content = (payload.get('content') or '').strip()
            if task_id is None:
                return self._send(404, {'success': False, 'error': '任务不存在或未提供 task_id'})
            status = SECTION_STATUS.get(section_id)
            if status is None:
                return self._send(404, {'success': False, 'error': '章节不存在'})
            if status not in ('待编制', '待资料', '编制中', '退回修改'):
                return self._send(400, {'success': False, 'error': '章节当前状态为 %s，不允许 AI 写入' % status})
            if not content:
                return self._send(400, {'success': False, 'error': '章节内容不能为空'})
            SECTION_VERSIONS[section_id] = SECTION_VERSIONS.get(section_id, 1) + 1
            SECTION_STATUS[section_id] = 'AI初稿完成'
            SECTION_TASK[section_id] = task_id
            print('[mock] 回写章节 %s：v%s，来源引用 %d 项，change_summary=%s'
                  % (section_id, SECTION_VERSIONS[section_id],
                     len(payload.get('source_reference') or []),
                     payload.get('change_summary')))
            return self._send(201, {'success': True, 'data': {
                'version_id': SECTION_VERSIONS[section_id],
                'version_number': SECTION_VERSIONS[section_id],
                'section_id': section_id,
                'section_status': 'AI初稿完成',
            }})

        if (len(parts) == 4 and parts[:3] == ['api', 'service', 'calculations']):
            engine = parts[3]
            if engine not in ('investment', 'finance', 'energy'):
                return self._send(404, {'success': False, 'error': '未知计算引擎: %s' % engine})
            record = _calc_record(engine, payload)
            print('[mock] 计算 %s：task_id=%s idempotency_key=%s'
                  % (engine, payload.get('task_id'), payload.get('idempotency_key')))
            return self._send(200, {'success': True, 'data': record})

        return self._send(404, {'success': False, 'error': 'mock 未实现的端点: %s' % url.path})


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--port', type=int, default=5005)
    parser.add_argument('--host', default='0.0.0.0')
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print('[mock] 服务级 API mock 启动 http://%s:%s （仅响应 /api/service/* 契约）'
          % (args.host, args.port))
    server.serve_forever()


if __name__ == '__main__':
    main()

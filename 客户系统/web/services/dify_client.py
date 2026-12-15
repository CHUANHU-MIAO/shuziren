"""Dify 工作流 HTTP 客户端（阶段 1）。

使用标准库，不引入新依赖。调用前需配置环境变量：
- DIFY_BASE_URL：Dify API 基础地址（含 /v1 或不含 /v1 均可）
- DIFY_API_KEY：服务端 API Key，禁止进入代码/前端/日志

本客户端按 Dify Workflow API 的 blocking 模式调用
POST {base}/workflows/run，并返回标准化的运行结果。
实际 Dify 版本与字段需在连通性测试后回填。
"""

import json
import socket
import urllib.error
import urllib.request


class DifyError(Exception):
    def __init__(self, message, *, retryable=False, status_code=None, code=None):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code
        self.code = code


class DifyClient:
    def __init__(self, base_url, api_key, timeout=120):
        if not base_url or not api_key:
            raise DifyError('Dify 未配置：请设置 DIFY_BASE_URL 与 DIFY_API_KEY。', retryable=False, code='DIFY_NOT_CONFIGURED')
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key
        self.timeout = timeout

    @classmethod
    def from_config(cls, config, workflow_code=None):
        api_key = None
        raw_mapping = config.get('DIFY_WORKFLOW_API_KEYS') or ''
        if workflow_code and raw_mapping:
            try:
                mapping = json.loads(raw_mapping) if isinstance(raw_mapping, str) else raw_mapping
            except (TypeError, ValueError):
                mapping = {}
            if isinstance(mapping, dict):
                api_key = mapping.get(workflow_code)
        if not api_key:
            api_key = config.get('DIFY_API_KEY')
        return cls(
            config.get('DIFY_BASE_URL'),
            api_key,
            timeout=config.get('DIFY_TIMEOUT_SECONDS', 120),
        )

    def _url(self, path):
        base = self.base_url
        if base.endswith('/v1'):
            return base + path
        return base + '/v1' + path

    def run_workflow(self, inputs, user):
        body = {
            'inputs': inputs or {},
            'response_mode': 'blocking',
            'user': user,
        }
        request = urllib.request.Request(
            self._url('/workflows/run'),
            data=json.dumps(body).encode('utf-8'),
            headers={
                'Authorization': f'Bearer {self.api_key}',
                'Content-Type': 'application/json',
            },
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode('utf-8')
        except urllib.error.HTTPError as error:
            try:
                detail = error.read().decode('utf-8', errors='replace')[:500]
            except Exception:
                detail = ''
            retryable = error.code in (408, 409, 425, 429) or error.code >= 500
            raise DifyError(
                f'Dify HTTP {error.code}: {detail}',
                retryable=retryable,
                status_code=error.code,
                code='DIFY_HTTP_ERROR',
            ) from error
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as error:
            raise DifyError(
                f'Dify 网络异常: {error}',
                retryable=True,
                code='DIFY_NETWORK_ERROR',
            ) from error

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as error:
            raise DifyError('Dify 返回非 JSON 响应。', retryable=False, code='DIFY_BAD_RESPONSE') from error

        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        return {
            'workflow_run_id': payload.get('workflow_run_id') or data.get('id') or payload.get('task_id'),
            'task_id': payload.get('task_id'),
            'status': payload.get('status') or data.get('status') or 'unknown',
            'outputs': data.get('outputs') if isinstance(data.get('outputs'), dict) else payload.get('outputs', {}),
            'error': data.get('error') or payload.get('error'),
            'raw': payload,
        }

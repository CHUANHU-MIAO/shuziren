"""阶段 1：Dify 客户端协议与错误分类单元测试（不访问外部网络）。"""

import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from web.services.dify_client import DifyClient, DifyError


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return json.dumps(self.payload).encode('utf-8')


class DifyClientTest(unittest.TestCase):
    def test_run_workflow_builds_request_and_normalizes_response(self):
        payload = {
            'workflow_run_id': 'run-123',
            'task_id': 'task-123',
            'data': {
                'status': 'succeeded',
                'outputs': {'summary': 'ok'},
                'error': None,
            },
        }
        with patch('urllib.request.urlopen', return_value=FakeResponse(payload)) as mocked:
            result = DifyClient('http://dify.local', 'secret-key').run_workflow({'query': 'hello'}, 'xmglxtv5:1')
        request = mocked.call_args.args[0]
        self.assertEqual(request.full_url, 'http://dify.local/v1/workflows/run')
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.get_header('Authorization'), 'Bearer secret-key')
        self.assertEqual(json.loads(request.data), {
            'inputs': {'query': 'hello'},
            'response_mode': 'blocking',
            'user': 'xmglxtv5:1',
        })
        self.assertEqual(result['workflow_run_id'], 'run-123')
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['outputs'], {'summary': 'ok'})

    def test_base_url_with_v1_is_not_duplicated(self):
        payload = {'workflow_run_id': 'run-1', 'data': {'status': 'succeeded', 'outputs': {}}}
        with patch('urllib.request.urlopen', return_value=FakeResponse(payload)) as mocked:
            DifyClient('http://dify.local/v1', 'key').run_workflow({}, 'u')
        self.assertEqual(mocked.call_args.args[0].full_url, 'http://dify.local/v1/workflows/run')

    def test_server_error_is_retryable(self):
        error = urllib.error.HTTPError(
            'http://dify.local', 503, 'Service Unavailable', {}, io.BytesIO(b'busy')
        )
        with patch('urllib.request.urlopen', side_effect=error):
            with self.assertRaises(DifyError) as ctx:
                DifyClient('http://dify.local', 'key').run_workflow({}, 'u')
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.status_code, 503)

    def test_bad_request_is_not_retryable(self):
        error = urllib.error.HTTPError(
            'http://dify.local', 400, 'Bad Request', {}, io.BytesIO(b'bad')
        )
        with patch('urllib.request.urlopen', side_effect=error):
            with self.assertRaises(DifyError) as ctx:
                DifyClient('http://dify.local', 'key').run_workflow({}, 'u')
        self.assertFalse(ctx.exception.retryable)

    def test_connection_refused_is_retryable(self):
        # 阶段 7 异常测试：Dify 服务完全不可用（真实 socket 连接拒绝）。
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(('127.0.0.1', 0))
            closed_port = sock.getsockname()[1]
        client = DifyClient(f'http://127.0.0.1:{closed_port}', 'key', timeout=3)
        with self.assertRaises(DifyError) as ctx:
            client.run_workflow({}, 'u')
        self.assertTrue(ctx.exception.retryable)

    def test_missing_configuration_is_not_retryable(self):
        with self.assertRaises(DifyError) as ctx:
            DifyClient.from_config({'DIFY_BASE_URL': None, 'DIFY_API_KEY': None})
        self.assertFalse(ctx.exception.retryable)
        self.assertEqual(ctx.exception.code, 'DIFY_NOT_CONFIGURED')

    def test_workflow_code_selects_mapped_api_key(self):
        config = {
            'DIFY_BASE_URL': 'http://dify.local',
            'DIFY_API_KEY': 'fallback-key',
            'DIFY_WORKFLOW_API_KEYS': '{"wf-01-project-analysis":"wf-key"}',
        }
        mapped = DifyClient.from_config(config, workflow_code='wf-01-project-analysis')
        self.assertEqual(mapped.api_key, 'wf-key')
        fallback = DifyClient.from_config(config, workflow_code='unknown-code')
        self.assertEqual(fallback.api_key, 'fallback-key')


if __name__ == '__main__':
    unittest.main()

# -*- coding: utf-8 -*-
"""编制助手「自由改写」服务层单元测试（FakeClient，不连 Dify / 不访问网络 / 不依赖数据库）。"""

import json
import unittest
from unittest.mock import patch

from flask import Flask

from web.services.dify_client import DifyClient, DifyError
from web.services.llm_rewriter import (
    DEFAULT_REWRITE_WORKFLOW_CODE,
    RewriteError,
    is_configured,
    rewrite_section,
)

ORIGINAL = '原章节正文：项目总投资约 1200 万元。'
REWRITTEN = '改写后的章节正文：项目总投资约 1200 万元，资金筹措以自有资金为主。'

BASE_ARGS = ('请压缩并保持数据不变', '3.2', '投资估算', ORIGINAL)


def succeeded(outputs):
    return {'status': 'succeeded', 'outputs': outputs, 'workflow_run_id': 'run-1'}


class FakeClient:
    """只记录调用并返回预设结果的假 Dify 客户端。"""

    _UNSET = object()

    def __init__(self, result=_UNSET, error=None):
        self.result = (
            succeeded({'rewritten_content': REWRITTEN}) if result is self._UNSET else result
        )
        self.error = error
        self.calls = []

    def run_workflow(self, inputs, user):
        self.calls.append({'inputs': inputs, 'user': user})
        if self.error is not None:
            raise self.error
        return self.result


class RewriteSectionSuccessTest(unittest.TestCase):

    def test_success_returns_stripped_content_and_complete_inputs(self):
        client = FakeClient(succeeded({'rewritten_content': '  ' + REWRITTEN + '\n'}))
        result = rewrite_section(*BASE_ARGS, client=client)
        self.assertEqual(result, REWRITTEN)
        self.assertEqual(len(client.calls), 1)
        call = client.calls[0]
        self.assertEqual(call['user'], 'assistant-rewriter')
        self.assertEqual(call['inputs'], {
            'instruction': '请压缩并保持数据不变',
            'section_code': '3.2',
            'section_title': '投资估算',
            'current_content': ORIGINAL,
        })
        self.assertNotIn('project_context', call['inputs'])

    def test_custom_user_and_client_bypasses_config(self):
        client = FakeClient()
        result = rewrite_section(*BASE_ARGS, client=client, user='xmglxtv5:7')
        self.assertEqual(result, REWRITTEN)
        self.assertEqual(client.calls[0]['user'], 'xmglxtv5:7')

    def test_output_key_priority(self):
        client = FakeClient(succeeded({
            'answer': '来自 answer',
            'text': '来自 text',
            'content': '来自 content',
            'rewritten_content': '来自 rewritten_content',
        }))
        self.assertEqual(rewrite_section(*BASE_ARGS, client=client), '来自 rewritten_content')

    def test_output_keys_fallback_in_order(self):
        for key in ('content', 'text', 'answer'):
            with self.subTest(key=key):
                client = FakeClient(succeeded({key: '  来自 %s  ' % key}))
                self.assertEqual(rewrite_section(*BASE_ARGS, client=client), '来自 %s' % key)

    def test_non_string_or_blank_earlier_key_falls_through(self):
        client = FakeClient(succeeded({
            'rewritten_content': ['不是字符串'],
            'content': '   ',
            'text': 123,
            'answer': '有效改写结果',
        }))
        self.assertEqual(rewrite_section(*BASE_ARGS, client=client), '有效改写结果')

    def test_project_context_dict_list_str_and_none(self):
        cases = [
            ({'project_name': '合成项目', 'facts': [1, 2]}, 'json_dict'),
            ([{'name': '合成项目'}], 'json_list'),
            ('已有上下文文本', 'raw_str'),
        ]
        for value, mode in cases:
            with self.subTest(mode=mode):
                client = FakeClient()
                rewrite_section(*BASE_ARGS, client=client, project_context=value)
                sent = client.calls[0]['inputs']['project_context']
                if mode == 'json_dict':
                    self.assertIsInstance(sent, str)
                    self.assertEqual(json.loads(sent), value)
                elif mode == 'json_list':
                    self.assertIsInstance(sent, str)
                    self.assertEqual(json.loads(sent), value)
                else:
                    self.assertEqual(sent, value)

    def test_unserializable_project_context_falls_back_to_text(self):
        client = FakeClient()
        rewrite_section(*BASE_ARGS, client=client, project_context={1, 2})
        self.assertIsInstance(client.calls[0]['inputs']['project_context'], str)

    def test_inputs_are_coerced_to_text(self):
        client = FakeClient()
        rewrite_section(None, 3.2, '投资估算', ORIGINAL, client=client)
        inputs = client.calls[0]['inputs']
        self.assertEqual(inputs['instruction'], '')
        self.assertEqual(inputs['section_code'], '3.2')


class RewriteSectionErrorTest(unittest.TestCase):

    def test_non_succeeded_statuses_are_rejected(self):
        for status in ('failed', 'stopped', 'running', None, '', 'SUCCEEDED'):
            with self.subTest(status=status):
                result = {'status': status, 'outputs': {'rewritten_content': REWRITTEN}}
                client = FakeClient(result)
                with self.assertRaises(RewriteError) as ctx:
                    rewrite_section(*BASE_ARGS, client=client)
                self.assertIn('未成功完成', str(ctx.exception))

    def test_non_dict_result_is_rejected(self):
        for result in (None, [], 'succeeded', 123):
            with self.subTest(result=result):
                client = FakeClient(result)
                with self.assertRaises(RewriteError) as ctx:
                    rewrite_section(*BASE_ARGS, client=client)
                self.assertIn('格式异常', str(ctx.exception))

    def test_missing_or_invalid_outputs_are_rejected(self):
        cases = [
            {'status': 'succeeded'},
            {'status': 'succeeded', 'outputs': None},
            {'status': 'succeeded', 'outputs': []},
            {'status': 'succeeded', 'outputs': {}},
            {'status': 'succeeded', 'outputs': {'other': '无关字段'}},
            {'status': 'succeeded', 'outputs': {'rewritten_content': ''}},
            {'status': 'succeeded', 'outputs': {'rewritten_content': '   \n\t '}},
            {'status': 'succeeded', 'outputs': {'rewritten_content': ['列表']}},
            {'status': 'succeeded', 'outputs': {'content': None, 'answer': 12}},
        ]
        for result in cases:
            with self.subTest(result=result):
                client = FakeClient(result)
                with self.assertRaises(RewriteError) as ctx:
                    rewrite_section(*BASE_ARGS, client=client)
                self.assertIn('未返回有效内容', str(ctx.exception))

    def test_output_equal_to_current_content_is_rejected(self):
        cases = [ORIGINAL, '  ' + ORIGINAL + '\n']
        for output in cases:
            with self.subTest(output=output):
                client = FakeClient(succeeded({'rewritten_content': output}))
                with self.assertRaises(RewriteError) as ctx:
                    rewrite_section(*BASE_ARGS, client=client)
                self.assertIn('未产生有效改动', str(ctx.exception))

    def test_output_with_changed_text_is_accepted(self):
        # 只比较 strip 后的完整文本；真实内容变化即视为有效改写。
        changed = '改写后的章节正文: 项目总投资约 1200 万元，资金筹措以自有资金为主。'
        client = FakeClient(succeeded({'rewritten_content': '  ' + changed + '  '}))
        self.assertEqual(rewrite_section(*BASE_ARGS, client=client), changed)

    def test_dify_error_is_wrapped_without_leaking_sensitive_detail(self):
        sensitive = 'Bearer sk-test-secret-key prompt=客户原文'
        client = FakeClient(error=DifyError(
            'Dify HTTP 401: %s' % sensitive, retryable=False, status_code=401
        ))
        with self.assertRaises(RewriteError) as ctx:
            rewrite_section(*BASE_ARGS, client=client)
        message = str(ctx.exception)
        self.assertEqual(message, '自由改写工作流调用失败，请稍后重试或联系管理员。')
        self.assertNotIn('sk-test-secret-key', message)
        self.assertNotIn(sensitive, message)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_unexpected_client_exception_is_wrapped_without_leaking(self):
        client = FakeClient(error=RuntimeError('socket boom sk-leak token=abc'))
        with self.assertRaises(RewriteError) as ctx:
            rewrite_section(*BASE_ARGS, client=client)
        self.assertEqual(str(ctx.exception), '自由改写工作流调用失败，请稍后重试或联系管理员。')
        self.assertNotIn('sk-leak', str(ctx.exception))


class RewriteConfigurationTest(unittest.TestCase):

    def test_missing_configuration_raises_not_configured(self):
        cases = [
            {},
            {'DIFY_BASE_URL': 'http://dify.invalid'},
            {'DIFY_API_KEY': 'test-key'},
            {'DIFY_BASE_URL': '', 'DIFY_API_KEY': 'test-key'},
            {
                'DIFY_BASE_URL': 'http://dify.invalid',
                'DIFY_WORKFLOW_API_KEYS': json.dumps({'other-workflow': 'test-key'}),
            },
        ]
        for config in cases:
            with self.subTest(config=config):
                with self.assertRaises(RewriteError) as ctx:
                    rewrite_section(*BASE_ARGS, config=config)
                self.assertTrue(str(ctx.exception).startswith('尚未配置自由改写工作流'))

    def test_no_client_config_or_app_context_raises_not_configured(self):
        with self.assertRaises(RewriteError) as ctx:
            rewrite_section(*BASE_ARGS)
        self.assertTrue(str(ctx.exception).startswith('尚未配置自由改写工作流'))

    def test_from_config_uses_default_workflow_code(self):
        config = {'DIFY_BASE_URL': 'http://dify.invalid', 'DIFY_API_KEY': 'test-key'}
        client = FakeClient()
        with patch.object(DifyClient, 'from_config', return_value=client) as mocked:
            result = rewrite_section(*BASE_ARGS, config=config)
        self.assertEqual(result, REWRITTEN)
        mocked.assert_called_once_with(config, workflow_code='wf-13-assistant-rewrite')
        self.assertEqual(DEFAULT_REWRITE_WORKFLOW_CODE, 'wf-13-assistant-rewrite')

    def test_from_config_uses_configured_workflow_code(self):
        config = {
            'DIFY_BASE_URL': 'http://dify.invalid',
            'DIFY_API_KEY': 'test-key',
            'ASSISTANT_REWRITE_WORKFLOW_CODE': 'wf-13-custom',
        }
        client = FakeClient()
        with patch.object(DifyClient, 'from_config', return_value=client) as mocked:
            rewrite_section(*BASE_ARGS, config=config)
        mocked.assert_called_once_with(config, workflow_code='wf-13-custom')

    def test_blank_workflow_code_falls_back_to_default(self):
        for blank in ('', '   ', None, 123):
            with self.subTest(blank=blank):
                config = {
                    'DIFY_BASE_URL': 'http://dify.invalid',
                    'DIFY_API_KEY': 'test-key',
                    'ASSISTANT_REWRITE_WORKFLOW_CODE': blank,
                }
                client = FakeClient()
                with patch.object(DifyClient, 'from_config', return_value=client) as mocked:
                    rewrite_section(*BASE_ARGS, config=config)
                mocked.assert_called_once_with(
                    config, workflow_code='wf-13-assistant-rewrite'
                )

    def test_mapped_workflow_key_is_selected_without_network(self):
        config = {
            'DIFY_BASE_URL': 'http://dify.invalid',
            'DIFY_API_KEY': 'fallback-key',
            'DIFY_WORKFLOW_API_KEYS': json.dumps({
                'wf-13-assistant-rewrite': 'workflow-specific-key',
            }),
            'DIFY_TIMEOUT_SECONDS': 7,
        }
        seen = {}

        def fake_run(self, inputs, user):
            seen.update(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout,
                        user=user, inputs=inputs)
            return succeeded({'rewritten_content': REWRITTEN})

        with patch.object(DifyClient, 'run_workflow', new=fake_run):
            result = rewrite_section(*BASE_ARGS, config=config)
        self.assertEqual(result, REWRITTEN)
        self.assertEqual(seen['api_key'], 'workflow-specific-key')
        self.assertEqual(seen['base_url'], 'http://dify.invalid')
        self.assertEqual(seen['timeout'], 7)
        self.assertEqual(seen['user'], 'assistant-rewriter')

    def test_missing_workflow_mapping_falls_back_to_general_api_key(self):
        config = {
            'DIFY_BASE_URL': 'http://dify.invalid',
            'DIFY_API_KEY': 'fallback-key',
            'DIFY_WORKFLOW_API_KEYS': json.dumps({'other-workflow': 'other-key'}),
        }
        seen = {}

        def fake_run(self, inputs, user):
            seen['api_key'] = self.api_key
            return succeeded({'rewritten_content': REWRITTEN})

        with patch.object(DifyClient, 'run_workflow', new=fake_run):
            rewrite_section(*BASE_ARGS, config=config)
        self.assertEqual(seen['api_key'], 'fallback-key')

    def test_uses_current_app_config_when_config_not_passed(self):
        app = Flask(__name__)
        app.config.update({
            'DIFY_BASE_URL': 'http://dify.invalid',
            'DIFY_API_KEY': 'test-key',
            'ASSISTANT_REWRITE_WORKFLOW_CODE': 'wf-13-from-app',
        })
        client = FakeClient()
        with app.app_context():
            with patch.object(DifyClient, 'from_config', return_value=client) as mocked:
                result = rewrite_section(*BASE_ARGS)
            self.assertTrue(is_configured())
            self.assertTrue(is_configured(app.config))
        self.assertEqual(result, REWRITTEN)
        mocked.assert_called_once_with(app.config, workflow_code='wf-13-from-app')
        self.assertTrue(is_configured(app.config))
        self.assertFalse(is_configured())

    def test_is_configured(self):
        self.assertFalse(is_configured())
        self.assertFalse(is_configured({}))
        self.assertFalse(is_configured({'DIFY_BASE_URL': 'http://dify.invalid'}))
        self.assertFalse(is_configured({'DIFY_API_KEY': 'test-key'}))
        self.assertTrue(is_configured({
            'DIFY_BASE_URL': 'http://dify.invalid',
            'DIFY_API_KEY': 'test-key',
        }))
        self.assertTrue(is_configured({
            'DIFY_BASE_URL': 'http://dify.invalid',
            'DIFY_WORKFLOW_API_KEYS': json.dumps({
                'wf-13-assistant-rewrite': 'workflow-specific-key',
            }),
        }))
        self.assertFalse(is_configured({
            'DIFY_BASE_URL': 'http://dify.invalid',
            'DIFY_WORKFLOW_API_KEYS': json.dumps({'other-workflow': 'other-key'}),
        }))


if __name__ == '__main__':
    unittest.main()

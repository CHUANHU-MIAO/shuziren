# -*- coding: utf-8 -*-
"""编制助手「自由改写」可选 Dify 工作流服务层。

职责边界：
- 只负责把负责人的改写指令 + 当前章节内容交给 Dify 工作流，并取回改写后的 Markdown；
- 不修改报告/章节/版本/任务等任何业务数据，不写数据库，不发送通知；
- 不读取、记录或对外泄露任何 API Key / 完整提示词；对外错误统一为安全短句 RewriteError。

配置来源（服务端，禁止写入代码/前端/日志）：
- ``DIFY_BASE_URL``：Dify 基础地址；
- ``DIFY_WORKFLOW_API_KEYS``：可选 JSON 映射（工作流逻辑代码 → 应用 API Key），优先取
  ``workflow_code`` 对应的 Key；缺失时回退到 ``DIFY_API_KEY``；
- ``DIFY_TIMEOUT_SECONDS``：可选超时秒数，默认 120；
- ``ASSISTANT_REWRITE_WORKFLOW_CODE``：可选，默认 ``wf-13-assistant-rewrite``。

调用约定（Dify 工作流输入）：
- ``instruction``：负责人的改写指令（原样传入）；
- ``section_code``、``section_title``：章节标识与标题；
- ``current_content``：章节当前内容；
- ``project_context``：可选项目上下文。``dict``/``list`` 等结构用
  ``json.dumps(..., ensure_ascii=False)`` 转成 JSON 字符串后传入，``str`` 原样传入，
  ``None`` 不传该字段。

调用约定（Dify 工作流输出）：
- 运行状态必须为 ``succeeded``；
- 从 ``outputs`` 依次尝试 ``rewritten_content``、``content``、``text``、``answer``，
  取第一个非空字符串并 ``strip()`` 后返回；
- 若取到的文本去除首尾空白后与 ``current_content`` 相同，视为模型未产生有效改动并报错。
"""

import json

from flask import current_app

from web.services.dify_client import DifyClient, DifyError


DEFAULT_REWRITE_WORKFLOW_CODE = 'wf-13-assistant-rewrite'

# 对外错误统一使用固定安全短句，不拼接底层异常/响应体，避免泄露 Key、提示词或客户资料。
_MSG_NOT_CONFIGURED = '尚未配置自由改写工作流，请联系管理员完成 Dify 工作流与 API Key 配置。'
_MSG_INIT_FAILED = '自由改写工作流初始化失败，请联系管理员检查 Dify 配置。'
_MSG_CALL_FAILED = '自由改写工作流调用失败，请稍后重试或联系管理员。'
_MSG_RUN_NOT_SUCCEEDED = '自由改写工作流未成功完成，请稍后重试。'
_MSG_BAD_RESPONSE = '自由改写工作流返回结果格式异常，请稍后重试。'
_MSG_EMPTY_OUTPUT = '自由改写工作流未返回有效内容，请稍后重试。'
_MSG_NO_CHANGE = '模型未产生有效改动，请调整改写指令后重试。'

_OUTPUT_KEYS = ('rewritten_content', 'content', 'text', 'answer')


class RewriteError(Exception):
    """自由改写失败（未配置、调用异常、运行失败、输出无效或没有产生改动）。"""


def _workflow_code(config):
    code = config.get('ASSISTANT_REWRITE_WORKFLOW_CODE')
    if not isinstance(code, str) or not code.strip():
        return DEFAULT_REWRITE_WORKFLOW_CODE
    return code.strip()


def _resolve_config(config):
    """未显式传 config 时读取 Flask current_app.config；不可用时视为未配置。"""
    if config is not None:
        return config
    try:
        return current_app.config
    except RuntimeError:
        raise RewriteError(_MSG_NOT_CONFIGURED) from None


def _build_client(config):
    try:
        code = _workflow_code(config)
        return DifyClient.from_config(config, workflow_code=code)
    except DifyError as error:
        if getattr(error, 'code', None) == 'DIFY_NOT_CONFIGURED':
            raise RewriteError(_MSG_NOT_CONFIGURED) from None
        raise RewriteError(_MSG_INIT_FAILED) from None
    except Exception:
        raise RewriteError(_MSG_INIT_FAILED) from None


def is_configured(config=None):
    """只读判断自由改写工作流是否具备 Dify 基础配置（base_url + 可用 API Key）。

    未传 config 且不在 Flask 应用上下文时返回 False；不抛异常、不访问网络。
    """
    try:
        cfg = _resolve_config(config)
        _build_client(cfg)
    except Exception:
        return False
    return True


def _as_text(value):
    if value is None:
        return ''
    return value if isinstance(value, str) else str(value)


def _build_inputs(instruction, section_code, section_title, current_content, project_context):
    inputs = {
        'instruction': _as_text(instruction),
        'section_code': _as_text(section_code),
        'section_title': _as_text(section_title),
        'current_content': _as_text(current_content),
    }
    if project_context is not None:
        if isinstance(project_context, str):
            inputs['project_context'] = project_context
        else:
            try:
                inputs['project_context'] = json.dumps(project_context, ensure_ascii=False)
            except (TypeError, ValueError):
                inputs['project_context'] = str(project_context)
    return inputs


def _extract_rewritten(result, current_content):
    if not isinstance(result, dict):
        raise RewriteError(_MSG_BAD_RESPONSE)
    status = result.get('status')
    if status != 'succeeded':
        raise RewriteError(_MSG_RUN_NOT_SUCCEEDED)
    outputs = result.get('outputs')
    if not isinstance(outputs, dict):
        raise RewriteError(_MSG_EMPTY_OUTPUT)

    candidate = None
    for key in _OUTPUT_KEYS:
        value = outputs.get(key)
        if isinstance(value, str) and value.strip():
            candidate = value.strip()
            break
    if candidate is None:
        raise RewriteError(_MSG_EMPTY_OUTPUT)
    if candidate == _as_text(current_content).strip():
        raise RewriteError(_MSG_NO_CHANGE)
    return candidate


def rewrite_section(instruction, section_code, section_title, current_content, *,
                    project_context=None, client=None, config=None,
                    user='assistant-rewriter'):
    """调用 Dify 工作流按负责人指令改写单个章节，返回改写后的 Markdown 文本。

    :param instruction: 改写指令（如“压缩到 300 字以内”“补充投资估算依据”）。
    :param section_code: 章节标识（如 ``3.2`` 或章节 id 字符串）。
    :param section_title: 章节标题。
    :param current_content: 章节当前内容（作为改写底稿传给工作流）。
    :param project_context: 可选项目上下文；dict/list 自动转 JSON 字符串，str 原样，
        其他类型尽量 JSON 序列化，失败时回退为 ``str()``；None 不传。
    :param client: 可注入的客户端（测试或无 Flask 上下文时使用）；需实现
        ``run_workflow(inputs, user)`` 并返回含 ``status``/``outputs`` 的 dict。
        未传时按 config（或 ``current_app.config``）通过 ``DifyClient.from_config`` 构建。
    :param config: 配置映射；仅在使用默认客户端且未传 ``client`` 时生效。
    :param user: 传给 Dify 的终端用户标识。
    :raises RewriteError: 未配置、初始化/调用失败、运行状态不是 ``succeeded``、
        输出缺失/非字符串、或输出去除首尾空白后与原文相同。
    :return: 去除首尾空白后的改写文本（Markdown）。
    """
    if client is None:
        cfg = _resolve_config(config)
        client = _build_client(cfg)

    inputs = _build_inputs(
        instruction, section_code, section_title, current_content, project_context
    )

    try:
        result = client.run_workflow(inputs, user)
    except DifyError:
        raise RewriteError(_MSG_CALL_FAILED) from None
    except Exception:
        raise RewriteError(_MSG_CALL_FAILED) from None

    return _extract_rewritten(result, current_content)

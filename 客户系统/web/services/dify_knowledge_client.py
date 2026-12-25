"""C13：Dify 1.21 知识库（Knowledge API）最小客户端。

提供正式成果同步/生命周期需要的动作（依据已核验的 Dify 1.21.0 契约）：
- POST {api}/datasets/{dataset_id}/document/create-by-text  —— 按文本创建文档；
- GET  {api}/datasets/{dataset_id}/documents/{batch}/indexing-status —— 查询索引状态；
- DELETE {api}/datasets/{dataset_id}/documents/{document_id} —— 移除派生的知识库文档
  （Phase 2：仅移除 Dify 派生检索副本，不触达业务数据库/成果文件）。

边界与约束：
- 不提供更新文档能力（新版本以“新成果文档 + 移除旧派生文档”处理）；
- DIFY_BASE_URL 可能已含 /v1（服务端现有值即以 /v1 结尾），也可不含；
  统一规范化为 ``<base>/v1`` 后再拼接 ``/datasets/...``，不写死任何地址；
- API Key 只保存在实例私有属性中，绝不进入异常文本、日志或 __repr__；
- 不把 Dify 响应体原文写入异常（只保留 HTTP 状态、异常类名与固定中文提示），
  调用方拿到的错误文本可安全落库/返回给管理员（仍会再做一次脱敏与截断）；
- create-by-text 的网络超时/5xx/响应无法解析时结果未知（Dify 可能已写入文档），
  ``outcome_unknown=True``，调用方不得据此盲目自动重试。
"""

import json
import socket
import urllib.error
import urllib.parse
import urllib.request


class DifyKnowledgeError(Exception):
    """知识库客户端结构化异常（message 为固定脱敏短句，不含 Key/请求体）。"""

    def __init__(self, message, *, code='DIFY_KNOWLEDGE_ERROR', http_status=None,
                 outcome_unknown=False, retryable=False):
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status
        # create 请求结果未知：Dify 可能已经写入文档，重试可能重复创建。
        self.outcome_unknown = bool(outcome_unknown)
        # 仅作信息提示：再次执行同一请求是否安全（不代表会自动重试）。
        self.retryable = bool(retryable)


def normalize_api_base(base_url):
    """把 DIFY_BASE_URL 规范化为 ``<root>/v1``（幂等）。"""
    base = (base_url or '').strip().rstrip('/')
    if base.lower().endswith('/v1'):
        base = base[:-3].rstrip('/')
    return base + '/v1'


class DifyKnowledgeClient:
    """Dify 知识库最小 HTTP 客户端（标准库实现，不新增第三方依赖）。"""

    def __init__(self, base_url, dataset_id, api_key, timeout=60):
        if not base_url or not dataset_id or not api_key:
            raise DifyKnowledgeError(
                '知识库客户端配置不完整（缺少地址、数据集或密钥）',
                code='DIFY_NOT_CONFIGURED', retryable=False)
        self._base_url = normalize_api_base(base_url)
        self._dataset_id = str(dataset_id)
        self._api_key = str(api_key)
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError):
            timeout_value = 60.0
        if timeout_value <= 0:
            timeout_value = 60.0
        self.timeout = timeout_value

    def __repr__(self):
        # 绝不输出 _api_key
        return '<DifyKnowledgeClient dataset=%s timeout=%s>' % (
            self._dataset_id, self.timeout)

    __str__ = __repr__

    def _url(self, path):
        dataset = urllib.parse.quote(self._dataset_id, safe='')
        return '%s/datasets/%s%s' % (self._base_url, dataset, path)

    def _request(self, method, url, body, action):
        """发送一次 HTTP 请求并解析 JSON；错误只暴露状态码/异常类名。"""
        headers = {
            'Authorization': 'Bearer ' + self._api_key,
            'Content-Type': 'application/json',
        }
        request = urllib.request.Request(
            url, data=body, headers=headers, method=method)
        is_create = action == 'create'
        fail_code = 'DIFY_CREATE_OUTCOME_UNKNOWN' if is_create else 'DIFY_POLL_FAILED'
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status = getattr(response, 'status', None) or response.getcode()
                raw = response.read().decode('utf-8', errors='replace')
        except urllib.error.HTTPError as error:
            http_status = error.code
            try:
                error.read()
            except Exception:
                pass
            if 400 <= http_status < 500:
                # Dify 明确拒绝：未创建文档，人工重试不会重复写入。
                raise DifyKnowledgeError(
                    'Dify 拒绝了知识库%s请求（HTTP %s）'
                    % ('创建' if is_create else '状态查询', http_status),
                    code='DIFY_REQUEST_REJECTED', http_status=http_status,
                    outcome_unknown=False, retryable=True) from None
            raise DifyKnowledgeError(
                'Dify 知识库%s请求失败（HTTP %s）'
                % ('创建' if is_create else '状态查询', http_status),
                code=fail_code, http_status=http_status,
                outcome_unknown=is_create, retryable=not is_create) from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError,
                ValueError) as error:
            raise DifyKnowledgeError(
                'Dify 知识库%s请求网络异常（%s）'
                % ('创建' if is_create else '状态查询', type(error).__name__),
                code=fail_code, outcome_unknown=is_create,
                retryable=not is_create) from None

        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            payload = None
        if not isinstance(payload, dict):
            raise DifyKnowledgeError(
                'Dify 知识库%s响应无法解析（HTTP %s）'
                % ('创建' if is_create else '状态查询', status),
                code=fail_code, http_status=status,
                outcome_unknown=is_create, retryable=not is_create)
        return payload

    def create_document_by_text(self, name, text):
        """按文本创建文档（Dify create-by-text）。

        返回 ``{'document_id', 'document_name', 'batch', 'indexing_status'}``；
        响应缺少 document.id 时抛 ``outcome_unknown=True`` 的错误（文档可能已创建）。
        """
        body = json.dumps({
            'name': name,
            'text': text,
            'indexing_technique': 'high_quality',
            'doc_language': 'Chinese',
            'process_rule': {'mode': 'automatic'},
        }, ensure_ascii=False).encode('utf-8')
        payload = self._request(
            'POST', self._url('/document/create-by-text'), body, action='create')
        document = payload.get('document')
        if not isinstance(document, dict):
            document = {}
        document_id = document.get('id')
        if document_id in (None, ''):
            raise DifyKnowledgeError(
                'Dify 创建响应缺少文档标识，无法确认文档是否已生成',
                code='DIFY_RESPONSE_INVALID', outcome_unknown=True,
                retryable=False)
        batch = payload.get('batch')
        return {
            'document_id': str(document_id),
            'document_name': document.get('name') or name,
            'batch': None if batch in (None, '') else str(batch),
            'indexing_status': document.get('indexing_status'),
        }

    def get_indexing_status(self, batch):
        """查询批次索引状态，返回 ``[{'id', 'indexing_status', 'error'}, ...]``。"""
        if batch in (None, ''):
            raise DifyKnowledgeError(
                '缺少索引批次号，无法查询知识库索引状态',
                code='DIFY_RESPONSE_INVALID', retryable=False)
        batch_part = urllib.parse.quote(str(batch), safe='')
        payload = self._request(
            'GET', self._url('/documents/%s/indexing-status' % batch_part),
            None, action='poll')
        data = payload.get('data')
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            raise DifyKnowledgeError(
                'Dify 知识库索引状态响应格式异常',
                code='DIFY_RESPONSE_INVALID', retryable=True)
        items = []
        for item in data:
            if not isinstance(item, dict):
                continue
            items.append({
                'id': None if item.get('id') is None else str(item.get('id')),
                'indexing_status': item.get('indexing_status'),
                'error': item.get('error'),
            })
        return items

    def delete_document(self, dataset_id, document_id):
        """移除 Dify 派生知识库文档（DELETE）。

        返回 ``{'removed': True, 'already_absent': bool}``：
        - 204/2xx：已移除，``already_absent=False``；
        - 404：文档不存在（已移除），仍视为成功，``already_absent=True``；
        - 401/403：鉴权/权限不足失败（``DIFY_REMOVE_AUTH_FAILED``）；
        - 其它 4xx/5xx/网络超时：失败（``DIFY_REMOVE_REJECTED`` /
          ``DIFY_REMOVE_FAILED`` / ``DIFY_REMOVE_NETWORK_ERROR``），可人工重试。

        异常只含固定短句、HTTP 状态与异常类名，不含 Key/响应体。
        """
        if dataset_id in (None, '') or document_id in (None, ''):
            raise DifyKnowledgeError(
                '缺少知识库数据集或文档标识，无法移除知识库文档',
                code='DIFY_RESPONSE_INVALID', retryable=False)
        dataset_part = urllib.parse.quote(str(dataset_id), safe='')
        document_part = urllib.parse.quote(str(document_id), safe='')
        url = '%s/datasets/%s/documents/%s' % (
            self._base_url, dataset_part, document_part)
        headers = {
            'Authorization': 'Bearer ' + self._api_key,
            'Content-Type': 'application/json',
        }
        request = urllib.request.Request(url, data=None, headers=headers, method='DELETE')
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status = getattr(response, 'status', None) or response.getcode()
                try:
                    response.read()
                except Exception:
                    pass
            if status == 204 or (status is not None and 200 <= int(status) < 300):
                return {'removed': True, 'already_absent': False}
            raise DifyKnowledgeError(
                'Dify 移除知识库文档返回异常状态（HTTP %s）' % status,
                code='DIFY_REMOVE_FAILED', http_status=status, retryable=True)
        except urllib.error.HTTPError as error:
            http_status = error.code
            try:
                error.read()
            except Exception:
                pass
            if http_status == 404:
                # 文档已不存在：按已移除处理（幂等），不视为失败。
                return {'removed': True, 'already_absent': True}
            if http_status in (401, 403):
                raise DifyKnowledgeError(
                    'Dify 拒绝移除知识库文档（HTTP %s），请检查数据集密钥权限' % http_status,
                    code='DIFY_REMOVE_AUTH_FAILED', http_status=http_status,
                    retryable=True) from None
            if 400 <= http_status < 500:
                raise DifyKnowledgeError(
                    'Dify 拒绝了知识库文档移除请求（HTTP %s）' % http_status,
                    code='DIFY_REMOVE_REJECTED', http_status=http_status,
                    retryable=True) from None
            raise DifyKnowledgeError(
                'Dify 知识库文档移除请求失败（HTTP %s）' % http_status,
                code='DIFY_REMOVE_FAILED', http_status=http_status,
                retryable=True) from None
        except DifyKnowledgeError:
            raise
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError,
                ValueError) as error:
            raise DifyKnowledgeError(
                'Dify 知识库文档移除请求网络异常（%s）' % type(error).__name__,
                code='DIFY_REMOVE_NETWORK_ERROR', retryable=True) from None

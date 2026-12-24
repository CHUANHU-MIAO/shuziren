"""C13 Phase 1：管理员手动将已归档正式成果同步到 Dify 专用知识库。

范围与边界（见任务说明，不扩大）：
- 只同步 ``deliverable_status == '已归档'`` 的正式成果；已生成/已废止拒绝；
- 只由管理员手动入队；独立 worker（``ai_task_worker.py`` 内的
  ``DeliverableKnowledgeScheduler``）串行异步执行，不阻塞 HTTP，不自动监听归档、
  不自动全量回填、不创建 AiTask、不改成果/报告状态；
- 状态只写 ``ReportDeliverable.generation_log`` JSON 的新键 ``dify_sync``，
  不新增表/列/迁移，改写时保留原有其它键（void、archived_at、checks 等）；
- Dify 只是派生副本，业务系统主存；不删除/更新 Dify 既有文档（Phase 1 不做）；
- 文本来源：先 Word ``word_path``，不存在/解析不可用/文本不可用时回退 PDF
  ``pdf_path``；均相对 ``instance/deliverables/``（复用
  ``deliverable_service._storage_root()``）；提取复用 ``document_parser.parse_file``；
- 文本为空或过短（少于 ``MIN_EXTRACTED_TEXT_LENGTH`` 字符）不调用 Dify，记明确失败；
- 不自动重试：失败只记录（``error_code`` / ``last_error`` / ``retryable`` /
  ``attempts``；``next_retry_at`` 固定为空，不自动重试）。管理员可手动再次入队重试；
  但 create-by-text 超时/5xx/响应异常时文档可能已在 Dify 创建，记录
  ``DIFY_CREATE_OUTCOME_UNKNOWN`` 且 ``create_outcome_unknown=True``，人工重试可能
  重复创建——单实例 worker 与状态机只能阻止“同一 worker 内重复提交”，无法消除
  Dify 已写入但响应丢失造成的重复风险（Phase 1 不实现 Dify 删除/按名查重）。

状态机（写入 generation_log.dify_sync.status）::

    待同步 --(worker 认领)--> 同步中 --(create 返回 completed)--> 已同步
                                  |--(create 已受理，索引未完成)--> 索引中 --(轮询 completed)--> 已同步
                                  |--(create 明确失败/结果未知/解析失败等)--> 失败
    索引中 --(轮询 error)--> 失败（不自动重建同一文档）
    索引中 --(GET 连续失败达到 MAX_POLL_FAILURES)--> 失败（人工重试只续查同一 batch）
    同步中 --(worker 启动/recover)--> 待同步
    失败 --(管理员手动重试：无 document_id)--> 待同步（重新提交）
    失败 --(管理员手动重试：已有 document_id + batch)--> 索引中（仅续查，不重建）
    已同步 --(再次入队/worker)--> no-op（no-op 条件：source_file_hash 未变化）
    已同步 --(源文件 hash 变化/缺失)--> 失败 SOURCE_CHANGED/SOURCE_FILE_MISSING（不重新上传）
    任意状态 --(成果已废止/已生成，worker 处理前校验)--> 失败 DELIVERABLE_NOT_ARCHIVED（不调用 Dify）

幂等与并发：
- 入队幂等：待同步/同步中/索引中再次入队为 no-op；已同步且源文件 hash 相同为 no-op；
- worker 只处理 待同步/索引中（同步中由当前在途请求持有；崩溃遗留由 recover 恢复）；
- 认领“待同步→同步中”用 generation_log 文本的 compare-and-swap
  （UPDATE ... WHERE generation_log = 旧文本），SQLite 下无需新锁表即可避免两个
  worker 同时认领同一成果；本调度仍按单实例 worker 约定部署；
- 一旦 dify_sync 记录出现 document_id，后续任何处理只轮询同一 batch 的索引状态，
  绝不再次调用 create-by-text。

安全：
- 配置只从进程环境变量读取（服务端 .env 由 env_loader 载入 os.environ），
  错误信息只含变量名不含值；API Key 不进日志/响应/DB 错误文本/__repr__；
- last_error 统一脱敏（替换 Key、Bearer 串、Dify Key 形态）并截断 ≤300 字；
- 日志不打印真实文档内容/请求体/响应体原文。

Phase 1 局限（后续迭代）：不删除已废止成果的 Dify 文档；不做后端受控检索；
不改 Dify 工作流；不脱敏；不做自动同步/自动重试；create 结果未知时需管理员在
Dify 核对；POST 入队只在 HTTP 请求内做轻量校验与文件哈希，不解析文档正文。
"""

import datetime
import hashlib
import json
import logging
import os
import re

from web.services.dify_knowledge_client import DifyKnowledgeClient, DifyKnowledgeError

_logger = logging.getLogger(__name__)

# ---- 状态常量 ----
SYNC_STATUS_PENDING = '待同步'
SYNC_STATUS_SYNCING = '同步中'
SYNC_STATUS_INDEXING = '索引中'
SYNC_STATUS_SYNCED = '已同步'
SYNC_STATUS_FAILED = '失败'
SYNC_STATUSES = (SYNC_STATUS_PENDING, SYNC_STATUS_SYNCING, SYNC_STATUS_INDEXING,
                 SYNC_STATUS_SYNCED, SYNC_STATUS_FAILED)
SOURCE_MISMATCH_CODES = ('SOURCE_CHANGED', 'SOURCE_FILE_MISSING')

DELIVERABLE_ARCHIVED = '已归档'

# ---- 环境变量名（只读服务端环境变量；值不落库/日志/响应） ----
ENV_SYNC_ENABLED = 'DIFY_DELIVERABLE_SYNC_ENABLED'
ENV_BASE_URL = 'DIFY_BASE_URL'
ENV_DATASET_ID = 'DIFY_DELIVERABLE_DATASET_ID'
ENV_API_KEY = 'DIFY_DELIVERABLE_DATASET_API_KEY'
ENV_POLL_INTERVAL = 'DIFY_DELIVERABLE_SYNC_POLL_INTERVAL_SECONDS'
ENV_TIMEOUT = 'DIFY_DELIVERABLE_SYNC_TIMEOUT_SECONDS'

DEFAULT_POLL_INTERVAL_SECONDS = 5.0
DEFAULT_TIMEOUT_SECONDS = 60.0
MIN_EXTRACTED_TEXT_LENGTH = 20
MAX_ERROR_LENGTH = 300
MAX_POLL_FAILURES = 3
MAX_DOCUMENT_NAME_LENGTH = 100


class SyncConfigError(Exception):
    """同步配置缺失（只含变量名，不含值）。"""


class SyncStateConflict(Exception):
    """generation_log 并发更新冲突（多轮 CAS 仍失败）。"""


class _SourceUnavailable(Exception):
    """源文件缺失/解析失败/文本为空或过短。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _utc_now():
    return datetime.datetime.utcnow().isoformat(timespec='seconds') + 'Z'


# ---- 配置读取（每次调用时读环境变量，便于 worker/测试注入） ----

def _env_value(name):
    raw = os.environ.get(name)
    if raw is None:
        return None
    raw = raw.strip()
    return raw or None


def is_sync_enabled():
    """仅当 DIFY_DELIVERABLE_SYNC_ENABLED 严格为 '1' 时开启；默认关闭。"""
    return _env_value(ENV_SYNC_ENABLED) == '1'


def poll_interval_seconds():
    raw = _env_value(ENV_POLL_INTERVAL)
    try:
        value = float(raw) if raw is not None else DEFAULT_POLL_INTERVAL_SECONDS
    except (TypeError, ValueError):
        value = DEFAULT_POLL_INTERVAL_SECONDS
    if value <= 0:
        value = DEFAULT_POLL_INTERVAL_SECONDS
    return min(max(value, 0.05), 3600.0)


def timeout_seconds():
    raw = _env_value(ENV_TIMEOUT)
    try:
        value = float(raw) if raw is not None else DEFAULT_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    if value <= 0:
        value = DEFAULT_TIMEOUT_SECONDS
    return min(max(value, 1.0), 600.0)


def build_client_from_env():
    """按环境变量构建知识库客户端；缺失时抛 SyncConfigError（只列变量名）。"""
    base_url = _env_value(ENV_BASE_URL)
    dataset_id = _env_value(ENV_DATASET_ID)
    api_key = _env_value(ENV_API_KEY)
    missing = [name for name, value in (
        (ENV_BASE_URL, base_url),
        (ENV_DATASET_ID, dataset_id),
        (ENV_API_KEY, api_key),
    ) if not value]
    if missing:
        raise SyncConfigError('知识库同步服务配置不完整（缺少：%s）' % '、'.join(missing))
    return DifyKnowledgeClient(base_url, dataset_id, api_key, timeout=timeout_seconds())


# ---- 脱敏与日志序列化 ----

_BEARER_RE = re.compile(r'(Bearer\s+)[A-Za-z0-9._\-]+', re.IGNORECASE)
_DIFY_KEY_SHAPE_RE = re.compile(r'\b(?:app|dataset)-[A-Za-z0-9_\-]{6,}')
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]+')
_SPACES_RE = re.compile(r'\s+')


def sanitize_error(message, api_key=None, limit=MAX_ERROR_LENGTH):
    """脱敏并截断错误短消息（≤ limit 字符），用于 last_error/日志。"""
    text = '' if message is None else str(message)
    if api_key:
        text = text.replace(str(api_key), '[REDACTED]')
    text = _BEARER_RE.sub(r'\1[REDACTED]', text)
    text = _DIFY_KEY_SHAPE_RE.sub('[REDACTED]', text)
    text = _CONTROL_RE.sub(' ', text)
    text = _SPACES_RE.sub(' ', text).strip()
    if limit and len(text) > limit:
        text = text[:max(1, limit - 1)] + '…'
    return text


def _parse_log(raw):
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _dump_log(log):
    return json.dumps(log, ensure_ascii=False)


def get_sync_record(deliverable):
    """返回 generation_log.dify_sync 的浅拷贝；不存在时为 None（不写库）。"""
    sync = _parse_log(getattr(deliverable, 'generation_log', None)).get('dify_sync')
    return dict(sync) if isinstance(sync, dict) else None


# ---- generation_log 原子读改写（CAS，不改其它键） ----

def _cas_update_log(deliverable_id, expected_raw, new_raw):
    """仅当 generation_log 仍等于读取时的旧文本才写入；返回是否写入成功。"""
    from sqlalchemy import update

    from web.extensions import db
    from web.report_models import ReportDeliverable

    stmt = update(ReportDeliverable).where(ReportDeliverable.id == deliverable_id)
    if expected_raw is None:
        stmt = stmt.where(ReportDeliverable.generation_log.is_(None))
    else:
        stmt = stmt.where(ReportDeliverable.generation_log == expected_raw)
    try:
        result = db.session.execute(
            stmt.values(generation_log=new_raw).execution_options(synchronize_session=False))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    rowcount = getattr(result, 'rowcount', None)
    db.session.expire_all()
    return rowcount == 1


def _mutate_sync(deliverable_id, mutate, retries=4):
    """读取最新行 → mutate(sync, row) → CAS 写回 dify_sync。

    mutate 返回 None 表示无需写入；否则返回新的 dify_sync 字典。
    原 generation_log 的其它键原样保留。CAS 多轮失败抛 SyncStateConflict。
    """
    from web.extensions import db
    from web.report_models import ReportDeliverable

    for _ in range(max(1, int(retries))):
        db.session.expire_all()
        row = db.session.get(ReportDeliverable, deliverable_id)
        if row is None:
            return None
        raw = row.generation_log
        log = _parse_log(raw)
        current = log.get('dify_sync')
        current = dict(current) if isinstance(current, dict) else {}
        new_sync = mutate(current, row)
        if new_sync is None:
            return None
        log['dify_sync'] = new_sync
        if _cas_update_log(deliverable_id, raw, _dump_log(log)):
            return new_sync
    raise SyncStateConflict('同步状态更新冲突，请稍后重试')


# ---- 来源文件与文本元数据 ----

def _resolve_storage_file(relative_path):
    """把成果相对路径解析到 instance/deliverables 内的真实文件；越界/缺失返回 None。"""
    if not relative_path:
        return None
    from web.services.deliverable_service import _storage_root

    root = os.path.realpath(_storage_root())
    candidate = os.path.realpath(os.path.join(root, str(relative_path)))
    if candidate == root or not candidate.startswith(root + os.sep):
        return None
    if not os.path.isfile(candidate):
        return None
    return candidate


def _file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _select_primary_source(deliverable):
    """入队时计算主源文件指纹：Word 优先，缺失则 PDF。"""
    for kind, relative_path in (('word', deliverable.word_path),
                                ('pdf', deliverable.pdf_path)):
        absolute = _resolve_storage_file(relative_path)
        if absolute is None:
            continue
        return {
            'kind': kind,
            'rel_path': relative_path,
            'abs_path': absolute,
            'file_hash': _file_sha256(absolute),
        }
    return None


def _extract_source(deliverable):
    """提取正文：先 Word 后 PDF（不存在/解析失败/文本为空或过短均回退尝试）。"""
    from web.services.document_parser import parse_file

    notes = []
    saw_short_text = False
    saw_parse_error = False
    saw_file = False
    for kind, label, relative_path in (('word', 'Word', deliverable.word_path),
                                       ('pdf', 'PDF', deliverable.pdf_path)):
        absolute = _resolve_storage_file(relative_path)
        if absolute is None:
            continue
        saw_file = True
        try:
            result = parse_file(absolute)
        except Exception as error:  # DocumentParseError 或第三方解析库异常
            saw_parse_error = True
            notes.append('%s解析失败（%s）' % (label, type(error).__name__))
            continue
        text = ''
        if isinstance(result, dict):
            text = result.get('text') or ''
        else:
            text = getattr(result, 'text', '') or ''
        text = str(text).strip()
        if len(text) < MIN_EXTRACTED_TEXT_LENGTH:
            saw_short_text = True
            notes.append('%s文本为空或过短' % label)
            continue
        return {
            'kind': kind,
            'rel_path': relative_path,
            'abs_path': absolute,
            'text': text,
            'file_hash': _file_sha256(absolute),
        }
    if saw_short_text:
        raise _SourceUnavailable(
            'EMPTY_TEXT',
            '成果文本为空或过短（少于 %d 字符），未提交到知识库' % MIN_EXTRACTED_TEXT_LENGTH)
    if saw_file and saw_parse_error:
        raise _SourceUnavailable(
            'PARSE_FAILED',
            '成果文件解析失败，未提交到知识库（%s）' % '；'.join(notes))
    raise _SourceUnavailable('SOURCE_FILE_MISSING', '成果 Word/PDF 文件均缺失，无法同步到知识库')


def _one_line(value):
    return _SPACES_RE.sub(' ', str(value if value is not None else '')).strip()


def build_document_text(deliverable, log, source):
    """拼接来源元数据头 + 正文，便于知识库检索时区分项目/报告/成果/归档时间/文件指纹。"""
    from web.extensions import db
    from web.models import Project
    from web.report_models import Report

    project = db.session.get(Project, deliverable.project_id)
    report = db.session.get(Report, deliverable.report_id)
    project_name = _one_line(project.name if project is not None else '未知项目')
    report_name = _one_line(report.report_name if report is not None else '未知报告')
    report_type = _one_line(report.report_type if report is not None else '')
    archived_at = _one_line(log.get('archived_at') or '未记录')
    source_label = 'Word' if source['kind'] == 'word' else 'PDF'
    header_lines = [
        '【来源元数据】',
        '项目：%s（project_id=%s）' % (project_name, deliverable.project_id),
        '报告：%s（report_id=%s，类型：%s）' % (report_name, deliverable.report_id, report_type),
        '成果：%s（deliverable_id=%s）' % (
            _one_line(deliverable.deliverable_code or '未命名成果'), deliverable.id),
        '归档时间：%s' % archived_at,
        '源文件：%s（类型：%s，SHA-256：%s）' % (
            _one_line(os.path.basename(source['rel_path'])), source_label, source['file_hash']),
        '',
        '---',
        '',
    ]
    return '\n'.join(header_lines) + source['text']


def document_name_for(deliverable):
    """确定性文档名：P{project_id}-R{report_id}-D{deliverable_id}-{code}。"""
    code = _one_line(deliverable.deliverable_code or '成果')
    code = re.sub(r'[\\/\x00-\x1f\x7f]+', '_', code)
    name = 'P%s-R%s-D%s-%s' % (deliverable.project_id, deliverable.report_id,
                               deliverable.id, code)
    if len(name) > MAX_DOCUMENT_NAME_LENGTH:
        name = name[:MAX_DOCUMENT_NAME_LENGTH]
    return name


def _verify_synced_source(sync):
    """校验已同步记录对应的源文件指纹；返回 (ok, code, message, observed_hash)。"""
    relative_path = sync.get('source_file')
    expected_hash = sync.get('source_file_hash')
    if not relative_path or not expected_hash:
        return (False, 'SOURCE_CHANGED', '同步记录缺少源文件指纹，需人工核查', None)
    absolute = _resolve_storage_file(relative_path)
    if absolute is None:
        return (False, 'SOURCE_FILE_MISSING',
                '已同步成果的源文件当前不可读取，无法校验一致性，需人工核查', None)
    observed = _file_sha256(absolute)
    if observed != expected_hash:
        return (False, 'SOURCE_CHANGED',
                '源文件内容与已同步版本不一致，为避免重复创建未重新上传，需人工核查', observed)
    return (True, None, None, observed)


# ---- 管理员手动入队 ----

def queue_deliverable_sync(report_id, deliverable_id, requested_by=None):
    """管理员手动入队（幂等）。返回 ``(deliverable, queued)``。

    - 开关未开启/配置缺失：ReportError 503（不触达 Dify）；
    - 成果不存在或不属于该报告：ReportError 404；非已归档：409；
    - 首次或失败后人工重试：写 status=待同步（queued=True）；
    - 已有待同步/同步中/索引中：no-op（queued=False）；
    - 已同步且源文件 hash 相同：no-op；hash 不同/缺失：记失败并 409（需人工核查）；
    - 已有 document_id 的失败记录：只续查/重新排队轮询同一文档，绝不重新创建；
    - 不改成果/报告其它状态、不创建 AiTask、不改 generation_log 其它键。
    """
    from web.extensions import db
    from web.report_models import ReportDeliverable
    from web.services.deliverable_service import _deliverable_or_error
    from web.services.report_service import ReportError

    if not is_sync_enabled():
        raise ReportError('知识库同步功能未开启', 503)
    try:
        build_client_from_env()
    except SyncConfigError as error:
        raise ReportError(str(error), 503)

    deliverable = _deliverable_or_error(report_id, deliverable_id)
    if deliverable.deliverable_status != DELIVERABLE_ARCHIVED:
        raise ReportError('仅已归档的正式成果可同步到知识库，当前状态：%s'
                          % (deliverable.deliverable_status or '未知'), 409)

    outcome = {}

    def _queue_mutate(sync, row):
        outcome.clear()
        now = _utc_now()
        status = sync.get('status')

        if status == SYNC_STATUS_SYNCED:
            ok, code, message, observed = _verify_synced_source(sync)
            if ok:
                outcome.update(action='noop', queued=False)
                return None
            outcome.update(action='mismatch', queued=False, message=message)
            sync.update(status=SYNC_STATUS_FAILED, error_code=code, last_error=message,
                        retryable=False, observed_source_hash=observed,
                        failed_at=now, updated_at=now)
            return sync

        if status in (SYNC_STATUS_PENDING, SYNC_STATUS_SYNCING, SYNC_STATUS_INDEXING):
            outcome.update(action='already', queued=False)
            return None

        if (status == SYNC_STATUS_FAILED and sync.get('document_id')
                and sync.get('error_code') in SOURCE_MISMATCH_CODES):
            # 已创建知识库文档但本地源文件与同步时不一致：只有源文件恢复原指纹才可恢复为已同步。
            ok, code, message, observed = _verify_synced_source(sync)
            if ok:
                outcome.update(action='restored', queued=False)
                sync.update(status=SYNC_STATUS_SYNCED, error_code=None, last_error=None,
                            retryable=None, observed_source_hash=None,
                            failed_at=None, updated_at=now)
                return sync
            outcome.update(action='mismatch', queued=False, message=message)
            sync.update(status=SYNC_STATUS_FAILED, error_code=code, last_error=message,
                        retryable=False, observed_source_hash=observed, updated_at=now)
            return sync

        if sync.get('document_id'):
            # 文档已在 Dify 创建（例如索引 error/轮询失败）：只允许续查同一文档，绝不重新创建。
            if not sync.get('batch'):
                outcome.update(
                    action='unpollable', queued=False,
                    message='该成果已创建知识库文档但缺少索引批次信息，需人工核查，不能重复创建')
                return None
            outcome.update(action='repoll', queued=True)
            sync.update(status=SYNC_STATUS_INDEXING, error_code=None, last_error=None,
                        retryable=None, failed_at=None, next_retry_at=None,
                        poll_failures=0, last_poll_error=None, updated_at=now,
                        requested_by=requested_by, requested_at=now)
            return sync

        # 首次入队，或失败后管理员手动重试（尚无知识库文档）。
        source = _select_primary_source(row)
        if source is None:
            message = '成果 Word/PDF 文件均缺失，无法同步到知识库'
            outcome.update(action='missing_source', queued=False, message=message)
            sync.update(status=SYNC_STATUS_FAILED, error_code='SOURCE_FILE_MISSING',
                        last_error=message, retryable=True, failed_at=now, updated_at=now)
            return sync
        outcome.update(action='queued', queued=True)
        new_sync = dict(sync)
        new_sync.update({
            'status': SYNC_STATUS_PENDING,
            'attempts': int(sync.get('attempts') or 0),
            'document_id': None,
            'batch': None,
            'synced_at': None,
            'source_kind': source['kind'],
            'source_file': source['rel_path'],
            'source_file_hash': source['file_hash'],
            'requested_by': requested_by,
            'requested_at': now,
            'updated_at': now,
            'last_error': None,
            'error_code': None,
            'retryable': None,
            'failed_at': None,
            'next_retry_at': None,
            'create_outcome_unknown': None,
        })
        return new_sync

    try:
        _mutate_sync(deliverable_id, _queue_mutate)
    except SyncStateConflict:
        raise ReportError('同步状态更新冲突，请稍后重试', 409)

    db.session.expire_all()
    deliverable = db.session.get(ReportDeliverable, deliverable_id)
    action = outcome.get('action')
    if action in ('mismatch', 'unpollable', 'missing_source'):
        raise ReportError(outcome.get('message') or '无法同步该成果到知识库', 409)
    return deliverable, bool(outcome.get('queued'))


# ---- worker 处理 ----

def _record_failure(deliverable_id, error_code, message, *, retryable=False,
                    expected_status=None, extra=None, api_key=None):
    """写失败状态（保留 document_id/batch 等已有字段）；返回是否写入成功。"""
    key = api_key if api_key is not None else _env_value(ENV_API_KEY)
    safe_message = sanitize_error(message, key)
    now = _utc_now()

    def _mutate(sync, row):
        if expected_status is not None and sync.get('status') != expected_status:
            return None
        sync.setdefault('attempts', 0)
        sync.setdefault('document_id', None)
        sync.update({
            'status': SYNC_STATUS_FAILED,
            'error_code': error_code,
            'last_error': safe_message,
            'retryable': bool(retryable),
            'next_retry_at': None,
            'failed_at': now,
            'updated_at': now,
        })
        if extra:
            for extra_key, extra_value in extra.items():
                if extra_value is not None:
                    sync[extra_key] = extra_value
        return sync

    try:
        return _mutate_sync(deliverable_id, _mutate) is not None
    except SyncStateConflict:
        _logger.warning('知识库同步：成果 %s 失败状态写入冲突', deliverable_id)
        return False


def _record_create_error(deliverable_id, error):
    """把 create-by-text 的 DifyKnowledgeError 映射为结构化失败记录。"""
    if error.code == 'DIFY_REQUEST_REJECTED':
        code = 'DIFY_REQUEST_REJECTED'
        retryable = True
        extra = {'http_status': error.http_status}
    elif error.code == 'DIFY_NOT_CONFIGURED':
        code = 'CONFIG_INCOMPLETE'
        retryable = True
        extra = {}
    elif error.outcome_unknown or error.code in ('DIFY_CREATE_OUTCOME_UNKNOWN',
                                                 'DIFY_RESPONSE_INVALID'):
        # 结果未知：Dify 可能已经写入文档，不自动重试；人工重试前需先到 Dify 核对。
        code = 'DIFY_CREATE_OUTCOME_UNKNOWN'
        retryable = False
        extra = {'create_outcome_unknown': True, 'http_status': error.http_status}
    else:
        code = error.code or 'DIFY_CREATE_FAILED'
        retryable = bool(error.retryable)
        extra = {'http_status': error.http_status}
    message = '提交知识库创建文档失败：%s' % error.message
    if code == 'DIFY_CREATE_OUTCOME_UNKNOWN':
        message += '；创建结果未知，请先到 Dify 核对，人工重试可能产生重复文档'
    _record_failure(deliverable_id, code, message, retryable=retryable,
                    expected_status=None, extra=extra)


def _handle_poll_failure(deliverable_id, message, api_key):
    """索引状态查询失败：前 MAX_POLL_FAILURES-1 次保持索引中由下轮自动续查，达到阈值记失败。"""
    from web.extensions import db
    from web.report_models import ReportDeliverable

    db.session.expire_all()
    row = db.session.get(ReportDeliverable, deliverable_id)
    if row is None:
        return None
    sync = _parse_log(row.generation_log).get('dify_sync')
    if not isinstance(sync, dict) or sync.get('status') != SYNC_STATUS_INDEXING:
        return None
    failures = int(sync.get('poll_failures') or 0) + 1
    safe_message = sanitize_error(message, api_key)
    now = _utc_now()
    if failures >= MAX_POLL_FAILURES:
        _record_failure(
            deliverable_id, 'DIFY_POLL_FAILED',
            '%s（连续失败 %d 次）；可手动重试续查同一文档' % (safe_message, failures),
            retryable=True, expected_status=SYNC_STATUS_INDEXING,
            extra={'poll_failures': failures})
        return SYNC_STATUS_FAILED

    def _note(sync_dict, current_row):
        if sync_dict.get('status') != SYNC_STATUS_INDEXING:
            return None
        sync_dict.update(poll_failures=failures, last_poll_error=safe_message,
                         last_checked_at=now, updated_at=now)
        return sync_dict

    try:
        _mutate_sync(deliverable_id, _note)
    except SyncStateConflict:
        return None
    return SYNC_STATUS_INDEXING


def _poll_indexing(deliverable_id, client=None):
    """查询已有文档的索引状态（不会创建文档）。"""
    from web.extensions import db
    from web.report_models import ReportDeliverable

    db.session.expire_all()
    row = db.session.get(ReportDeliverable, deliverable_id)
    if row is None:
        return None
    log = _parse_log(row.generation_log)
    sync = log.get('dify_sync')
    if not isinstance(sync, dict) or sync.get('status') != SYNC_STATUS_INDEXING:
        return None
    if client is None:
        try:
            client = build_client_from_env()
        except SyncConfigError as error:
            _record_failure(deliverable_id, 'CONFIG_INCOMPLETE', str(error),
                            retryable=True, expected_status=SYNC_STATUS_INDEXING)
            return SYNC_STATUS_FAILED
    document_id = sync.get('document_id')
    batch = sync.get('batch')
    if not document_id or not batch:
        _record_failure(
            deliverable_id, 'DIFY_RESPONSE_INVALID',
            '缺少知识库文档标识或索引批次号，无法查询索引状态，需人工核查；不会自动重建同一文档',
            retryable=False, expected_status=SYNC_STATUS_INDEXING)
        return SYNC_STATUS_FAILED
    now = _utc_now()
    api_key = _env_value(ENV_API_KEY)
    try:
        items = client.get_indexing_status(batch)
    except DifyKnowledgeError as error:
        return _handle_poll_failure(
            deliverable_id, '查询知识库索引状态失败：%s' % error.message, api_key)
    except Exception as error:  # 第三方异常：只记类名，不记消息体
        return _handle_poll_failure(
            deliverable_id, '查询知识库索引状态异常（%s）' % type(error).__name__, api_key)
    if not isinstance(items, list):
        items = []

    matched = None
    for item in items:
        if (isinstance(item, dict) and item.get('id') is not None
                and str(item.get('id')) == str(document_id)):
            matched = item
            break
    if (matched is None and len(items) == 1 and isinstance(items[0], dict)
            and items[0].get('id') in (None, '')):
        matched = items[0]

    if matched is None:
        # Dify 状态列表尚未包含该文档：保持索引中，下轮再查，不重建。
        def _wait(sync_dict, current_row):
            if sync_dict.get('status') != SYNC_STATUS_INDEXING:
                return None
            sync_dict.update(last_checked_at=now, updated_at=now, poll_failures=0,
                             last_poll_error=None)
            return sync_dict

        try:
            _mutate_sync(deliverable_id, _wait)
        except SyncStateConflict:
            return None
        return SYNC_STATUS_INDEXING

    indexing_status = str(matched.get('indexing_status') or '').strip().lower()
    if indexing_status == 'completed':
        def _done(sync_dict, current_row):
            if sync_dict.get('status') != SYNC_STATUS_INDEXING:
                return None
            sync_dict.update(status=SYNC_STATUS_SYNCED, indexing_status='completed',
                             synced_at=now, indexed_at=now, last_checked_at=now,
                             updated_at=now, error_code=None, last_error=None,
                             retryable=None, poll_failures=0, last_poll_error=None,
                             failed_at=None, next_retry_at=None)
            return sync_dict

        try:
            written = _mutate_sync(deliverable_id, _done)
        except SyncStateConflict:
            return None
        return SYNC_STATUS_SYNCED if written is not None else None

    if indexing_status == 'error':
        raw_error = matched.get('error')
        detail = sanitize_error(raw_error, api_key, limit=120) if raw_error else 'Dify 未返回具体原因'
        _record_failure(
            deliverable_id, 'INDEXING_ERROR',
            '知识库索引失败：%s；不会自动重建同一文档' % detail,
            retryable=False, expected_status=SYNC_STATUS_INDEXING,
            extra={'indexing_status': 'error', 'poll_failures': 0})
        return SYNC_STATUS_FAILED

    # waiting / parsing / cleaning / splitting / indexing 等中间状态：保持索引中。
    def _still(sync_dict, current_row):
        if sync_dict.get('status') != SYNC_STATUS_INDEXING:
            return None
        sync_dict.update(indexing_status=indexing_status or 'unknown',
                         last_checked_at=now, updated_at=now, poll_failures=0,
                         last_poll_error=None)
        return sync_dict

    try:
        _mutate_sync(deliverable_id, _still)
    except SyncStateConflict:
        return None
    return SYNC_STATUS_INDEXING


def _start_sync(deliverable_id, client=None):
    """处理 待同步：提取文本 → CAS 认领 同步中 → create-by-text → 记录结果。"""
    from web.extensions import db
    from web.report_models import ReportDeliverable

    db.session.expire_all()
    row = db.session.get(ReportDeliverable, deliverable_id)
    if row is None:
        return None
    log = _parse_log(row.generation_log)
    sync = log.get('dify_sync')
    if not isinstance(sync, dict) or sync.get('status') != SYNC_STATUS_PENDING:
        return None
    if row.deliverable_status != DELIVERABLE_ARCHIVED:
        return None

    if client is None:
        try:
            client = build_client_from_env()
        except SyncConfigError as error:
            _record_failure(deliverable_id, 'CONFIG_INCOMPLETE', str(error),
                            retryable=True, expected_status=SYNC_STATUS_PENDING)
            return SYNC_STATUS_FAILED

    # 1) 提取正文（Word 优先，不可用回退 PDF）；失败不调用 Dify。
    try:
        source = _extract_source(row)
    except _SourceUnavailable as error:
        _record_failure(deliverable_id, error.code, error.message,
                        retryable=True, expected_status=SYNC_STATUS_PENDING)
        return SYNC_STATUS_FAILED

    # 2) 组装提交文本（元数据头 + 正文）与确定性文档名。
    document_text = build_document_text(row, log, source)
    document_name = document_name_for(row)
    now = _utc_now()

    # 3) 原子认领 待同步 → 同步中；若已被其它 worker 认领/状态变化则跳过本次请求。
    def _claim(sync_dict, current_row):
        if sync_dict.get('status') != SYNC_STATUS_PENDING:
            return None
        if current_row.deliverable_status != DELIVERABLE_ARCHIVED:
            return None
        sync_dict.update({
            'status': SYNC_STATUS_SYNCING,
            'attempts': int(sync_dict.get('attempts') or 0) + 1,
            'syncing_started_at': now,
            'updated_at': now,
            'source_kind': source['kind'],
            'source_file': source['rel_path'],
            'source_file_hash': source['file_hash'],
            'text_length': len(source['text']),
            'document_name': document_name,
            'last_error': None,
            'error_code': None,
            'retryable': None,
            'failed_at': None,
            'next_retry_at': None,
            'create_outcome_unknown': None,
        })
        return sync_dict

    claimed = _mutate_sync(deliverable_id, _claim)
    if claimed is None:
        return None

    # 4) 调用 Dify create-by-text（此时状态已提交为 同步中）。
    try:
        created = client.create_document_by_text(document_name, document_text)
    except DifyKnowledgeError as error:
        _record_create_error(deliverable_id, error)
        return SYNC_STATUS_FAILED
    except Exception as error:
        # 结果未知（请求可能已送达 Dify）：不自动重试，记录脱敏错误。
        _record_failure(
            deliverable_id, 'DIFY_CREATE_OUTCOME_UNKNOWN',
            '提交知识库创建文档时发生异常（%s），创建结果未知；请先到 Dify 核对，人工重试可能产生重复文档'
            % type(error).__name__,
            retryable=False, expected_status=None,
            extra={'create_outcome_unknown': True})
        return SYNC_STATUS_FAILED

    document_id = created.get('document_id') if isinstance(created, dict) else None
    if not document_id:
        _record_failure(
            deliverable_id, 'DIFY_CREATE_OUTCOME_UNKNOWN',
            '知识库创建响应缺少文档标识，创建结果未知；请先到 Dify 核对，人工重试可能产生重复文档',
            retryable=False, expected_status=None,
            extra={'create_outcome_unknown': True})
        return SYNC_STATUS_FAILED

    document_id = str(document_id)
    raw_batch = created.get('batch')
    batch = None if raw_batch in (None, '') else str(raw_batch)
    raw_indexing = created.get('indexing_status')
    indexing_status = str(raw_indexing).strip().lower() if raw_indexing else ''
    now = _utc_now()

    if indexing_status == 'completed':
        result_status = SYNC_STATUS_SYNCED
        failure = None
    elif indexing_status == 'error':
        result_status = SYNC_STATUS_FAILED
        failure = ('INDEXING_ERROR', '知识库索引失败（Dify 创建响应返回 error）；不会自动重建同一文档')
    elif not batch:
        result_status = SYNC_STATUS_FAILED
        failure = ('DIFY_RESPONSE_INVALID',
                   '知识库已接收文档但未返回索引批次号，无法跟踪索引状态，需人工核查；不会自动重建同一文档')
    else:
        result_status = SYNC_STATUS_INDEXING
        failure = None

    def _after_create(sync_dict, current_row):
        # 不设 expected_status：创建结果（尤其 document_id）必须落库，避免后续重复创建。
        sync_dict.update({
            'document_id': document_id,
            'document_name': (created.get('document_name') if isinstance(created, dict) else None)
                             or document_name,
            'batch': batch,
            'indexing_status': indexing_status or None,
            'last_checked_at': now,
            'updated_at': now,
            'error_code': None,
            'last_error': None,
            'retryable': None,
            'failed_at': None,
            'next_retry_at': None,
            'create_outcome_unknown': None,
            'poll_failures': 0,
            'last_poll_error': None,
        })
        sync_dict.setdefault('synced_at', None)
        sync_dict['status'] = result_status
        if result_status == SYNC_STATUS_SYNCED:
            sync_dict['synced_at'] = now
            sync_dict['indexed_at'] = now
        elif failure is not None:
            sync_dict.update({
                'error_code': failure[0],
                'last_error': sanitize_error(failure[1], _env_value(ENV_API_KEY)),
                'retryable': False,
                'failed_at': now,
            })
        return sync_dict

    try:
        _mutate_sync(deliverable_id, _after_create)
    except SyncStateConflict:
        # 极少数并发冲突：已创建的 document_id 未能落库，记录告警（不含密钥/正文）。
        _logger.warning(
            '知识库同步：成果 %s 创建成功但状态写入冲突，document_id=%s 未能记录，需人工核对',
            deliverable_id, document_id)
        return None
    return result_status


def _process_one(deliverable_id, client=None):
    """处理单个成果的一次状态推进；返回处理后的同步状态或 None。"""
    from web.extensions import db
    from web.report_models import ReportDeliverable

    try:
        db.session.expire_all()
        deliverable = db.session.get(ReportDeliverable, deliverable_id)
        if deliverable is None:
            return None
        log = _parse_log(deliverable.generation_log)
        sync = log.get('dify_sync')
        if not isinstance(sync, dict):
            return None
        status = sync.get('status')
        if status not in (SYNC_STATUS_PENDING, SYNC_STATUS_INDEXING):
            return None
        if deliverable.deliverable_status != DELIVERABLE_ARCHIVED:
            _record_failure(
                deliverable_id, 'DELIVERABLE_NOT_ARCHIVED',
                '成果当前状态为“%s”，仅已归档成果可同步到知识库，已停止同步（不调用知识库）'
                % (deliverable.deliverable_status or '未知'),
                retryable=False, expected_status=status)
            return SYNC_STATUS_FAILED
        if status == SYNC_STATUS_INDEXING:
            return _poll_indexing(deliverable_id, client=client)
        return _start_sync(deliverable_id, client=client)
    except SyncStateConflict:
        _logger.info('知识库同步：成果 %s 状态并发更新，本轮跳过', deliverable_id)
        return None
    except Exception as error:
        db.session.rollback()
        _logger.warning('知识库同步：成果 %s 处理异常（%s）', deliverable_id, type(error).__name__)
        return None


def recover_stale_syncs():
    """把遗留的“同步中”恢复为“待同步”（worker 启动时调用）；返回恢复条数。

    说明：若进程在 create-by-text 已发出后、document_id 落库前崩溃，恢复后重试
    可能重复创建（Dify 无幂等键，Phase 1 不按名查重/不删除）。这是单实例 worker
    约定下的已知残余风险，生产环境应避免 worker 在同步中被强杀。
    """
    from web.extensions import db
    from web.report_models import ReportDeliverable

    db.session.expire_all()
    rows = ReportDeliverable.query.order_by(ReportDeliverable.id.asc()).all()
    recovered = 0
    now = _utc_now()
    for row in rows:
        try:
            log = _parse_log(row.generation_log)
            sync = log.get('dify_sync')
            if not isinstance(sync, dict) or sync.get('status') != SYNC_STATUS_SYNCING:
                continue

            def _recover(sync_dict, current_row):
                if sync_dict.get('status') != SYNC_STATUS_SYNCING:
                    return None
                sync_dict.update({
                    'status': SYNC_STATUS_PENDING,
                    'recovered_at': now,
                    'recovered_from': SYNC_STATUS_SYNCING,
                    'recovery_count': int(sync_dict.get('recovery_count') or 0) + 1,
                    'updated_at': now,
                })
                return sync_dict

            written = _mutate_sync(row.id, _recover)
            if written is not None:
                recovered += 1
        except SyncStateConflict:
            continue
        except Exception as error:
            db.session.rollback()
            _logger.warning('知识库同步：恢复成果 %s 中断状态失败（%s）',
                            getattr(row, 'id', None), type(error).__name__)
    return recovered


def process_pending_syncs(limit=None, client=None):
    """串行处理一批待同步/索引中的成果；返回本轮处理过的成果 id 列表。

    - 开关未开启：直接返回 []（不读取、不改写、不触达 Dify）；
    - 逐条串行，单条异常不影响其余；client 可注入（假客户端测试）；
    - 只处理 待同步/索引中；同步中 由在途请求持有，遗留由 recover_stale_syncs 恢复。
    """
    from web.extensions import db
    from web.report_models import ReportDeliverable

    if not is_sync_enabled():
        return []
    db.session.expire_all()
    rows = ReportDeliverable.query.order_by(ReportDeliverable.id.asc()).all()
    candidates = []
    for row in rows:
        sync = _parse_log(row.generation_log).get('dify_sync')
        if isinstance(sync, dict) and sync.get('status') in (
                SYNC_STATUS_PENDING, SYNC_STATUS_INDEXING):
            candidates.append(row.id)
    if limit is not None:
        try:
            candidates = candidates[:max(0, int(limit))]
        except (TypeError, ValueError):
            pass
    processed = []
    for deliverable_id in candidates:
        if not is_sync_enabled():
            break
        status = _process_one(deliverable_id, client=client)
        if status is not None:
            processed.append(deliverable_id)
    return processed

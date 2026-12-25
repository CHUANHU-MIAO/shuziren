"""C13 Phase 1：正式成果手动同步到 Dify 专用知识库（服务 + API + worker + 调度 + 假客户端）。

全部使用临时 SQLite、合成 Word 文件与假 Dify 客户端/假 urlopen：
不读取真实 .env（导入 web.config 时 env_loader 可能载入本机 .env，本文件在 setUp
中显式清空并覆盖全部 DIFY_DELIVERABLE_* 变量，tearDown 恢复），不连接 84/真实 Dify。
凭据为运行时随机值，源码不含凭据字面量，断言中不打印密钥。
"""

import datetime
import hashlib
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from types import SimpleNamespace
from unittest.mock import patch

from ai_task_worker import start_worker_schedulers, stop_worker_schedulers

CRED = {
    'password': 'C13-' + secrets.token_urlsafe(18),
    'secret_key': secrets.token_urlsafe(32),
    'service_token': 'svc-' + secrets.token_urlsafe(24),
}
# 运行时随机假 Key（形状不匹配 app-/dataset- 前缀，验证精确脱敏）
FAKE_KEY = 'unit-' + secrets.token_urlsafe(24)
DATASET_ID = 'dataset-c13-unit-test'

ENV_ENABLED = 'DIFY_DELIVERABLE_SYNC_ENABLED'
ENV_BASE_URL = 'DIFY_BASE_URL'
ENV_DATASET_ID = 'DIFY_DELIVERABLE_DATASET_ID'
ENV_API_KEY = 'DIFY_DELIVERABLE_DATASET_API_KEY'
ENV_POLL = 'DIFY_DELIVERABLE_SYNC_POLL_INTERVAL_SECONDS'
ENV_TIMEOUT = 'DIFY_DELIVERABLE_SYNC_TIMEOUT_SECONDS'
ENV_AUTO = 'DIFY_DELIVERABLE_AUTO_SYNC_ENABLED'
ALL_ENV_KEYS = (ENV_ENABLED, ENV_AUTO, ENV_BASE_URL, ENV_DATASET_ID, ENV_API_KEY,
                ENV_POLL, ENV_TIMEOUT)

BODY_TEXT = '本成果为合成测试文档，用于验证知识库同步的正文提取、来源元数据与幂等行为。'
WORD_FILE_TEXT = 'Word 正文：项目建设背景、需求分析与建设方案（合成测试内容，足够长度）。'


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        digest.update(handle.read())
    return digest.hexdigest()


def _write_docx(path, text):
    from docx import Document

    document = Document()
    for line in str(text).split('\n'):
        document.add_paragraph(line)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    document.save(path)


class FakeKnowledgeClient:
    """假 Dify 知识库客户端：记录调用并返回预设结果；可注入异常。"""

    def __init__(self, create_results=None, poll_results=None, default_create=None,
                 delete_results=None):
        self.create_results = list(create_results or [])
        self.poll_results = list(poll_results or [])
        self.delete_results = list(delete_results or [])
        self.default_create = default_create or {
            'document_id': 'doc-1', 'batch': 'batch-1', 'indexing_status': 'completed',
        }
        self.create_calls = []
        self.poll_calls = []
        self.delete_calls = []
        self._seq = 0

    def create_document_by_text(self, name, text):
        self.create_calls.append({'name': name, 'text': text})
        if not self.create_results:
            self._seq += 1
            result = dict(self.default_create)
            result.setdefault('document_name', name)
            if result.get('document_id') == 'doc-auto':
                result['document_id'] = 'doc-%d' % self._seq
            return result
        result = self.create_results.pop(0)
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            return result(name, text)
        return result

    def get_indexing_status(self, batch):
        self.poll_calls.append(batch)
        if not self.poll_results:
            return []
        result = self.poll_results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def delete_document(self, dataset_id, document_id):
        self.delete_calls.append({'dataset_id': dataset_id, 'document_id': document_id})
        if not self.delete_results:
            return {'removed': True, 'already_absent': False}
        result = self.delete_results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def _indexing_create(doc_id='doc-1', batch='batch-1'):
    return {'document_id': doc_id, 'batch': batch, 'indexing_status': 'indexing',
            'document_name': 'fake'}


def _completed_doc(doc_id='doc-1'):
    return {'id': doc_id, 'indexing_status': 'completed', 'error': None}


class DeliverableKnowledgeTestBase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._env_backup_class = {key: os.environ.pop(key, None) for key in ALL_ENV_KEYS}
        from web.config import Config

        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-c13-knowledge-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'FOLLOWUP_SCHEDULER_ENABLED',
            'AI_TASK_POLL_INTERVAL_SECONDS', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        db_path = os.path.join(cls._tempdir.name, 'stage7_knowledge.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + db_path
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = CRED['password']
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.FOLLOWUP_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = CRED['service_token']

        from web.app import create_app
        from web.extensions import db
        from web.models import Project, User

        cls.app = create_app()
        cls.app.config.update(
            TESTING=True,
            AI_TASK_SCHEDULER_ENABLED=False,
            FOLLOWUP_SCHEDULER_ENABLED=False,
            AI_TASK_POLL_INTERVAL_SECONDS=0.25,
            FOLLOWUP_SCHEDULER_INTERVAL_SECONDS=2.0,
        )
        cls.client = cls.app.test_client()
        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            users = {}
            for key, username, role in (
                ('admin', 'c13p1-admin', 'admin'),
                ('owner', 'c13p1-owner', 'engineer'),
                ('other', 'c13p1-other', 'engineer'),
                ('visitor', 'c13p1-visitor', 'visitor'),
            ):
                user = User(username=username, role=role, last_active_time=now)
                user.set_password(CRED['password'])
                db.session.add(user)
                db.session.flush()
                users[key] = user
            project = Project(name='C13知识库同步测试项目', user_id=users['owner'].id, is_valid=1)
            db.session.add(project)
            db.session.flush()
            users['visitor'].visitor_projects_rel.append(project)
            db.session.commit()
            cls.user_ids = {key: user.id for key, user in users.items()}
            cls.project_id = project.id
            cls.project_name = project.name

    @classmethod
    def tearDownClass(cls):
        from web.config import Config
        from web.extensions import db

        with cls.app.app_context():
            db.session.remove()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()
        for key, value in cls._env_backup_class.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        from web.ai_models import AiTask
        from web.extensions import db
        from web.report_models import Report, ReportDeliverable

        with self.app.app_context():
            for model in (ReportDeliverable, Report, AiTask):
                model.query.delete()
            db.session.commit()
        self._env_saved = {key: os.environ.get(key) for key in ALL_ENV_KEYS}
        for key in ALL_ENV_KEYS:
            os.environ.pop(key, None)
        self._login('c13p1-admin')

    def tearDown(self):
        for key, value in self._env_saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # ---- 环境/登录/数据准备辅助 ----

    def _enable_env(self, **overrides):
        values = {
            ENV_ENABLED: '1',
            ENV_BASE_URL: 'http://dify.unit.invalid/v1',
            ENV_DATASET_ID: DATASET_ID,
            ENV_API_KEY: FAKE_KEY,
            ENV_POLL: '0.1',
            ENV_TIMEOUT: '5',
        }
        values.update(overrides)
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _enable_auto_env(self, **overrides):
        """开启 Phase 2 自动生命周期：sync + auto 均为 '1'。"""
        self._enable_env(**overrides)
        os.environ[ENV_AUTO] = '1'

    def _disable_env(self):
        os.environ[ENV_ENABLED] = '0'

    def _login(self, username):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={
            'username': username, 'password': CRED['password']})
        self.assertIn(resp.status_code, (200, 302))

    def _new_report(self, label='C13测试报告', status='已完成'):
        from web.extensions import db
        from web.report_models import Report

        with self.app.app_context():
            report = Report(project_id=self.project_id, report_name=label, report_status=status)
            db.session.add(report)
            db.session.commit()
            return report.id

    def _new_deliverable(self, report_id=None, status='已归档', word_text=WORD_FILE_TEXT,
                         make_word=True, make_pdf=False, code='正式版 V1.0', log_extra=None):
        """直接落一条正式成果（合成 docx 文件），返回含 id/路径/hash 的命名空间。"""
        from web.config import Config
        from web.extensions import db
        from web.report_models import ReportDeliverable

        if report_id is None:
            report_id = self._new_report('C13测试报告-%s' % secrets.token_hex(3))
        storage = os.path.join(Config.BASEDIR, 'instance', 'deliverables')
        folder = os.path.join(storage, str(report_id))
        os.makedirs(folder, exist_ok=True)
        token = secrets.token_hex(4)
        word_rel = None
        word_abs = None
        if make_word:
            filename = 'c13-word-%s.docx' % token
            word_abs = os.path.join(folder, filename)
            _write_docx(word_abs, word_text)
            word_rel = '%s/%s' % (report_id, filename)
        pdf_rel = None
        pdf_abs = None
        if make_pdf:
            filename = 'c13-pdf-%s.pdf' % token
            pdf_abs = os.path.join(folder, filename)
            with open(pdf_abs, 'wb') as handle:
                handle.write(('%%PDF-1.4\n%s synthetic pdf bytes\n' % token).encode('ascii'))
            pdf_rel = '%s/%s' % (report_id, filename)
        log = {
            'report_version': 'R1',
            'template_version': '304号-2023',
            'checks': {'unreviewed': 0, 'missing_source_refs': 0, 'leaf_section_count': 3},
            'section_versions': [{'section_id': 1, 'version_id': 10}],
            'generated_at': '2026-12-24T07:00:00Z',
            'archived_at': '2026-12-24T08:00:00Z',
            'archived_by': self.user_ids['owner'],
            'word_file': word_rel,
        }
        if log_extra:
            log.update(log_extra)
        with self.app.app_context():
            row = ReportDeliverable(
                report_id=report_id,
                project_id=self.project_id,
                deliverable_code=code,
                word_path=word_rel,
                pdf_path=pdf_rel,
                file_size=os.path.getsize(word_abs) if word_abs else None,
                generation_log=json.dumps(log, ensure_ascii=False),
                deliverable_status=status,
                generated_by=self.user_ids['owner'],
            )
            db.session.add(row)
            db.session.commit()
            return SimpleNamespace(
                id=row.id, report_id=report_id, word_rel=word_rel, word_abs=word_abs,
                pdf_rel=pdf_rel, pdf_abs=pdf_abs, code=code,
                word_hash=_sha256_file(word_abs) if word_abs else None,
                pdf_hash=_sha256_file(pdf_abs) if pdf_abs else None,
            )

    def _sync(self, report_id, deliverable_id):
        return self.client.post('/api/ai/reports/%d/deliverables/%d/knowledge/sync'
                                % (report_id, deliverable_id))

    def _archive(self, report_id, deliverable_id):
        return self.client.patch('/api/ai/reports/%d/deliverables/%d/archive'
                                 % (report_id, deliverable_id))

    def _void(self, report_id, deliverable_id, note=None):
        return self.client.post('/api/ai/reports/%d/deliverables/%d/void'
                                % (report_id, deliverable_id),
                                json={'note': note} if note else {})

    def _remove_retry(self, report_id, deliverable_id):
        return self.client.post(
            '/api/ai/reports/%d/deliverables/%d/knowledge/remove-retry'
            % (report_id, deliverable_id))

    def _snapshot(self, deliverable_id):
        from web.extensions import db
        from web.report_models import Report, ReportDeliverable

        with self.app.app_context():
            db.session.expire_all()
            row = db.session.get(ReportDeliverable, deliverable_id)
            log = json.loads(row.generation_log or '{}')
            report = db.session.get(Report, row.report_id)
            return {
                'status': row.deliverable_status, 'word_path': row.word_path,
                'pdf_path': row.pdf_path, 'raw': row.generation_log, 'log': log,
                'sync': log.get('dify_sync'), 'report_status': report.report_status,
                'file_size': row.file_size,
            }

    def _set_sync(self, deliverable_id, sync):
        from web.extensions import db
        from web.report_models import ReportDeliverable

        with self.app.app_context():
            row = db.session.get(ReportDeliverable, deliverable_id)
            log = json.loads(row.generation_log or '{}')
            log['dify_sync'] = sync
            row.generation_log = json.dumps(log, ensure_ascii=False)
            db.session.commit()

    def _set_status(self, deliverable_id, status):
        from web.extensions import db
        from web.report_models import ReportDeliverable

        with self.app.app_context():
            row = db.session.get(ReportDeliverable, deliverable_id)
            row.deliverable_status = status
            db.session.commit()

    def _run_worker(self, client=None, limit=None):
        from web.services import deliverable_knowledge_service as service

        with self.app.app_context():
            return service.process_pending_syncs(client=client, limit=limit)

    def _recover(self):
        from web.services import deliverable_knowledge_service as service

        with self.app.app_context():
            return service.recover_stale_syncs()


class DeliverableKnowledgeQueueApiTest(DeliverableKnowledgeTestBase):
    """开关/配置/权限/状态校验/幂等/公开字段。"""

    def test_disabled_switch_rejects_queue_and_worker_without_external_calls(self):
        item = self._new_deliverable()
        self._disable_env()
        with patch('web.services.deliverable_knowledge_service.build_client_from_env',
                   side_effect=AssertionError('开关关闭时不得构建外部客户端')) as builder:
            resp = self._sync(item.report_id, item.id)
            self.assertEqual(resp.status_code, 503)
            self.assertIn('未开启', resp.get_json()['error'])
            # 非严格 '1'（如 true）同样视为关闭
            os.environ[ENV_ENABLED] = 'true'
            self.assertEqual(self._sync(item.report_id, item.id).status_code, 503)
            # worker 直接调用：不读取/不改写/不触达 Dify
            self.assertEqual(self._run_worker(), [])
            builder.assert_not_called()
        snap = self._snapshot(item.id)
        self.assertIsNone(snap['sync'])
        self.assertEqual(snap['status'], '已归档')

    def test_missing_config_returns_503_without_leaking_secret(self):
        item = self._new_deliverable()
        # 缺 dataset：含 Key 的环境仍不得把 Key 写进响应/DB
        self._enable_env(**{ENV_DATASET_ID: None})
        resp = self._sync(item.report_id, item.id)
        self.assertEqual(resp.status_code, 503)
        body = resp.get_data(as_text=True)
        self.assertIn(ENV_DATASET_ID, body)
        self.assertNotIn(FAKE_KEY, body)
        self.assertIsNone(self._snapshot(item.id)['sync'])
        # 缺 Key
        self._enable_env(**{ENV_API_KEY: None})
        resp = self._sync(item.report_id, item.id)
        self.assertEqual(resp.status_code, 503)
        self.assertIn(ENV_API_KEY, resp.get_data(as_text=True))
        self.assertIsNone(self._snapshot(item.id)['sync'])
        # 缺基础地址
        self._enable_env(**{ENV_BASE_URL: None})
        resp = self._sync(item.report_id, item.id)
        self.assertEqual(resp.status_code, 503)
        self.assertIn(ENV_BASE_URL, resp.get_data(as_text=True))
        self.assertIsNone(self._snapshot(item.id)['sync'])

    def test_only_admin_can_trigger_sync(self):
        item = self._new_deliverable()
        self._enable_env()
        for username in ('c13p1-owner', 'c13p1-other', 'c13p1-visitor'):
            self._login(username)
            resp = self._sync(item.report_id, item.id)
            self.assertEqual(resp.status_code, 403, username)
            self.assertIn('仅管理员', resp.get_json()['error'])
            self.assertIsNone(self._snapshot(item.id)['sync'])
        # 非管理员仍可查看成果列表与公开 dify_sync 字段（此时为 None）
        resp = self.client.get('/api/ai/reports/%d/deliverables' % item.report_id)
        self.assertEqual(resp.status_code, 200)
        row = resp.get_json()['data'][0]
        self.assertIn('dify_sync', row)
        self.assertIsNone(row['dify_sync'])

    def test_admin_rejects_generated_and_voided_deliverables(self):
        self._enable_env()
        generated = self._new_deliverable(status='已生成')
        voided = self._new_deliverable(status='已废止')
        for item, label in ((generated, '已生成'), (voided, '已废止')):
            resp = self._sync(item.report_id, item.id)
            self.assertEqual(resp.status_code, 409, label)
            self.assertIn('仅已归档', resp.get_json()['error'])
            snap = self._snapshot(item.id)
            self.assertIsNone(snap['sync'])
            self.assertEqual(snap['status'], label)
        self.assertEqual(self._run_worker(FakeKnowledgeClient()), [])

    def test_admin_queue_archived_preserves_state_and_is_idempotent(self):
        from web.ai_models import AiTask

        item = self._new_deliverable(log_extra={'void': None})
        self._enable_env()
        with self.app.app_context():
            tasks_before = AiTask.query.count()
        resp = self._sync(item.report_id, item.id)
        self.assertEqual(resp.status_code, 202)
        body = resp.get_json()
        self.assertTrue(body['success'])
        self.assertTrue(body['queued'])
        self.assertEqual(body['data']['dify_sync']['status'], '待同步')
        self.assertNotIn(FAKE_KEY, resp.get_data(as_text=True))
        snap = self._snapshot(item.id)
        sync = snap['sync']
        self.assertEqual(sync['status'], '待同步')
        self.assertEqual(sync['source_kind'], 'word')
        self.assertEqual(sync['source_file'], item.word_rel)
        self.assertEqual(sync['source_file_hash'], item.word_hash)
        self.assertEqual(sync['requested_by'], self.user_ids['admin'])
        self.assertEqual(sync['attempts'], 0)
        self.assertNotIn(FAKE_KEY, snap['raw'])
        # 原有 generation_log 键全部保留
        self.assertEqual(snap['log']['checks'], {
            'unreviewed': 0, 'missing_source_refs': 0, 'leaf_section_count': 3})
        self.assertEqual(snap['log']['archived_at'], '2026-12-24T08:00:00Z')
        self.assertEqual(snap['log']['report_version'], 'R1')
        self.assertEqual(snap['log']['section_versions'], [{'section_id': 1, 'version_id': 10}])
        self.assertIn('void', snap['log'])
        # 成果/报告其它字段不变、不产生 AiTask
        self.assertEqual(snap['status'], '已归档')
        self.assertEqual(snap['word_path'], item.word_rel)
        self.assertEqual(snap['pdf_path'], None)
        self.assertEqual(snap['report_status'], '已完成')
        with self.app.app_context():
            self.assertEqual(AiTask.query.count(), tasks_before)
        # 再次入队：幂等 200，不重写记录
        raw_before = snap['raw']
        resp2 = self._sync(item.report_id, item.id)
        self.assertEqual(resp2.status_code, 200)
        self.assertFalse(resp2.get_json()['queued'])
        self.assertEqual(resp2.get_json()['data']['dify_sync']['status'], '待同步')
        self.assertEqual(self._snapshot(item.id)['raw'], raw_before)
        # 非管理员查看成果列表可见公开状态、且不含密钥
        self._login('c13p1-owner')
        listing = self.client.get('/api/ai/reports/%d/deliverables' % item.report_id)
        self.assertEqual(listing.status_code, 200)
        row = listing.get_json()['data'][0]
        self.assertEqual(row['dify_sync']['status'], '待同步')
        self.assertNotIn(FAKE_KEY, listing.get_data(as_text=True))

    def test_unknown_or_foreign_deliverable_returns_404(self):
        self._enable_env()
        first = self._new_deliverable()
        second = self._new_deliverable()
        resp = self._sync(first.report_id, second.id)
        self.assertEqual(resp.status_code, 404)
        resp = self._sync(first.report_id, 999999)
        self.assertEqual(resp.status_code, 404)
        self.assertIsNone(self._snapshot(second.id)['sync'])

    def test_queue_missing_source_file_fails_with_409(self):
        item = self._new_deliverable()
        os.remove(item.word_abs)
        self._enable_env()
        resp = self._sync(item.report_id, item.id)
        self.assertEqual(resp.status_code, 409)
        snap = self._snapshot(item.id)
        self.assertEqual(snap['sync']['status'], '失败')
        self.assertEqual(snap['sync']['error_code'], 'SOURCE_FILE_MISSING')
        self.assertTrue(snap['sync']['retryable'])
        self.assertEqual(self._run_worker(FakeKnowledgeClient()), [])


class DeliverableKnowledgeWorkerTest(DeliverableKnowledgeTestBase):
    """worker：文本提取、回退、create/轮询、失败、恢复、幂等与 hash 校验。"""

    def test_worker_syncs_word_with_metadata_header_and_records_state(self):
        from web.ai_models import AiTask
        from web.extensions import db
        from web.report_models import Report

        item = self._new_deliverable()
        self._enable_env()
        self.assertEqual(self._sync(item.report_id, item.id).status_code, 202)
        fake = FakeKnowledgeClient()
        processed = self._run_worker(fake)
        self.assertEqual(processed, [item.id])
        self.assertEqual(len(fake.create_calls), 1)
        call = fake.create_calls[0]
        self.assertEqual(call['name'], 'P%d-R%d-D%d-正式版 V1.0'
                         % (self.project_id, item.report_id, item.id))
        text = call['text']
        # 来源元数据头：项目/报告/成果编号与 id/归档时间/源文件 hash/类型
        self.assertIn('【来源元数据】', text)
        self.assertIn(self.project_name, text)
        self.assertIn('project_id=%d' % self.project_id, text)
        self.assertIn('report_id=%d' % item.report_id, text)
        self.assertIn('deliverable_id=%d' % item.id, text)
        self.assertIn('正式版 V1.0', text)
        self.assertIn('归档时间：2026-12-24T08:00:00Z', text)
        self.assertIn('SHA-256：%s' % item.word_hash, text)
        self.assertIn('类型：Word', text)
        self.assertIn(os.path.basename(item.word_rel), text)
        # 真实 python-docx 生成、document_parser 提取的正文
        self.assertIn('Word 正文：项目建设背景', text)
        self.assertTrue(text.rstrip().endswith('（合成测试内容，足够长度）。'))

        snap = self._snapshot(item.id)
        sync = snap['sync']
        self.assertEqual(sync['status'], '已同步')
        self.assertEqual(sync['document_id'], 'doc-1')
        self.assertEqual(sync['batch'], 'batch-1')
        self.assertEqual(sync['indexing_status'], 'completed')
        self.assertEqual(sync['document_name'], call['name'])
        self.assertEqual(sync['source_kind'], 'word')
        self.assertEqual(sync['source_file'], item.word_rel)
        self.assertEqual(sync['source_file_hash'], item.word_hash)
        self.assertEqual(sync['attempts'], 1)
        self.assertIsNotNone(sync['synced_at'])
        self.assertIsNone(sync['last_error'])
        self.assertNotIn(FAKE_KEY, snap['raw'])
        # 其它键保留、业务状态不变、无 AiTask
        self.assertEqual(snap['log']['checks']['leaf_section_count'], 3)
        self.assertEqual(snap['status'], '已归档')
        self.assertEqual(snap['word_path'], item.word_rel)
        self.assertEqual(snap['report_status'], '已完成')
        with self.app.app_context():
            db.session.expire_all()
            self.assertEqual(AiTask.query.count(), 0)
            self.assertEqual(db.session.get(Report, item.report_id).report_status, '已完成')

    def test_worker_indexing_then_polls_until_completed_without_recreate(self):
        item = self._new_deliverable()
        self._enable_env()
        self.assertEqual(self._sync(item.report_id, item.id).status_code, 202)
        fake = FakeKnowledgeClient(
            create_results=[_indexing_create()],
            poll_results=[
                [{'id': 'doc-1', 'indexing_status': 'waiting'}],
                [{'id': 'doc-1', 'indexing_status': 'parsing'}],
                [{'id': 'doc-1', 'indexing_status': 'splitting'}],
                [{'id': 'doc-1', 'indexing_status': 'indexing'}],
                [{'id': 'other-doc', 'indexing_status': 'completed'}],
                [_completed_doc()],
            ],
        )
        self.assertEqual(self._run_worker(fake), [item.id])
        sync = self._snapshot(item.id)['sync']
        self.assertEqual(sync['status'], '索引中')
        self.assertEqual(sync['document_id'], 'doc-1')
        self.assertEqual(sync['batch'], 'batch-1')
        self.assertEqual(sync['indexing_status'], 'indexing')
        self.assertEqual(sync['source_file_hash'], item.word_hash)
        self.assertIsNone(sync['synced_at'])
        self.assertEqual(len(fake.create_calls), 1)

        for expected, poll_count in (('waiting', 1), ('parsing', 2),
                                     ('splitting', 3), ('indexing', 4)):
            self.assertEqual(self._run_worker(fake), [item.id])
            sync = self._snapshot(item.id)['sync']
            self.assertEqual(sync['status'], '索引中')
            self.assertEqual(sync['indexing_status'], expected)
            self.assertEqual(len(fake.create_calls), 1)
            self.assertEqual(len(fake.poll_calls), poll_count)
        # 状态列表只有别的文档：保持索引中，不改用别的文档状态
        self.assertEqual(self._run_worker(fake), [item.id])
        sync = self._snapshot(item.id)['sync']
        self.assertEqual(sync['status'], '索引中')
        self.assertEqual(sync['indexing_status'], 'indexing')
        self.assertEqual(len(fake.poll_calls), 5)
        self.assertEqual(fake.poll_calls, ['batch-1'] * 5)
        self.assertEqual(self._run_worker(fake), [item.id])
        sync = self._snapshot(item.id)['sync']
        self.assertEqual(sync['status'], '已同步')
        self.assertEqual(sync['indexing_status'], 'completed')
        self.assertIsNotNone(sync['synced_at'])
        self.assertIsNone(sync['last_error'])
        self.assertEqual(len(fake.create_calls), 1)
        # 已同步后再次 worker 处理：no-op，不再调用任何 Dify 接口
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(len(fake.create_calls), 1)
        self.assertEqual(len(fake.poll_calls), 6)

    def test_indexing_error_marks_failed_keeps_document_and_never_recreates(self):
        item = self._new_deliverable()
        self._enable_env()
        self._sync(item.report_id, item.id)
        fake = FakeKnowledgeClient(
            create_results=[_indexing_create()],
            poll_results=[
                [{'id': 'doc-1', 'indexing_status': 'error',
                  'error': 'embedding failed; Authorization: Bearer %s' % FAKE_KEY}],
                [{'id': 'doc-1', 'indexing_status': 'error', 'error': 'still error'}],
            ],
        )
        self._run_worker(fake)
        self.assertEqual(self._run_worker(fake), [item.id])
        snap = self._snapshot(item.id)
        sync = snap['sync']
        self.assertEqual(sync['status'], '失败')
        self.assertEqual(sync['error_code'], 'INDEXING_ERROR')
        self.assertFalse(sync['retryable'])
        self.assertIn('知识库索引失败', sync['last_error'])
        self.assertNotIn(FAKE_KEY, sync['last_error'])
        self.assertNotIn(FAKE_KEY, snap['raw'])
        self.assertEqual(sync['document_id'], 'doc-1')
        self.assertEqual(sync['batch'], 'batch-1')
        self.assertEqual(sync['attempts'], 1)
        # 失败后 worker 不自动重建/不自动重试
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(len(fake.create_calls), 1)
        # 管理员手动重试：只续查同一 batch，绝不重新 create
        resp = self._sync(item.report_id, item.id)
        self.assertEqual(resp.status_code, 202)
        self.assertTrue(resp.get_json()['queued'])
        self.assertEqual(self._snapshot(item.id)['sync']['status'], '索引中')
        self.assertEqual(self._run_worker(fake), [item.id])
        self.assertEqual(len(fake.create_calls), 1)
        self.assertEqual(fake.poll_calls, ['batch-1', 'batch-1'])
        self.assertEqual(self._snapshot(item.id)['sync']['error_code'], 'INDEXING_ERROR')
        self.assertEqual(self._snapshot(item.id)['sync']['document_id'], 'doc-1')

    def test_word_missing_or_unusable_falls_back_to_pdf(self):
        from web.services import document_parser

        # (a) Word 文件缺失 → 只解析 PDF
        no_word = self._new_deliverable(make_word=False, make_pdf=True, word_text=None)
        calls = []

        def fake_parse(path, original_filename=None):
            calls.append(os.path.basename(path))
            if path.endswith('.pdf'):
                return {'parser_type': 'pdf', 'text': 'PDF 回退正文：' + BODY_TEXT, 'chunks': []}
            raise document_parser.DocumentParseError('不应解析缺失的 Word')

        self._enable_env()
        with patch.object(document_parser, 'parse_file', side_effect=fake_parse):
            self.assertEqual(self._sync(no_word.report_id, no_word.id).status_code, 202)
            self.assertEqual(self._snapshot(no_word.id)['sync']['source_kind'], 'pdf')
            fake = FakeKnowledgeClient()
            self.assertEqual(self._run_worker(fake), [no_word.id])
        self.assertEqual(calls, [os.path.basename(no_word.pdf_abs)])
        self.assertEqual(len(fake.create_calls), 1)
        self.assertIn('PDF 回退正文：' + BODY_TEXT, fake.create_calls[0]['text'])
        self.assertIn('类型：PDF', fake.create_calls[0]['text'])
        sync = self._snapshot(no_word.id)['sync']
        self.assertEqual(sync['status'], '已同步')
        self.assertEqual(sync['source_kind'], 'pdf')
        self.assertEqual(sync['source_file'], no_word.pdf_rel)
        self.assertEqual(sync['source_file_hash'], no_word.pdf_hash)

        # (b) Word 存在但解析失败 → 回退 PDF
        both = self._new_deliverable(make_word=True, make_pdf=True)
        calls.clear()

        def fake_parse_2(path, original_filename=None):
            calls.append(os.path.basename(path))
            if path.endswith('.docx'):
                raise document_parser.DocumentParseError('合成损坏 docx')
            return {'parser_type': 'pdf', 'text': 'PDF 备用正文，内容长度足够用于同步测试。', 'chunks': []}

        fake2 = FakeKnowledgeClient()
        with patch.object(document_parser, 'parse_file', side_effect=fake_parse_2):
            self._sync(both.report_id, both.id)
            self._run_worker(fake2)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].endswith('.docx'))
        self.assertTrue(calls[1].endswith('.pdf'))
        self.assertIn('PDF 备用正文', fake2.create_calls[0]['text'])
        sync2 = self._snapshot(both.id)['sync']
        self.assertEqual(sync2['status'], '已同步')
        self.assertEqual(sync2['source_kind'], 'pdf')
        self.assertEqual(sync2['source_file_hash'], both.pdf_hash)

    def test_empty_or_too_short_text_fails_without_calling_dify(self):
        self._enable_env()
        for text, label in (('', '空文本'), ('太短了', '过短文本')):
            item = self._new_deliverable(word_text=text or ' ')
            fake = FakeKnowledgeClient()
            resp = self._sync(item.report_id, item.id)
            self.assertEqual(resp.status_code, 202, '%s 应先入队，由 worker 判定' % label)
            self.assertEqual(self._run_worker(fake), [item.id])
            self.assertEqual(fake.create_calls, [], '%s 不得调用 Dify' % label)
            snap = self._snapshot(item.id)
            sync = snap['sync']
            self.assertEqual(sync['status'], '失败')
            self.assertEqual(sync['error_code'], 'EMPTY_TEXT')
            self.assertIn('为空或过短', sync['last_error'])
            self.assertTrue(sync['retryable'])
            self.assertIsNone(sync['document_id'])
            self.assertIsNone(sync['next_retry_at'])
            self.assertNotIn('太短了', sync['last_error'])
            self.assertEqual(snap['status'], '已归档')

    def test_file_deleted_after_queue_fails_cleanly(self):
        item = self._new_deliverable()
        self._enable_env()
        self.assertEqual(self._sync(item.report_id, item.id).status_code, 202)
        os.remove(item.word_abs)
        fake = FakeKnowledgeClient()
        self.assertEqual(self._run_worker(fake), [item.id])
        self.assertEqual(fake.create_calls, [])
        sync = self._snapshot(item.id)['sync']
        self.assertEqual(sync['status'], '失败')
        self.assertEqual(sync['error_code'], 'SOURCE_FILE_MISSING')
        self.assertTrue(sync['retryable'])
        self.assertEqual(sync['attempts'], 0)

    def test_create_failures_are_sanitized_bounded_and_not_auto_retried(self):
        from web.services.dify_knowledge_client import DifyKnowledgeError

        self._enable_env()
        # 5xx/超时：创建结果未知
        item = self._new_deliverable()
        self._sync(item.report_id, item.id)
        fake = FakeKnowledgeClient(create_results=[DifyKnowledgeError(
            'Dify 知识库创建请求失败（HTTP 504）；泄漏串 %s' % FAKE_KEY,
            code='DIFY_CREATE_OUTCOME_UNKNOWN', http_status=504,
            outcome_unknown=True, retryable=False)])
        self.assertEqual(self._run_worker(fake), [item.id])
        snap = self._snapshot(item.id)
        sync = snap['sync']
        self.assertEqual(sync['status'], '失败')
        self.assertEqual(sync['error_code'], 'DIFY_CREATE_OUTCOME_UNKNOWN')
        self.assertFalse(sync['retryable'])
        self.assertTrue(sync['create_outcome_unknown'])
        self.assertEqual(sync['http_status'], 504)
        self.assertEqual(sync['attempts'], 1)
        self.assertIsNone(sync['next_retry_at'])
        self.assertLessEqual(len(sync['last_error']), 300)
        self.assertIn('HTTP 504', sync['last_error'])
        self.assertNotIn(FAKE_KEY, sync['last_error'])
        self.assertNotIn(FAKE_KEY, snap['raw'])
        # 不会自动重试：再次 worker 处理为空，不再调用 create
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(len(fake.create_calls), 1)

        # 4xx：Dify 明确拒绝，可安全人工重试
        item2 = self._new_deliverable()
        self._sync(item2.report_id, item2.id)
        fake2 = FakeKnowledgeClient(create_results=[DifyKnowledgeError(
            'Dify 拒绝了知识库创建请求（HTTP 400）', code='DIFY_REQUEST_REJECTED',
            http_status=400, outcome_unknown=False, retryable=True)])
        self._run_worker(fake2)
        sync2 = self._snapshot(item2.id)['sync']
        self.assertEqual(sync2['status'], '失败')
        self.assertEqual(sync2['error_code'], 'DIFY_REQUEST_REJECTED')
        self.assertTrue(sync2['retryable'])
        self.assertIsNone(sync2['next_retry_at'])
        self.assertEqual(self._run_worker(fake2), [])
        self.assertEqual(len(fake2.create_calls), 1)
        # 管理员手动重试 → 待同步 → worker 重新提交（4xx 未创建文档）
        resp = self._sync(item2.report_id, item2.id)
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(self._snapshot(item2.id)['sync']['status'], '待同步')
        self.assertEqual(self._run_worker(fake2), [item2.id])
        self.assertEqual(len(fake2.create_calls), 2)
        self.assertEqual(self._snapshot(item2.id)['sync']['status'], '已同步')
        self.assertEqual(self._snapshot(item2.id)['sync']['attempts'], 2)

    def test_unexpected_client_exception_is_sanitized_and_not_retried(self):
        item = self._new_deliverable()
        self._enable_env()
        self._sync(item.report_id, item.id)
        fake = FakeKnowledgeClient(create_results=[RuntimeError('boom ' + FAKE_KEY)])
        self.assertEqual(self._run_worker(fake), [item.id])
        snap = self._snapshot(item.id)
        sync = snap['sync']
        self.assertEqual(sync['status'], '失败')
        self.assertEqual(sync['error_code'], 'DIFY_CREATE_OUTCOME_UNKNOWN')
        self.assertFalse(sync['retryable'])
        self.assertTrue(sync['create_outcome_unknown'])
        self.assertIn('RuntimeError', sync['last_error'])
        self.assertNotIn(FAKE_KEY, sync['last_error'])
        self.assertNotIn('boom', snap['raw'])
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(len(fake.create_calls), 1)

    def test_voided_or_generated_pending_records_are_not_processed(self):
        self._enable_env()
        archived = self._new_deliverable()
        voided = self._new_deliverable(status='已废止')
        generated = self._new_deliverable(status='已生成')
        # 入队时必须已归档；入队后状态被业务改为已废止（或异常回退为已生成）→ worker 停止同步
        for item in (voided, generated):
            self._set_status(item.id, '已归档')
        for item in (archived, voided, generated):
            self.assertEqual(self._sync(item.report_id, item.id).status_code, 202)
        self._set_status(voided.id, '已废止')
        self._set_status(generated.id, '已生成')
        fake = FakeKnowledgeClient()
        processed = self._run_worker(fake)
        # 三条记录都被本轮处理（后两条仅记失败，不调用 Dify）
        self.assertEqual(processed, [archived.id, voided.id, generated.id])
        self.assertEqual(len(fake.create_calls), 1)
        for item, status in ((voided, '已废止'), (generated, '已生成')):
            snap = self._snapshot(item.id)
            sync = snap['sync']
            self.assertEqual(sync['status'], '失败')
            self.assertEqual(sync['error_code'], 'DELIVERABLE_NOT_ARCHIVED')
            self.assertFalse(sync['retryable'])
            self.assertIsNone(sync['document_id'])
            self.assertEqual(snap['status'], status)
        self.assertEqual(self._snapshot(archived.id)['sync']['status'], '已同步')

    def test_recover_stale_syncing_to_pending_only(self):
        self._enable_env()
        stale = self._new_deliverable()
        pending = self._new_deliverable()
        indexing = self._new_deliverable()
        synced = self._new_deliverable()
        failed = self._new_deliverable()
        self._set_sync(stale.id, {'status': '同步中', 'attempts': 1, 'source_file_hash': stale.word_hash,
                                  'source_kind': 'word', 'source_file': stale.word_rel})
        self._set_sync(pending.id, {'status': '待同步', 'attempts': 0})
        self._set_sync(indexing.id, {'status': '索引中', 'document_id': 'doc-i', 'batch': 'batch-i'})
        self._set_sync(synced.id, {'status': '已同步', 'document_id': 'doc-s', 'batch': 'batch-s'})
        self._set_sync(failed.id, {'status': '失败', 'error_code': 'X', 'last_error': '失败'})
        # 未 recover 前 worker 不会抢在途的“同步中”
        self.assertEqual(self._run_worker(FakeKnowledgeClient()), [pending.id, indexing.id])
        self.assertEqual(self._snapshot(stale.id)['sync']['status'], '同步中')
        # 记录 worker 后的原文：recover 只应改动“同步中”那一条
        before = {item.id: self._snapshot(item.id)['raw']
                  for item in (pending, indexing, synced, failed)}
        # 恢复：仅“同步中” → “待同步”，其它记录原文不变
        self.assertEqual(self._recover(), 1)
        recovered = self._snapshot(stale.id)['sync']
        self.assertEqual(recovered['status'], '待同步')
        self.assertEqual(recovered['recovered_from'], '同步中')
        self.assertEqual(recovered['recovery_count'], 1)
        self.assertIsNotNone(recovered['recovered_at'])
        self.assertEqual(recovered['attempts'], 1)
        for did, raw in before.items():
            self.assertEqual(self._snapshot(did)['raw'], raw)
        self.assertEqual(self._recover(), 0)

    def test_synced_hash_same_is_noop_and_changed_hash_blocks_reupload(self):
        item = self._new_deliverable()
        self._enable_env()
        self._sync(item.report_id, item.id)
        fake = FakeKnowledgeClient()
        self._run_worker(fake)
        sync = self._snapshot(item.id)['sync']
        self.assertEqual(sync['status'], '已同步')
        self.assertEqual(sync['source_file_hash'], item.word_hash)
        # 同 hash 再次入队：200 no-op，不修改记录
        raw_synced = self._snapshot(item.id)['raw']
        resp = self._sync(item.report_id, item.id)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()['queued'])
        self.assertEqual(self._snapshot(item.id)['raw'], raw_synced)
        self.assertEqual(len(fake.create_calls), 1)
        # 归档后源文件被改动（hash 不同）：不重新上传，记失败 + 409
        original = open(item.word_abs, 'rb').read()
        try:
            _write_docx(item.word_abs, '归档后被修改的合成正文内容，与已同步版本不一致。')
            resp = self._sync(item.report_id, item.id)
            self.assertEqual(resp.status_code, 409)
            self.assertIn('人工核查', resp.get_json()['error'])
            snap = self._snapshot(item.id)
            sync2 = snap['sync']
            self.assertEqual(sync2['status'], '失败')
            self.assertEqual(sync2['error_code'], 'SOURCE_CHANGED')
            self.assertFalse(sync2['retryable'])
            self.assertEqual(sync2['document_id'], 'doc-1')
            self.assertEqual(sync2['batch'], 'batch-1')
            # 原同步指纹保留（记录的是已上传版本），并记录观察到的差异指纹
            self.assertEqual(sync2['source_file_hash'], item.word_hash)
            self.assertNotEqual(sync2['observed_source_hash'], item.word_hash)
            self.assertEqual(len(fake.create_calls), 1)
            # 再次 POST 仍被拒绝、worker 不处理、不重复上传
            self.assertEqual(self._sync(item.report_id, item.id).status_code, 409)
            self.assertEqual(self._run_worker(fake), [])
            self.assertEqual(len(fake.create_calls), 1)
        finally:
            with open(item.word_abs, 'wb') as handle:
                handle.write(original)
        # 源文件恢复原指纹后：不重新上传，仅恢复状态为已同步
        resp = self._sync(item.report_id, item.id)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()['queued'])
        sync3 = self._snapshot(item.id)['sync']
        self.assertEqual(sync3['status'], '已同步')
        self.assertIsNone(sync3['error_code'])
        self.assertEqual(len(fake.create_calls), 1)

    def test_poll_failures_are_bounded_then_manual_retry_only_repolls(self):
        from web.services.dify_knowledge_client import DifyKnowledgeError

        item = self._new_deliverable()
        self._enable_env()
        self._sync(item.report_id, item.id)
        error = DifyKnowledgeError('查询知识库索引状态失败：Dify 知识库状态查询请求网络异常（timeout）',
                                   code='DIFY_POLL_FAILED', retryable=True)
        fake = FakeKnowledgeClient(
            create_results=[_indexing_create()],
            poll_results=[error, error, error, [_completed_doc()]],
        )
        self._run_worker(fake)
        self.assertEqual(self._snapshot(item.id)['sync']['status'], '索引中')
        self._run_worker(fake)
        self._run_worker(fake)
        sync = self._snapshot(item.id)['sync']
        self.assertEqual(sync['status'], '索引中')
        self.assertEqual(sync['poll_failures'], 2)
        self.assertIsNotNone(sync['last_poll_error'])
        self._run_worker(fake)
        snap = self._snapshot(item.id)
        sync = snap['sync']
        self.assertEqual(sync['status'], '失败')
        self.assertEqual(sync['error_code'], 'DIFY_POLL_FAILED')
        self.assertTrue(sync['retryable'])
        self.assertEqual(sync['poll_failures'], 3)
        self.assertEqual(sync['document_id'], 'doc-1')
        self.assertEqual(len(fake.create_calls), 1)
        self.assertNotIn(FAKE_KEY, snap['raw'])
        # 失败后不再自动轮询
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(len(fake.poll_calls), 3)
        # 手动重试：索引中 → 续查同一 batch → completed
        resp = self._sync(item.report_id, item.id)
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(self._snapshot(item.id)['sync']['status'], '索引中')
        self.assertEqual(self._run_worker(fake), [item.id])
        snap = self._snapshot(item.id)
        self.assertEqual(snap['sync']['status'], '已同步')
        self.assertEqual(len(fake.create_calls), 1)
        self.assertEqual(len(fake.poll_calls), 4)

    def test_reentrant_worker_during_create_cannot_double_create(self):
        from web.services import deliverable_knowledge_service as service

        item = self._new_deliverable()
        self._enable_env()
        self._sync(item.report_id, item.id)

        class ReentrantClient(FakeKnowledgeClient):
            def create_document_by_text(self, name, text):
                result = super().create_document_by_text(name, text)
                self.inner = service.process_pending_syncs(client=self)
                self.mid_status = None
                with test_app.app_context():
                    from web.extensions import db
                    from web.report_models import ReportDeliverable
                    db.session.expire_all()
                    row = db.session.get(ReportDeliverable, item_id[0])
                    self.mid_status = json.loads(row.generation_log)['dify_sync']['status']
                return result

        item_id = [item.id]
        test_app = self.app
        fake = ReentrantClient()
        with self.app.app_context():
            processed = service.process_pending_syncs(client=fake)
        self.assertEqual(processed, [item.id])
        # create 进行中时状态已提交为“同步中”，重入的 worker 不会重复认领/创建
        self.assertEqual(fake.mid_status, '同步中')
        self.assertEqual(fake.inner, [])
        self.assertEqual(len(fake.create_calls), 1)
        self.assertEqual(self._snapshot(item.id)['sync']['status'], '已同步')


class DeliverableKnowledgeSchedulerTest(DeliverableKnowledgeTestBase):
    """调度线程与 ai_task_worker 接线：只开关启用时启动、异常隔离、停止清理。"""

    def setUp(self):
        super().setUp()
        for key in ('deliverable_knowledge_scheduler', 'ai_task_scheduler', 'followup_scheduler'):
            self.app.extensions.pop(key, None)

    def _start(self):
        return start_worker_schedulers(self.app)

    def test_worker_starts_and_stops_knowledge_scheduler_only_when_enabled(self):
        self._disable_env()
        schedulers = self._start()
        try:
            self.assertEqual(len(schedulers), 2)
            self.assertIsNone(self.app.extensions.get('deliverable_knowledge_scheduler'))
        finally:
            stop_worker_schedulers(schedulers, timeout=5)
        self._enable_env()
        schedulers = self._start()
        try:
            _, _ = schedulers  # 返回仍为二元组，兼容既有调用方
            knowledge = self.app.extensions.get('deliverable_knowledge_scheduler')
            self.assertIsNotNone(knowledge)
            self.assertTrue(knowledge.is_alive())
            self.assertEqual(knowledge.name, 'deliverable-knowledge-scheduler')
            self.assertEqual(knowledge.interval, 0.1)
            again = self._start()
            self.assertIs(again[0], schedulers[0])
            self.assertIs(self.app.extensions['deliverable_knowledge_scheduler'], knowledge)
        finally:
            stop_worker_schedulers(schedulers, timeout=5)
        self.assertFalse(knowledge.is_alive())
        self.assertFalse(schedulers[0].is_alive())

    def test_scheduler_thread_recovers_and_processes_pending(self):
        self._enable_env()
        item = self._new_deliverable()
        stale = self._new_deliverable()
        self.assertEqual(self._sync(item.report_id, item.id).status_code, 202)
        self._set_sync(stale.id, {
            'status': '同步中', 'attempts': 1, 'source_kind': 'word',
            'source_file': stale.word_rel, 'source_file_hash': stale.word_hash,
            'source_file_path': None})
        fake = FakeKnowledgeClient(default_create={
            'document_id': 'doc-auto', 'batch': 'batch-1', 'indexing_status': 'completed'})
        with patch('web.services.deliverable_knowledge_service.build_client_from_env',
                   return_value=fake):
            schedulers = self._start()
            try:
                deadline = time.monotonic() + 15
                statuses = {}
                while time.monotonic() < deadline:
                    statuses = {item.id: (self._snapshot(item.id)['sync'] or {}).get('status'),
                                stale.id: (self._snapshot(stale.id)['sync'] or {}).get('status')}
                    if all(value == '已同步' for value in statuses.values()):
                        break
                    time.sleep(0.1)
                self.assertEqual(statuses, {item.id: '已同步', stale.id: '已同步'})
                self.assertEqual(len(fake.create_calls), 2)
                recovered = self._snapshot(stale.id)['sync']
                self.assertEqual(recovered['recovered_from'], '同步中')
                self.assertEqual(recovered['recovery_count'], 1)
            finally:
                stop_worker_schedulers(schedulers, timeout=5)
        self.assertFalse(self.app.extensions['deliverable_knowledge_scheduler'].is_alive())

    def test_scheduler_loop_exception_does_not_kill_thread(self):
        from web.services.deliverable_knowledge_scheduler import DeliverableKnowledgeScheduler
        from web.services import deliverable_knowledge_service as service

        scheduler = DeliverableKnowledgeScheduler(self.app, interval=0.05)
        with patch.object(service, 'recover_stale_syncs', return_value=0), \
                patch.object(service, 'process_pending_syncs', side_effect=RuntimeError('模拟调度异常')), \
                patch.object(self.app.logger, 'exception') as log_exc:
            scheduler.start()
            try:
                time.sleep(0.3)
                self.assertTrue(scheduler.is_alive())
            finally:
                scheduler.stop()
                scheduler.join(timeout=5)
        self.assertFalse(scheduler.is_alive())
        self.assertGreaterEqual(log_exc.call_count, 1)

    def test_knowledge_scheduler_start_failure_does_not_kill_ai_schedulers(self):
        self._enable_env()
        with patch('web.services.deliverable_knowledge_scheduler.start_deliverable_knowledge_scheduler',
                   side_effect=RuntimeError('模拟知识库调度启动失败')), \
                patch.object(self.app.logger, 'exception'):
            schedulers = self._start()
            try:
                self.assertEqual(len(schedulers), 2)
                self.assertTrue(schedulers[0].is_alive())
                self.assertTrue(schedulers[1].is_alive())
                self.assertIsNone(self.app.extensions.get('deliverable_knowledge_scheduler'))
            finally:
                stop_worker_schedulers(schedulers, timeout=5)
        self.assertFalse(schedulers[0].is_alive())


class DifyKnowledgeClientContractTest(unittest.TestCase):
    """Dify 1.21 知识库契约：URL 拼接、请求体、Bearer、结构化脱敏错误（假 urlopen）。"""

    def setUp(self):
        self._env_backup = {key: os.environ.pop(key, None) for key in ALL_ENV_KEYS}

    def tearDown(self):
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    class _FakeResponse:
        def __init__(self, payload, status=200):
            self._raw = json.dumps(payload).encode('utf-8') if not isinstance(payload, bytes) else payload
            self.status = status

        def read(self):
            return self._raw

        def getcode(self):
            return self.status

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def test_urls_payload_headers_and_base_normalization(self):
        from web.services import dify_knowledge_client as module

        captured = []

        def fake_urlopen(request, timeout=None):
            captured.append({'url': request.full_url, 'method': request.get_method(),
                             'headers': dict(request.header_items()),
                             'body': request.data, 'timeout': timeout})
            if request.full_url.endswith('/document/create-by-text'):
                return self._FakeResponse({
                    'batch': 'batch-1',
                    'document': {'id': 'doc-1', 'indexing_status': 'indexing',
                                 'name': 'P1-R2-D3-正式版 V1.0'},
                })
            return self._FakeResponse({'data': [
                {'id': 'doc-1', 'indexing_status': 'completed', 'error': None}]})

        key = 'unit-key-' + secrets.token_hex(8)
        with patch.object(module.urllib.request, 'urlopen', side_effect=fake_urlopen):
            for base, expected_prefix in (
                ('http://dify.example/v1', 'http://dify.example/v1'),
                ('http://dify.example/v1/', 'http://dify.example/v1'),
                ('http://dify.example', 'http://dify.example/v1'),
                ('https://host.example/dify/v1', 'https://host.example/dify/v1'),
            ):
                client = module.DifyKnowledgeClient(base, 'ds-42', key, timeout=30)
                self.assertNotIn(key, repr(client))
                self.assertNotIn(key, str(client))
                created = client.create_document_by_text('P1-R2-D3-正式版 V1.0', '合成正文')
                self.assertEqual(created['document_id'], 'doc-1')
                self.assertEqual(created['batch'], 'batch-1')
                self.assertEqual(created['indexing_status'], 'indexing')
                first = captured[-1]
                self.assertEqual(first['url'], expected_prefix + '/datasets/ds-42/document/create-by-text')
                self.assertEqual(first['method'], 'POST')
                self.assertEqual(first['timeout'], 30.0)
                headers = {k.lower(): v for k, v in first['headers'].items()}
                self.assertEqual(headers.get('authorization'), 'Bearer ' + key)
                self.assertEqual(headers.get('content-type'), 'application/json')
                payload = json.loads(first['body'].decode('utf-8'))
                self.assertEqual(payload, {
                    'name': 'P1-R2-D3-正式版 V1.0',
                    'text': '合成正文',
                    'indexing_technique': 'high_quality',
                    'doc_language': 'Chinese',
                    'process_rule': {'mode': 'automatic'},
                })
                items = client.get_indexing_status('batch-1')
                self.assertEqual(items, [{'id': 'doc-1', 'indexing_status': 'completed', 'error': None}])
                second = captured[-1]
                self.assertEqual(second['url'], expected_prefix + '/datasets/ds-42/documents/batch-1/indexing-status')
                self.assertEqual(second['method'], 'GET')
                self.assertIsNone(second['body'])
                headers = {k.lower(): v for k, v in second['headers'].items()}
                self.assertEqual(headers.get('authorization'), 'Bearer ' + key)

    def test_http_and_network_errors_are_structured_and_never_expose_key(self):
        import socket

        from web.services import dify_knowledge_client as module
        from web.services.dify_knowledge_client import DifyKnowledgeClient, DifyKnowledgeError

        key = 'unit-key-' + secrets.token_hex(8)
        client = DifyKnowledgeClient('http://dify.example/v1', 'ds-1', key, timeout=1)
        secret_body = ('response body echoing ' + key).encode('utf-8')

        cases = [
            # (异常, 期望 code, outcome_unknown, retryable, http_status)
            (urllib.error.HTTPError('http://dify.example/x', 400, 'Bad Request', {}, io.BytesIO(secret_body)),
             'DIFY_REQUEST_REJECTED', False, True, 400),
            (urllib.error.HTTPError('http://dify.example/x', 429, 'Too Many', {}, io.BytesIO(secret_body)),
             'DIFY_REQUEST_REJECTED', False, True, 429),
            (urllib.error.HTTPError('http://dify.example/x', 503, 'Unavailable', {}, io.BytesIO(secret_body)),
             'DIFY_CREATE_OUTCOME_UNKNOWN', True, False, 503),
            (urllib.error.URLError('name or service not known ' + key),
             'DIFY_CREATE_OUTCOME_UNKNOWN', True, False, None),
            (socket.timeout('timed out ' + key),
             'DIFY_CREATE_OUTCOME_UNKNOWN', True, False, None),
        ]
        for error, code, unknown, retryable, status in cases:
            with patch.object(module.urllib.request, 'urlopen', side_effect=error):
                with self.assertRaises(DifyKnowledgeError) as ctx:
                    client.create_document_by_text('n', '合成正文')
            exc = ctx.exception
            self.assertEqual(exc.code, code)
            self.assertEqual(exc.outcome_unknown, unknown)
            self.assertEqual(exc.retryable, retryable)
            self.assertEqual(exc.http_status, status)
            self.assertNotIn(key, str(exc))
            self.assertNotIn(key, exc.message)
            self.assertNotIn('合成正文', exc.message)

        # GET 状态查询失败：可安全重试（不会创建文档），且不暴露 key/响应体
        for error, expected in (
            (urllib.error.HTTPError('http://dify.example/x', 502, 'Bad Gateway', {}, io.BytesIO(secret_body)),
             'DIFY_POLL_FAILED'),
            (urllib.error.URLError('dns failure ' + key), 'DIFY_POLL_FAILED'),
        ):
            with patch.object(module.urllib.request, 'urlopen', side_effect=error):
                with self.assertRaises(DifyKnowledgeError) as ctx:
                    client.get_indexing_status('batch-1')
            self.assertEqual(ctx.exception.code, expected)
            self.assertFalse(ctx.exception.outcome_unknown)
            self.assertTrue(ctx.exception.retryable)
            self.assertNotIn(key, str(ctx.exception))

        # 200 但响应无法解析：create 结果未知
        with patch.object(module.urllib.request, 'urlopen',
                          return_value=self._FakeResponse(b'not json ' + secret_body)):
            with self.assertRaises(DifyKnowledgeError) as ctx:
                client.create_document_by_text('n', '合成正文')
        self.assertEqual(ctx.exception.code, 'DIFY_CREATE_OUTCOME_UNKNOWN')
        self.assertTrue(ctx.exception.outcome_unknown)
        self.assertNotIn(key, str(ctx.exception))

        # 响应缺少 document.id：结果未知，不得当作成功
        with patch.object(module.urllib.request, 'urlopen',
                          return_value=self._FakeResponse({'batch': 'b', 'document': {}})):
            with self.assertRaises(DifyKnowledgeError) as ctx:
                client.create_document_by_text('n', '合成正文')
        self.assertEqual(ctx.exception.code, 'DIFY_RESPONSE_INVALID')
        self.assertTrue(ctx.exception.outcome_unknown)

    def test_sanitize_error_contract(self):
        from web.services.deliverable_knowledge_service import sanitize_error

        key = 'unit-key-' + secrets.token_hex(12)
        raw = 'HTTP 500 请求失败 Bearer %s 以及 %s 与 app-abcdef123456 dataset-zzzzzz999\n\t%s' % (
            key, key, '长' * 500)
        cleaned = sanitize_error(raw, key)
        self.assertNotIn(key, cleaned)
        self.assertNotIn('app-abcdef123456', cleaned)
        self.assertNotIn('dataset-zzzzzz999', cleaned)
        self.assertNotIn('\n', cleaned)
        self.assertLessEqual(len(cleaned), 300)
        self.assertTrue(sanitize_error('plain text') == 'plain text')
        self.assertEqual(sanitize_error(None), '')


class DeliverableKnowledgePhase2AutoTest(DeliverableKnowledgeTestBase):
    """C13 Phase 2：归档自动入队、废止标记移除、同步成功替代旧文档。"""

    def _set_doc_sync(self, item, doc_id='doc-old', batch='batch-old', status='已同步'):
        base = {
            'status': status,
            'document_id': doc_id,
            'batch': batch,
            'source_kind': 'word',
            'source_file': item.word_rel,
            'source_file_hash': item.word_hash,
            'attempts': 1,
        }
        if status == '已同步':
            base.update({'indexing_status': 'completed', 'synced_at': '2026-12-24T09:00:00Z'})
        self._set_sync(item.id, base)

    # ---------- 归档自动入队 ----------

    def test_auto_archive_disabled_keeps_manual_only_behavior(self):
        from web.ai_models import AiTask

        # sync=1 但 auto 未开启（默认）：归档不自动入队，手动入口仍可用
        self._enable_env()
        item = self._new_deliverable(status='已生成', code='手动归档 V1.0')
        resp = self._archive(item.report_id, item.id)
        self.assertEqual(resp.status_code, 200)
        snap = self._snapshot(item.id)
        self.assertEqual(snap['status'], '已归档')
        self.assertIsNone(snap['sync'])
        self.assertEqual(snap['report_status'], '已完成')
        with self.app.app_context():
            self.assertEqual(AiTask.query.count(), 0)
        self.assertEqual(self._run_worker(FakeKnowledgeClient()), [])
        self.assertEqual(self._sync(item.report_id, item.id).status_code, 202)
        snap2 = self._snapshot(item.id)
        self.assertEqual(snap2['sync']['status'], '待同步')
        self.assertEqual(snap2['status'], '已归档')

        # auto=1 但 sync=0：同样不自动入队（必须两个开关同时为 1）
        self._disable_env()
        os.environ[ENV_AUTO] = '1'
        item2 = self._new_deliverable(status='已生成', code='双开关 V1.0')
        self.assertEqual(self._archive(item2.report_id, item2.id).status_code, 200)
        self.assertIsNone(self._snapshot(item2.id)['sync'])

    def test_auto_archive_queues_once_and_preserves_business_state(self):
        from web.ai_models import AiTask

        self._enable_auto_env()
        item = self._new_deliverable(status='已生成', code='自动归档 V1.0')
        with self.app.app_context():
            tasks_before = AiTask.query.count()
        resp = self._archive(item.report_id, item.id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()['data']
        self.assertEqual(body['deliverable_status'], '已归档')
        self.assertEqual(body['dify_sync']['status'], '待同步')
        self.assertNotIn(FAKE_KEY, resp.get_data(as_text=True))
        snap = self._snapshot(item.id)
        self.assertEqual(snap['status'], '已归档')
        sync = snap['sync']
        self.assertEqual(sync['status'], '待同步')
        self.assertEqual(sync['requested_by'], self.user_ids['admin'])
        self.assertEqual(sync['source_file_hash'], item.word_hash)
        self.assertEqual(sync['source_kind'], 'word')
        self.assertEqual(sync['attempts'], 0)
        # 原有日志键保留，报告/成果业务状态不变，不创建 AiTask
        self.assertEqual(snap['log']['checks']['leaf_section_count'], 3)
        self.assertEqual(snap['log']['report_version'], 'R1')
        self.assertIsNotNone(snap['log']['archived_at'])
        self.assertEqual(snap['log']['archived_by'], self.user_ids['admin'])
        self.assertEqual(snap['report_status'], '已完成')
        with self.app.app_context():
            self.assertEqual(AiTask.query.count(), tasks_before)
        # 重复归档：业务拒绝 400，不重复入队/不改写同步记录
        raw_before = snap['raw']
        self.assertEqual(self._archive(item.report_id, item.id).status_code, 400)
        self.assertEqual(self._snapshot(item.id)['raw'], raw_before)
        resp_again = self._sync(item.report_id, item.id)
        self.assertEqual(resp_again.status_code, 200)
        self.assertFalse(resp_again.get_json()['queued'])
        self.assertEqual(self._snapshot(item.id)['raw'], raw_before)
        # worker 只创建一次
        fake = FakeKnowledgeClient()
        self.assertEqual(self._run_worker(fake), [item.id])
        self.assertEqual(len(fake.create_calls), 1)
        self.assertEqual(self._snapshot(item.id)['sync']['status'], '已同步')
        self.assertEqual(self._snapshot(item.id)['status'], '已归档')

    def test_auto_archive_exception_or_missing_config_does_not_fail_archive(self):
        from web.ai_models import AiTask

        self._enable_auto_env()
        item = self._new_deliverable(status='已生成')
        with patch('web.services.deliverable_knowledge_service.on_deliverable_archived',
                   side_effect=RuntimeError('自动入队异常 ' + FAKE_KEY)):
            resp = self._archive(item.report_id, item.id)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['deliverable_status'], '已归档')
        snap = self._snapshot(item.id)
        self.assertEqual(snap['status'], '已归档')
        self.assertIsNone(snap['sync'])
        self.assertEqual(snap['report_status'], '已完成')
        self.assertNotIn(FAKE_KEY, snap['raw'])
        with self.app.app_context():
            self.assertEqual(AiTask.query.count(), 0)
        # 后续读取正常（通知异常已 rollback 自己的会话状态）
        listing = self.client.get('/api/ai/reports/%d/deliverables' % item.report_id)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.get_json()['data'][0]['deliverable_status'], '已归档')
        # auto+sync 开启但配置缺失：归档仍成功，仅不产生同步记录
        os.environ.pop(ENV_API_KEY, None)
        item2 = self._new_deliverable(status='已生成')
        resp2 = self._archive(item2.report_id, item2.id)
        self.assertEqual(resp2.status_code, 200)
        snap2 = self._snapshot(item2.id)
        self.assertEqual(snap2['status'], '已归档')
        self.assertIsNone(snap2['sync'])
        with self.app.app_context():
            self.assertEqual(AiTask.query.count(), 0)

    # ---------- 废止标记移除 ----------

    def test_auto_void_marks_existing_document_pending_then_worker_removes(self):
        from web.ai_models import AiTask

        self._enable_auto_env()
        item = self._new_deliverable(status='已归档')
        self._set_doc_sync(item, doc_id='doc-void-1', batch='batch-void-1')
        resp = self._void(item.report_id, item.id, note='测试废止')
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()['data']
        self.assertEqual(body['deliverable_status'], '已废止')
        self.assertEqual(body['dify_sync']['status'], '待移除')
        snap = self._snapshot(item.id)
        self.assertEqual(snap['status'], '已废止')
        sync = snap['sync']
        self.assertEqual(sync['status'], '待移除')
        self.assertEqual(sync['document_id'], 'doc-void-1')
        self.assertEqual(sync['batch'], 'batch-void-1')
        self.assertEqual(sync['removal_reason'], 'DELIVERABLE_VOIDED')
        self.assertEqual(sync['removal_requested_by'], self.user_ids['admin'])
        self.assertIsNotNone(sync['removal_requested_at'])
        self.assertIsNone(sync['removed_at'])
        self.assertEqual(snap['log']['void']['note'], '测试废止')
        self.assertEqual(snap['log']['report_version'], 'R1')
        self.assertEqual(snap['log']['checks']['leaf_section_count'], 3)
        self.assertEqual(snap['word_path'], item.word_rel)
        self.assertTrue(os.path.isfile(item.word_abs))
        self.assertEqual(snap['report_status'], '已完成')
        # 废止只标记，不调用 Dify；worker 才 DELETE 派生文档
        fake = FakeKnowledgeClient()
        self.assertEqual(self._run_worker(fake), [item.id])
        self.assertEqual(fake.delete_calls, [
            {'dataset_id': DATASET_ID, 'document_id': 'doc-void-1'}])
        self.assertEqual(fake.create_calls, [])
        snap2 = self._snapshot(item.id)
        sync2 = snap2['sync']
        self.assertEqual(sync2['status'], '已移除')
        self.assertEqual(sync2['document_id'], 'doc-void-1')
        self.assertEqual(sync2['remove_attempts'], 1)
        self.assertIsNotNone(sync2['removed_at'])
        self.assertIsNone(sync2['last_error'])
        self.assertEqual(sync2['remove_result'], 'deleted')
        self.assertEqual(snap2['status'], '已废止')
        self.assertTrue(os.path.isfile(item.word_abs))
        self.assertEqual(snap2['report_status'], '已完成')
        with self.app.app_context():
            self.assertEqual(AiTask.query.count(), 0)
        # 幂等：再次 worker 不重复删、不重建、不恢复
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(len(fake.delete_calls), 1)
        self.assertEqual(len(fake.create_calls), 0)
        self.assertEqual(self._snapshot(item.id)['sync']['status'], '已移除')

    def test_auto_void_delete_not_found_treated_as_removed(self):
        self._enable_auto_env()
        item = self._new_deliverable()
        self._set_doc_sync(item, doc_id='doc-missing', batch='batch-missing')
        self._void(item.report_id, item.id)
        fake = FakeKnowledgeClient(delete_results=[
            {'removed': True, 'already_absent': True}])
        self.assertEqual(self._run_worker(fake), [item.id])
        sync = self._snapshot(item.id)['sync']
        self.assertEqual(sync['status'], '已移除')
        self.assertEqual(sync['remove_result'], 'not_found_treated_as_removed')
        self.assertIsNotNone(sync['removed_at'])
        self.assertEqual(sync['remove_attempts'], 1)
        self.assertIsNone(sync['last_error'])
        self.assertEqual(sync['document_id'], 'doc-missing')
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(len(fake.delete_calls), 1)

    def test_auto_void_cancels_pending_or_syncing_without_document(self):
        from web.services import deliverable_knowledge_service as service

        self._enable_auto_env()
        pending = self._new_deliverable()
        syncing = self._new_deliverable()
        self._set_sync(pending.id, {'status': '待同步', 'attempts': 0})
        self._set_sync(syncing.id, {'status': '同步中', 'attempts': 1})
        for item, label in ((pending, '待同步'), (syncing, '同步中')):
            resp = self._void(item.report_id, item.id)
            self.assertEqual(resp.status_code, 200, label)
            snap = self._snapshot(item.id)
            sync = snap['sync']
            self.assertEqual(sync['status'], '已取消', label)
            self.assertEqual(sync['cancel_reason'], 'DELIVERABLE_VOIDED')
            self.assertIsNotNone(sync['cancelled_at'])
            self.assertIsNone(sync.get('document_id'))
            self.assertEqual(snap['status'], '已废止')
        fake = FakeKnowledgeClient()
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(fake.delete_calls, [])
        self.assertEqual(fake.create_calls, [])
        # 已废止不得再手动/自动同步
        self.assertEqual(self._sync(pending.report_id, pending.id).status_code, 409)
        with self.app.app_context():
            self.assertIsNone(service.on_deliverable_archived(pending.id))
        self.assertEqual(self._snapshot(pending.id)['sync']['status'], '已取消')

    def test_auto_void_marks_any_status_with_document_pending_but_not_removed(self):
        self._enable_auto_env()
        cases = (
            ('失败', {'status': '失败', 'document_id': 'doc-f', 'batch': 'b-f',
                      'error_code': 'INDEXING_ERROR', 'last_error': '旧索引失败'}),
            ('索引中', {'status': '索引中', 'document_id': 'doc-i', 'batch': 'b-i'}),
            ('同步中', {'status': '同步中', 'document_id': 'doc-s', 'batch': 'b-s'}),
            ('已同步', {'status': '已同步', 'document_id': 'doc-done', 'batch': 'b-done'}),
        )
        for label, source_sync in cases:
            item = self._new_deliverable()
            self._set_sync(item.id, dict(source_sync))
            self.assertEqual(self._void(item.report_id, item.id).status_code, 200, label)
            sync = self._snapshot(item.id)['sync']
            self.assertEqual(sync['status'], '待移除', label)
            self.assertEqual(sync['document_id'], source_sync['document_id'], label)
            self.assertEqual(sync['batch'], source_sync['batch'], label)
            self.assertEqual(sync['removal_reason'], 'DELIVERABLE_VOIDED', label)
            self.assertEqual(self._snapshot(item.id)['status'], '已废止', label)
        # 已在移除流程中/移除失败/已移除：不重复改写
        already = [
            {'status': '待移除', 'document_id': 'doc-p', 'batch': 'b-p'},
            {'status': '移除中', 'document_id': 'doc-r', 'batch': 'b-r', 'remove_attempts': 1},
            {'status': '移除失败', 'document_id': 'doc-rf', 'batch': 'b-rf',
             'remove_error_code': 'DIFY_REMOVE_FAILED', 'last_error': '失败', 'remove_attempts': 1},
            {'status': '已移除', 'document_id': 'doc-rm', 'batch': 'b-rm',
             'removed_at': '2026-12-24T10:00:00Z', 'remove_attempts': 1},
        ]
        for source_sync in already:
            item = self._new_deliverable()
            self._set_sync(item.id, dict(source_sync))
            self.assertEqual(self._void(item.report_id, item.id).status_code, 200)
            sync = self._snapshot(item.id)['sync']
            self.assertEqual(sync, source_sync)

    def test_void_without_auto_switch_keeps_phase1_behavior(self):
        self._enable_env()  # sync=1, auto 未开启
        item = self._new_deliverable()
        self._set_doc_sync(item, doc_id='doc-keep', batch='batch-keep')
        resp = self._void(item.report_id, item.id)
        self.assertEqual(resp.status_code, 200)
        snap = self._snapshot(item.id)
        self.assertEqual(snap['status'], '已废止')
        self.assertEqual(snap['sync']['status'], '已同步')
        self.assertEqual(snap['sync']['document_id'], 'doc-keep')
        fake = FakeKnowledgeClient()
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(fake.delete_calls, [])
        self.assertEqual(fake.create_calls, [])
        # 无 document_id 的待同步在 auto 关闭时也保持原状（不自动取消）
        pending = self._new_deliverable()
        self._set_sync(pending.id, {'status': '待同步', 'attempts': 0})
        self.assertEqual(self._void(pending.report_id, pending.id).status_code, 200)
        self.assertEqual(self._snapshot(pending.id)['sync']['status'], '待同步')

    def test_auto_void_exception_or_dify_unavailable_does_not_fail_void(self):
        self._enable_auto_env()
        item = self._new_deliverable()
        self._set_doc_sync(item, doc_id='doc-iso', batch='batch-iso')
        with patch('web.services.deliverable_knowledge_service.on_deliverable_voided',
                   side_effect=RuntimeError('废止通知异常 ' + FAKE_KEY)), \
                patch('web.services.deliverable_knowledge_service.build_client_from_env',
                      side_effect=AssertionError('废止不应调用 Dify')):
            resp = self._void(item.report_id, item.id)
        self.assertEqual(resp.status_code, 200)
        snap = self._snapshot(item.id)
        self.assertEqual(snap['status'], '已废止')
        self.assertEqual(snap['sync']['status'], '已同步')
        self.assertEqual(snap['sync']['document_id'], 'doc-iso')
        self.assertTrue(os.path.isfile(item.word_abs))
        self.assertNotIn(FAKE_KEY, snap['raw'])

    def test_void_during_inflight_create_marks_new_document_pending_then_removed(self):
        from web.services import deliverable_service

        self._enable_auto_env()
        item = self._new_deliverable()
        self.assertEqual(self._sync(item.report_id, item.id).status_code, 202)
        outer = self

        class VoidDuringCreateClient(FakeKnowledgeClient):
            def create_document_by_text(self, name, text):
                result = super().create_document_by_text(name, text)
                deliverable_service.void_deliverable(
                    item.report_id, item.id, voided_by=outer.user_ids['admin'])
                return result

        fake = VoidDuringCreateClient()
        self.assertEqual(self._run_worker(fake), [item.id])
        snap = self._snapshot(item.id)
        self.assertEqual(snap['status'], '已废止')
        sync = snap['sync']
        self.assertEqual(sync['status'], '待移除')
        self.assertEqual(sync['document_id'], 'doc-1')
        self.assertEqual(sync['removal_reason'], 'DELIVERABLE_VOIDED')
        self.assertIsNone(sync.get('synced_at'))
        self.assertEqual(fake.delete_calls, [])
        self.assertEqual(len(fake.create_calls), 1)
        # 下一轮 worker 删除在途创建出的派生文档
        self.assertEqual(self._run_worker(fake), [item.id])
        self.assertEqual(fake.delete_calls, [
            {'dataset_id': DATASET_ID, 'document_id': 'doc-1'}])
        self.assertEqual(self._snapshot(item.id)['sync']['status'], '已移除')
        self.assertEqual(self._snapshot(item.id)['status'], '已废止')
        self.assertTrue(os.path.isfile(item.word_abs))

    # ---------- 同步成功替代同报告旧文档 ----------

    def test_new_synced_replaces_same_report_old_documents_only(self):
        from web.ai_models import AiTask

        self._enable_auto_env()
        report_a = self._new_report('C13替代测试报告A')
        old_synced = self._new_deliverable(report_id=report_a, code='旧版已同步 V1.0')
        self._set_doc_sync(old_synced, doc_id='doc-old-synced', batch='b-old-1')
        old_failed_doc = self._new_deliverable(report_id=report_a, code='旧版失败有文档 V1.0')
        self._set_sync(old_failed_doc.id, {
            'status': '失败', 'document_id': 'doc-old-failed', 'batch': 'b-old-2',
            'error_code': 'INDEXING_ERROR', 'last_error': '旧索引失败', 'retryable': False})
        old_failed_no_doc = self._new_deliverable(report_id=report_a, code='旧版失败无文档 V1.0')
        self._set_sync(old_failed_no_doc.id, {
            'status': '失败', 'error_code': 'EMPTY_TEXT', 'last_error': '空文本', 'retryable': True})
        old_removed = self._new_deliverable(report_id=report_a, code='旧版已移除 V1.0')
        self._set_sync(old_removed.id, {
            'status': '已移除', 'document_id': 'doc-old-removed', 'batch': 'b-old-3',
            'removed_at': '2026-12-24T09:00:00Z', 'remove_attempts': 1})
        old_synced_no_doc = self._new_deliverable(report_id=report_a, code='无文档标识记录')
        self._set_sync(old_synced_no_doc.id, {'status': '已同步'})
        probe_row = self._new_deliverable(report_id=report_a, code='同报告无同步记录文档')
        report_b = self._new_report('C13替代测试报告B')
        other_report_doc = self._new_deliverable(report_id=report_b, code='其它报告已同步')
        self._set_doc_sync(other_report_doc, doc_id='doc-other-report', batch='b-other')
        new_item = self._new_deliverable(report_id=report_a, code='新版修订 V2.0')

        untouched = (old_failed_no_doc, old_synced_no_doc, probe_row, other_report_doc)
        before_untouched = {x.id: self._snapshot(x.id)['raw'] for x in untouched}
        before_removed_raw = self._snapshot(old_removed.id)['raw']
        self.assertEqual(self._sync(report_a, new_item.id).status_code, 202)
        fake = FakeKnowledgeClient(default_create={
            'document_id': 'doc-new', 'batch': 'batch-new', 'indexing_status': 'completed'})
        self.assertEqual(self._run_worker(fake), [new_item.id])
        self.assertEqual(len(fake.create_calls), 1)
        self.assertEqual(self._snapshot(new_item.id)['sync']['status'], '已同步')

        for old, doc_id, batch in (
                (old_synced, 'doc-old-synced', 'b-old-1'),
                (old_failed_doc, 'doc-old-failed', 'b-old-2')):
            snap = self._snapshot(old.id)
            sync = snap['sync']
            self.assertEqual(sync['status'], '待移除')
            self.assertEqual(sync['document_id'], doc_id)
            self.assertEqual(sync['batch'], batch)
            self.assertEqual(sync['removal_reason'], 'SUPERSEDED_BY_NEWER_DELIVERABLE')
            self.assertEqual(sync['superseded_by'], new_item.id)
            self.assertIsNotNone(sync['removal_requested_at'])
            self.assertEqual(snap['status'], '已归档')
            self.assertEqual(snap['word_path'], old.word_rel)
            self.assertTrue(os.path.isfile(old.word_abs))
            self.assertEqual(snap['log']['report_version'], 'R1')
            self.assertEqual(snap['report_status'], '已完成')
        # 未同步旧记录/无 document_id 记录/同报告无同步记录/其它报告：原文完全不变
        self.assertEqual(self._snapshot(old_removed.id)['raw'], before_removed_raw)
        for did, raw in before_untouched.items():
            self.assertEqual(self._snapshot(did)['raw'], raw)
        # 下一轮 worker 移除旧派生文档（不含已移除、无文档、探针、其它报告）
        self.assertEqual(self._run_worker(fake), [old_synced.id, old_failed_doc.id])
        self.assertEqual(fake.delete_calls, [
            {'dataset_id': DATASET_ID, 'document_id': 'doc-old-synced'},
            {'dataset_id': DATASET_ID, 'document_id': 'doc-old-failed'},
        ])
        for old in (old_synced, old_failed_doc):
            snap = self._snapshot(old.id)
            self.assertEqual(snap['sync']['status'], '已移除')
            self.assertIsNotNone(snap['sync']['removed_at'])
            self.assertEqual(snap['status'], '已归档')
            self.assertTrue(os.path.isfile(old.word_abs))
        self.assertEqual(self._snapshot(other_report_doc.id)['sync']['status'], '已同步')
        self.assertTrue(os.path.isfile(other_report_doc.word_abs))
        self.assertEqual(len(fake.create_calls), 1)
        self.assertEqual(self._run_worker(fake), [])
        with self.app.app_context():
            self.assertEqual(AiTask.query.count(), 0)

    def test_new_synced_via_polling_also_replaces_old_documents(self):
        self._enable_auto_env()
        report_id = self._new_report('C13替代轮询报告')
        old = self._new_deliverable(report_id=report_id, code='旧版 V1.0')
        self._set_doc_sync(old, doc_id='doc-old-poll', batch='b-old-poll')
        new = self._new_deliverable(report_id=report_id, code='新版 V2.0')
        self.assertEqual(self._sync(report_id, new.id).status_code, 202)
        fake = FakeKnowledgeClient(
            create_results=[_indexing_create(doc_id='doc-new-poll', batch='batch-new-poll')],
            poll_results=[[{'id': 'doc-new-poll', 'indexing_status': 'completed'}]])
        self.assertEqual(self._run_worker(fake), [new.id])
        self.assertEqual(self._snapshot(new.id)['sync']['status'], '索引中')
        # 新成果尚未同步完成：旧文档不变
        self.assertEqual(self._snapshot(old.id)['sync']['status'], '已同步')
        self.assertEqual(self._run_worker(fake), [new.id])
        snap_new = self._snapshot(new.id)
        self.assertEqual(snap_new['sync']['status'], '已同步')
        snap_old = self._snapshot(old.id)
        self.assertEqual(snap_old['sync']['status'], '待移除')
        self.assertEqual(snap_old['sync']['removal_reason'], 'SUPERSEDED_BY_NEWER_DELIVERABLE')
        self.assertEqual(snap_old['sync']['superseded_by'], new.id)
        self.assertEqual(snap_old['status'], '已归档')
        self.assertEqual(fake.delete_calls, [])

    def test_replacement_disabled_when_auto_switch_off(self):
        self._enable_env()  # sync=1, auto 未开启
        report_id = self._new_report('C13替代关闭报告')
        old = self._new_deliverable(report_id=report_id, code='旧版 V1.0')
        self._set_doc_sync(old, doc_id='doc-old-off', batch='b-old-off')
        old_raw = self._snapshot(old.id)['raw']
        new = self._new_deliverable(report_id=report_id, code='新版 V2.0')
        self.assertEqual(self._sync(report_id, new.id).status_code, 202)
        fake = FakeKnowledgeClient()
        self.assertEqual(self._run_worker(fake), [new.id])
        self.assertEqual(self._snapshot(new.id)['sync']['status'], '已同步')
        self.assertEqual(self._snapshot(old.id)['raw'], old_raw)
        self.assertEqual(fake.delete_calls, [])


class DeliverableKnowledgePhase2RemovalTest(DeliverableKnowledgeTestBase):
    """C13 Phase 2：移除失败/手动重试/权限/幂等/恢复与候选顺序。"""

    def test_remove_failure_sanitized_not_auto_retried_and_manual_retry_requeues(self):
        from web.services.dify_knowledge_client import DifyKnowledgeError

        self._enable_auto_env()
        item = self._new_deliverable()
        self._set_sync(item.id, {
            'status': '已同步', 'document_id': 'doc-rm-fail', 'batch': 'b-rm',
            'indexing_status': 'completed', 'source_file': item.word_rel,
            'source_file_hash': item.word_hash, 'attempts': 1})
        self.assertEqual(self._void(item.report_id, item.id).status_code, 200)
        fake = FakeKnowledgeClient(delete_results=[
            DifyKnowledgeError('Dify 拒绝移除知识库文档（HTTP 403）泄漏 ' + FAKE_KEY,
                               code='DIFY_REMOVE_AUTH_FAILED', http_status=403,
                               retryable=True),
            {'removed': True, 'already_absent': False},
        ])
        self.assertEqual(self._run_worker(fake), [item.id])
        snap = self._snapshot(item.id)
        sync = snap['sync']
        self.assertEqual(sync['status'], '移除失败')
        self.assertEqual(sync['remove_error_code'], 'DIFY_REMOVE_AUTH_FAILED')
        self.assertEqual(sync['remove_attempts'], 1)
        self.assertTrue(sync['remove_retryable'])
        self.assertEqual(sync['remove_http_status'], 403)
        self.assertIsNone(sync['removed_at'])
        self.assertIsNotNone(sync['remove_failed_at'])
        self.assertIsNone(sync['next_retry_at'])
        self.assertIn('HTTP 403', sync['last_error'])
        self.assertNotIn(FAKE_KEY, sync['last_error'])
        self.assertLessEqual(len(sync['last_error']), 300)
        self.assertEqual(sync['document_id'], 'doc-rm-fail')
        self.assertEqual(sync['batch'], 'b-rm')
        self.assertNotIn(FAKE_KEY, snap['raw'])
        self.assertEqual(len(fake.delete_calls), 1)
        # worker 不自动重试移除失败
        self.assertEqual(self._run_worker(fake), [])
        self.assertEqual(len(fake.delete_calls), 1)
        # 非管理员不可重试
        for username in ('c13p1-owner', 'c13p1-other', 'c13p1-visitor'):
            self._login(username)
            resp = self._remove_retry(item.report_id, item.id)
            self.assertEqual(resp.status_code, 403, username)
            self.assertIn('仅管理员', resp.get_json()['error'])
            self.assertEqual(self._snapshot(item.id)['sync']['status'], '移除失败')
        self._login('c13p1-admin')
        # 管理员重试：仅重置待移除，不触达 Dify
        resp = self._remove_retry(item.report_id, item.id)
        self.assertEqual(resp.status_code, 202)
        body = resp.get_json()
        self.assertTrue(body['success'])
        self.assertTrue(body['queued'])
        self.assertEqual(body['data']['dify_sync']['status'], '待移除')
        self.assertNotIn(FAKE_KEY, resp.get_data(as_text=True))
        sync2 = self._snapshot(item.id)['sync']
        self.assertEqual(sync2['status'], '待移除')
        self.assertEqual(sync2['document_id'], 'doc-rm-fail')
        self.assertEqual(sync2['batch'], 'b-rm')
        self.assertEqual(sync2['remove_attempts'], 1)
        self.assertIsNone(sync2['remove_error_code'])
        self.assertIsNone(sync2['last_error'])
        self.assertEqual(sync2['removal_retry_requested_by'], self.user_ids['admin'])
        self.assertEqual(len(fake.delete_calls), 1)
        # worker 再次移除成功
        self.assertEqual(self._run_worker(fake), [item.id])
        sync3 = self._snapshot(item.id)['sync']
        self.assertEqual(sync3['status'], '已移除')
        self.assertEqual(sync3['remove_attempts'], 2)
        self.assertIsNotNone(sync3['removed_at'])
        self.assertEqual(len(fake.delete_calls), 2)
        self.assertEqual(fake.delete_calls[1],
                         {'dataset_id': DATASET_ID, 'document_id': 'doc-rm-fail'})
        # 已移除再次重试 → 409；worker no-op
        self.assertEqual(self._remove_retry(item.report_id, item.id).status_code, 409)
        self.assertEqual(self._run_worker(fake), [])
        # 通用异常同样脱敏记移除失败（不自动重试）
        item2 = self._new_deliverable()
        self._set_sync(item2.id, {'status': '已同步', 'document_id': 'doc-rm-exc',
                                  'batch': 'b-exc', 'source_file': item2.word_rel,
                                  'source_file_hash': item2.word_hash})
        self.assertEqual(self._void(item2.report_id, item2.id).status_code, 200)
        fake2 = FakeKnowledgeClient(delete_results=[RuntimeError('boom ' + FAKE_KEY)])
        self.assertEqual(self._run_worker(fake2), [item2.id])
        sync4 = self._snapshot(item2.id)['sync']
        self.assertEqual(sync4['status'], '移除失败')
        self.assertEqual(sync4['remove_error_code'], 'DIFY_REMOVE_FAILED')
        self.assertEqual(sync4['remove_attempts'], 1)
        self.assertIn('RuntimeError', sync4['last_error'])
        self.assertNotIn(FAKE_KEY, sync4['last_error'])
        self.assertNotIn(FAKE_KEY, self._snapshot(item2.id)['raw'])
        self.assertEqual(self._run_worker(fake2), [])
        self.assertEqual(len(fake2.delete_calls), 1)

    def test_remove_retry_api_permissions_states_and_foreign_ids(self):
        self._enable_auto_env()
        active = self._new_deliverable()
        self._set_sync(active.id, {'status': '已同步', 'document_id': 'doc-active',
                                   'batch': 'b-active'})
        # 已归档有效且已同步：不能随意移除/重试 → 409
        resp = self._remove_retry(active.report_id, active.id)
        self.assertEqual(resp.status_code, 409)
        self.assertIn('仅', resp.get_json()['error'])
        self.assertEqual(self._snapshot(active.id)['sync']['status'], '已同步')
        # 待移除：管理员 no-op 200 queued=false，不写库
        pending = self._new_deliverable()
        self._set_sync(pending.id, {'status': '待移除', 'document_id': 'doc-p',
                                    'batch': 'b-p'})
        raw_before = self._snapshot(pending.id)['raw']
        resp = self._remove_retry(pending.report_id, pending.id)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()['queued'])
        self.assertEqual(self._snapshot(pending.id)['raw'], raw_before)
        # 移除失败：202 重置待移除
        failed = self._new_deliverable()
        self._set_sync(failed.id, {'status': '移除失败', 'document_id': 'doc-f',
                                   'batch': 'b-f', 'remove_error_code': 'DIFY_REMOVE_FAILED',
                                   'last_error': '失败', 'remove_attempts': 1})
        resp = self._remove_retry(failed.report_id, failed.id)
        self.assertEqual(resp.status_code, 202)
        self.assertTrue(resp.get_json()['queued'])
        self.assertEqual(self._snapshot(failed.id)['sync']['status'], '待移除')
        # 无 document_id 的移除失败 → 409
        no_doc = self._new_deliverable()
        self._set_sync(no_doc.id, {'status': '移除失败', 'last_error': '失败'})
        self.assertEqual(self._remove_retry(no_doc.report_id, no_doc.id).status_code, 409)
        # 其它状态一律 409 且不改状态
        for status, sync in (
                ('已移除', {'status': '已移除', 'document_id': 'doc-done', 'batch': 'b',
                            'removed_at': '2026-12-24T10:00:00Z'}),
                ('已取消', {'status': '已取消', 'cancelled_at': '2026-12-24T10:00:00Z'}),
                ('已同步', {'status': '已同步', 'document_id': 'doc-s', 'batch': 'b'})):
            row = self._new_deliverable()
            self._set_sync(row.id, sync)
            self.assertEqual(self._remove_retry(row.report_id, row.id).status_code, 409, status)
            self.assertEqual(self._snapshot(row.id)['sync']['status'], status, status)
        # 不属于该报告 / 不存在 → 404
        other = self._new_deliverable()
        self.assertEqual(self._remove_retry(failed.report_id, other.id).status_code, 404)
        self.assertEqual(self._remove_retry(failed.report_id, 999999).status_code, 404)
        # 非管理员对“待移除”也 403 且不改库
        self._login('c13p1-owner')
        raw_pending = self._snapshot(pending.id)['raw']
        self.assertEqual(self._remove_retry(pending.report_id, pending.id).status_code, 403)
        self.assertEqual(self._snapshot(pending.id)['raw'], raw_pending)
        self._login('c13p1-admin')
        # 开关关闭 → 503
        self._disable_env()
        resp = self._remove_retry(pending.report_id, pending.id)
        self.assertEqual(resp.status_code, 503)
        self.assertIn('未开启', resp.get_json()['error'])
        self.assertNotIn(FAKE_KEY, resp.get_data(as_text=True))

    def test_removed_or_cancelled_never_recreated_and_archive_hook_rejects(self):
        from web.services import deliverable_knowledge_service as service
        from web.services.report_service import ReportError

        self._enable_auto_env()
        cases = (
            ('待移除', {'status': '待移除', 'document_id': 'doc-p', 'batch': 'b-p'}),
            ('移除中', {'status': '移除中', 'document_id': 'doc-r', 'batch': 'b-r',
                        'remove_attempts': 1}),
            ('移除失败', {'status': '移除失败', 'document_id': 'doc-rf', 'batch': 'b-rf',
                          'remove_error_code': 'DIFY_REMOVE_FAILED', 'last_error': '失败',
                          'remove_attempts': 1}),
            ('已移除', {'status': '已移除', 'document_id': 'doc-done', 'batch': 'b-done',
                        'removed_at': '2026-12-24T10:00:00Z', 'remove_attempts': 1}),
            ('已取消', {'status': '已取消', 'cancelled_at': '2026-12-24T10:00:00Z'}),
        )
        items = {}
        for status, sync in cases:
            item = self._new_deliverable()
            self._set_sync(item.id, dict(sync))
            raw = self._snapshot(item.id)['raw']
            resp = self._sync(item.report_id, item.id)
            self.assertEqual(resp.status_code, 409, status)
            self.assertEqual(self._snapshot(item.id)['raw'], raw, status)
            with self.app.app_context():
                with self.assertRaises(ReportError) as ctx:
                    service.on_deliverable_archived(item.id, requested_by=self.user_ids['admin'])
            self.assertEqual(ctx.exception.status, 409, status)
            self.assertEqual(self._snapshot(item.id)['raw'], raw, status)
            items[status] = item
        # worker 仅处理 待移除；不重新创建、不自动重试移除失败/移除中/已移除/已取消
        fake = FakeKnowledgeClient()
        self.assertEqual(self._run_worker(fake), [items['待移除'].id])
        self.assertEqual(fake.create_calls, [])
        self.assertEqual(fake.delete_calls, [
            {'dataset_id': DATASET_ID, 'document_id': 'doc-p'}])
        for status in ('移除失败', '移除中', '已移除', '已取消'):
            self.assertEqual(self._snapshot(items[status].id)['sync']['status'], status)
        self.assertEqual(self._run_worker(fake), [])

    def test_recover_removing_to_pending_only_and_removed_not_restored(self):
        self._enable_auto_env()
        removing = self._new_deliverable()
        self._set_sync(removing.id, {
            'status': '移除中', 'document_id': 'doc-rem1', 'batch': 'b1',
            'remove_attempts': 1, 'removal_reason': 'DELIVERABLE_VOIDED'})
        syncing = self._new_deliverable()
        self._set_sync(syncing.id, {
            'status': '同步中', 'attempts': 1, 'source_kind': 'word',
            'source_file': syncing.word_rel, 'source_file_hash': syncing.word_hash})
        removed = self._new_deliverable()
        self._set_sync(removed.id, {
            'status': '已移除', 'document_id': 'doc-done', 'batch': 'b',
            'removed_at': '2026-12-24T10:00:00Z', 'remove_attempts': 1})
        failed_remove = self._new_deliverable()
        self._set_sync(failed_remove.id, {
            'status': '移除失败', 'document_id': 'doc-rf', 'batch': 'b',
            'remove_error_code': 'DIFY_REMOVE_FAILED', 'last_error': '失败',
            'remove_attempts': 1})
        pending_remove = self._new_deliverable()
        self._set_sync(pending_remove.id, {
            'status': '待移除', 'document_id': 'doc-p', 'batch': 'b'})
        untouched = {x.id: self._snapshot(x.id)['raw']
                     for x in (removed, failed_remove, pending_remove)}
        self.assertEqual(self._recover(), 2)
        rec = self._snapshot(removing.id)['sync']
        self.assertEqual(rec['status'], '待移除')
        self.assertEqual(rec['recovered_from'], '移除中')
        self.assertEqual(rec['recovery_count'], 1)
        self.assertIsNotNone(rec['recovered_at'])
        self.assertEqual(rec['document_id'], 'doc-rem1')
        self.assertEqual(rec['remove_attempts'], 1)
        rec2 = self._snapshot(syncing.id)['sync']
        self.assertEqual(rec2['status'], '待同步')
        self.assertEqual(rec2['recovered_from'], '同步中')
        self.assertEqual(rec2['attempts'], 1)
        for did, raw in untouched.items():
            self.assertEqual(self._snapshot(did)['raw'], raw)
        self.assertEqual(self._recover(), 0)
        # 恢复后的待移除可由 worker 正常删除
        fake = FakeKnowledgeClient()
        self.assertEqual(self._run_worker(fake), [removing.id, pending_remove.id, syncing.id])
        self.assertEqual([c['document_id'] for c in fake.delete_calls],
                         ['doc-rem1', 'doc-p'])
        self.assertEqual(self._snapshot(removing.id)['sync']['status'], '已移除')
        self.assertEqual(self._snapshot(pending_remove.id)['sync']['status'], '已移除')
        self.assertEqual(self._snapshot(syncing.id)['sync']['status'], '已同步')

    def test_worker_processes_removals_before_pending_sync_and_handles_no_doc_removal(self):
        self._enable_auto_env()
        pending_sync = self._new_deliverable()
        self.assertEqual(self._sync(pending_sync.report_id, pending_sync.id).status_code, 202)
        removal_pending = self._new_deliverable()
        self._set_sync(removal_pending.id, {
            'status': '待移除', 'document_id': 'doc-remove-first', 'batch': 'b'})
        no_doc_pending = self._new_deliverable()
        self._set_sync(no_doc_pending.id, {'status': '待移除'})
        fake = FakeKnowledgeClient()
        processed = self._run_worker(fake)
        # 先移除（按 id 升序），再新建/轮询
        self.assertEqual(processed,
                         [removal_pending.id, no_doc_pending.id, pending_sync.id])
        self.assertEqual([c['document_id'] for c in fake.delete_calls],
                         ['doc-remove-first'])
        self.assertEqual(len(fake.create_calls), 1)
        self.assertEqual(self._snapshot(removal_pending.id)['sync']['status'], '已移除')
        no_doc = self._snapshot(no_doc_pending.id)['sync']
        self.assertEqual(no_doc['status'], '已移除')
        self.assertEqual(no_doc.get('remove_note'), 'NO_DOCUMENT_ID')
        self.assertIsNotNone(no_doc['removed_at'])
        self.assertEqual(self._snapshot(pending_sync.id)['sync']['status'], '已同步')


class DeliverableKnowledgePhase2BackfillTest(DeliverableKnowledgeTestBase):
    """C13 Phase 2：历史回填服务（dry-run/apply/跳过/幂等/过滤）。"""

    def _backfill(self, **kwargs):
        from web.services import deliverable_knowledge_service as service

        with self.app.app_context():
            return service.backfill_queue(**kwargs)

    def _build_mix(self):
        cases = {}

        def add(key, sync=None, **kwargs):
            item = self._new_deliverable(**kwargs)
            if sync is not None:
                self._set_sync(item.id, sync)
            cases[key] = item
            return item

        add('no_record')
        add('failed_retry', sync={
            'status': '失败', 'error_code': 'DIFY_REQUEST_REJECTED', 'last_error': '拒绝',
            'retryable': True, 'attempts': 1, 'document_id': None})
        add('failed_repoll', sync={
            'status': '失败', 'error_code': 'INDEXING_ERROR', 'last_error': '旧索引失败',
            'retryable': False, 'attempts': 1, 'document_id': 'doc-repoll', 'batch': 'b-repoll'})
        add('synced', sync={'status': '已同步', 'document_id': 'doc-s', 'batch': 'b-s',
                            'source_file_hash': 'x'})
        add('in_progress', sync={'status': '待同步', 'attempts': 0})
        add('unknown_outcome', sync={
            'status': '失败', 'error_code': 'DIFY_CREATE_OUTCOME_UNKNOWN',
            'create_outcome_unknown': True, 'retryable': False, 'attempts': 1})
        add('source_mismatch', sync={
            'status': '失败', 'error_code': 'SOURCE_CHANGED', 'document_id': 'doc-m',
            'batch': 'b-m', 'retryable': False})
        add('remove_failed', sync={
            'status': '移除失败', 'document_id': 'doc-rf', 'batch': 'b-rf',
            'remove_error_code': 'DIFY_REMOVE_FAILED', 'last_error': '移除失败'})
        add('removed', sync={
            'status': '已移除', 'document_id': 'doc-r', 'batch': 'b-r',
            'removed_at': '2026-12-24T10:00:00Z'})
        add('cancelled', sync={'status': '已取消', 'cancelled_at': '2026-12-24T10:00:00Z'})
        add('voided', status='已废止')
        add('generated', status='已生成')
        missing = add('missing_source')
        os.remove(missing.word_abs)
        return cases

    def test_backfill_dry_run_scans_without_writes_or_network(self):
        from web.services import deliverable_knowledge_service as service

        # setUp 已清空全部 DIFY_* 环境变量：dry-run 不要求开关/配置
        cases = self._build_mix()
        raw_before = {key: self._snapshot(item.id)['raw'] for key, item in cases.items()}
        summary = self._backfill(apply=False)
        self.assertFalse(summary['apply'])
        self.assertEqual(summary['scanned'], len(cases))
        self.assertEqual(summary['queued'], 0)
        self.assertEqual(summary['would_queue'], 3)
        self.assertEqual(summary['skipped'], len(cases) - 3)
        self.assertEqual(summary['queued_ids'], [])
        by_id = {it['deliverable_id']: it for it in summary['items']}
        expected = {
            'no_record': ('queue', 'no_record'),
            'failed_retry': ('queue', 'failed_retry'),
            'failed_repoll': ('queue', 'failed_document_repoll'),
            'synced': ('skip', 'already_synced'),
            'in_progress': ('skip', 'in_progress'),
            'unknown_outcome': ('skip', 'not_retryable'),
            'source_mismatch': ('skip', 'source_mismatch'),
            'remove_failed': ('skip', 'removal_or_cancelled'),
            'removed': ('skip', 'removal_or_cancelled'),
            'cancelled': ('skip', 'removal_or_cancelled'),
            'voided': ('skip', 'voided'),
            'generated': ('skip', 'not_archived'),
            'missing_source': ('skip', 'missing_source'),
        }
        for key, (action, reason) in expected.items():
            item = by_id[cases[key].id]
            self.assertEqual((item['action'], item['reason']), (action, reason), key)
        for key, item in cases.items():
            self.assertEqual(self._snapshot(item.id)['raw'], raw_before[key], key)

    def test_backfill_apply_requires_sync_switch_and_config(self):
        from web.services import deliverable_knowledge_service as service
        from web.services.deliverable_knowledge_service import SyncConfigError

        item = self._new_deliverable()
        with self.assertRaises(SyncConfigError):
            self._backfill(apply=True)
        self.assertIsNone(self._snapshot(item.id)['sync'])
        # sync 开启但配置缺失（无 Key）→ 拒绝，不写库
        self._enable_env(**{ENV_API_KEY: None})
        with self.assertRaises(SyncConfigError):
            self._backfill(apply=True)
        self.assertIsNone(self._snapshot(item.id)['sync'])
        # 只开 sync、不开启 auto：显式回填可用（不受 auto 开关限制）
        self._enable_env()
        self.assertNotIn(ENV_AUTO, os.environ)
        summary = self._backfill(apply=True, requested_by=self.user_ids['admin'])
        self.assertTrue(summary['apply'])
        self.assertEqual(summary['queued'], 1)
        self.assertEqual(summary['queued_ids'], [item.id])
        sync = self._snapshot(item.id)['sync']
        self.assertEqual(sync['status'], '待同步')
        self.assertEqual(sync['requested_by'], self.user_ids['admin'])
        self.assertEqual(sync['source_file_hash'], item.word_hash)
        self.assertEqual(self._snapshot(item.id)['status'], '已归档')
        self.assertEqual(self._snapshot(item.id)['report_status'], '已完成')

    def test_backfill_apply_only_eligible_and_is_idempotent(self):
        from web.ai_models import AiTask
        from web.services import deliverable_knowledge_service as service

        cases = self._build_mix()
        raw_before = {key: self._snapshot(item.id)['raw'] for key, item in cases.items()}
        self._enable_env()  # sync=1, auto 未开启
        summary = self._backfill(apply=True)
        self.assertEqual(summary['scanned'], len(cases))
        self.assertEqual(summary['queued'], 3)
        self.assertEqual(summary['would_queue'], 3)
        self.assertEqual(summary['skipped'], len(cases) - 3)
        self.assertEqual(summary['queued_ids'],
                         [cases['no_record'].id, cases['failed_retry'].id,
                          cases['failed_repoll'].id])
        no_record = self._snapshot(cases['no_record'].id)['sync']
        self.assertEqual(no_record['status'], '待同步')
        self.assertEqual(self._snapshot(cases['no_record'].id)['status'], '已归档')
        retry = self._snapshot(cases['failed_retry'].id)['sync']
        self.assertEqual(retry['status'], '待同步')
        self.assertEqual(retry['attempts'], 1)
        self.assertIsNone(retry['error_code'])
        self.assertEqual(retry['source_file_hash'], cases['failed_retry'].word_hash)
        repoll = self._snapshot(cases['failed_repoll'].id)['sync']
        self.assertEqual(repoll['status'], '索引中')
        self.assertEqual(repoll['document_id'], 'doc-repoll')
        self.assertEqual(repoll['batch'], 'b-repoll')
        self.assertIsNone(repoll['last_error'])
        self.assertIsNone(repoll['error_code'])
        # 非候选记录原文完全不变
        for key, item in cases.items():
            if key in ('no_record', 'failed_retry', 'failed_repoll'):
                continue
            self.assertEqual(self._snapshot(item.id)['raw'], raw_before[key], key)
        with self.app.app_context():
            self.assertEqual(AiTask.query.count(), 0)
        # 幂等：再次 apply 无新增入队、全部跳过、不改写
        raw_after = {key: self._snapshot(item.id)['raw'] for key, item in cases.items()}
        summary2 = self._backfill(apply=True)
        self.assertEqual(summary2['queued'], 0)
        self.assertEqual(summary2['would_queue'], 0)
        self.assertEqual(summary2['skipped'], len(cases))
        self.assertEqual(summary2['queued_ids'], [])
        by_id2 = {it['deliverable_id']: it for it in summary2['items']}
        for key in ('no_record', 'failed_retry', 'failed_repoll'):
            self.assertEqual(by_id2[cases[key].id]['reason'], 'in_progress', key)
        for key, item in cases.items():
            self.assertEqual(self._snapshot(item.id)['raw'], raw_after[key], key)
        # 已废止/已生成业务状态与文件不受回填影响
        self.assertEqual(self._snapshot(cases['voided'].id)['status'], '已废止')
        self.assertEqual(self._snapshot(cases['generated'].id)['status'], '已生成')
        self.assertTrue(os.path.isfile(cases['no_record'].word_abs))
        self.assertTrue(os.path.isfile(cases['voided'].word_abs))

    def test_backfill_respects_report_and_project_filters(self):
        from web.services import deliverable_knowledge_service as service

        self._enable_env()
        report_a = self._new_report('回填过滤A')
        report_b = self._new_report('回填过滤B')
        item_a = self._new_deliverable(report_id=report_a)
        item_b = self._new_deliverable(report_id=report_b)
        dry = self._backfill(apply=False, report_id=report_a)
        self.assertEqual(dry['scanned'], 1)
        self.assertEqual(dry['would_queue'], 1)
        self.assertEqual([it['deliverable_id'] for it in dry['items']], [item_a.id])
        applied_b = self._backfill(apply=True, report_id=report_b)
        self.assertEqual(applied_b['queued'], 1)
        self.assertEqual(applied_b['queued_ids'], [item_b.id])
        self.assertIsNone(self._snapshot(item_a.id)['sync'])
        self.assertEqual(self._snapshot(item_b.id)['sync']['status'], '待同步')
        applied_p = self._backfill(apply=True, project_id=self.project_id)
        self.assertEqual(applied_p['scanned'], 2)
        self.assertEqual(applied_p['queued'], 1)
        self.assertEqual(applied_p['queued_ids'], [item_a.id])


class DeliverableKnowledgePhase2UiCliTest(unittest.TestCase):
    """C13 Phase 2：工作区静态资产断言 + CLI --help 轻量验证（不联网/不读真实密钥）。"""

    def test_workspace_assets_expose_removal_states_and_admin_retry_button(self):
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(base, 'web', 'static', 'js', 'report_workspace.js'),
                  'r', encoding='utf-8') as handle:
            js = handle.read()
        with open(os.path.join(base, 'web', 'templates', 'report_workspace.html'),
                  'r', encoding='utf-8') as handle:
            html = handle.read()
        for token in ('待移除', '移除中', '已移除', '移除失败', '重试移除知识库文档',
                      '/knowledge/remove-retry', 'retryRemoveDeliverable',
                      'rw-remove-retry-btn'):
            self.assertIn(token, js)
        self.assertIn("report_workspace.js') }}?v=20261224d", html)
        self.assertIn("report_workspace.css') }}?v=20261224d", html)
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write'):
            self.assertNotIn(forbidden, js)
        self.assertNotRegex(html, r'\son(click|change|submit|input)=')
        self.assertNotRegex(html, r'\b(alert|prompt|confirm)\s*\(')

    def test_backfill_cli_help_without_services_or_secrets(self):
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        script = os.path.join(base, 'scripts', 'c13_backfill_deliverable_knowledge.py')
        env = dict(os.environ)
        for key in ALL_ENV_KEYS:
            env.pop(key, None)
        completed = subprocess.run(
            [sys.executable, script, '--help'], capture_output=True, text=True,
            timeout=30, cwd=base, env=env)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = completed.stdout
        for token in ('--dry-run', '--apply', '--project-id', '--report-id'):
            self.assertIn(token, output)
        self.assertNotIn(FAKE_KEY, output)
        self.assertNotIn(FAKE_KEY, completed.stderr)


class DifyKnowledgeDeleteClientContractTest(unittest.TestCase):
    """C13 Phase 2：Dify DELETE 文档契约（204/404 成功、401/403/5xx/超时失败、脱敏）。"""

    class _FakeResponse:
        def __init__(self, status=204, raw=b''):
            self.status = status
            self._raw = raw

        def read(self):
            return self._raw

        def getcode(self):
            return self.status

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def test_delete_contract_success_404_and_error_mapping(self):
        from web.services import dify_knowledge_client as module
        from web.services.dify_knowledge_client import DifyKnowledgeClient, DifyKnowledgeError

        key = 'unit-key-' + secrets.token_hex(8)
        client = DifyKnowledgeClient('http://dify.example/v1', 'ds-42', key, timeout=7)
        captured = []

        def fake_urlopen(request, timeout=None):
            captured.append({
                'url': request.full_url, 'method': request.get_method(),
                'headers': dict(request.header_items()), 'body': request.data,
                'timeout': timeout})
            return self._FakeResponse(204)

        with patch.object(module.urllib.request, 'urlopen', side_effect=fake_urlopen):
            result = client.delete_document('ds-42', 'doc-1 /x')
        self.assertEqual(result, {'removed': True, 'already_absent': False})
        call = captured[0]
        self.assertEqual(call['method'], 'DELETE')
        self.assertEqual(call['url'],
                         'http://dify.example/v1/datasets/ds-42/documents/doc-1%20%2Fx')
        headers = {k.lower(): v for k, v in call['headers'].items()}
        self.assertEqual(headers.get('authorization'), 'Bearer ' + key)
        self.assertIsNone(call['body'])
        self.assertEqual(call['timeout'], 7.0)
        # 404：文档已不存在，仍按成功返回
        secret_body = ('response body ' + key).encode('utf-8')
        not_found = urllib.error.HTTPError(
            'http://dify.example/x', 404, 'Not Found', {}, io.BytesIO(secret_body))
        with patch.object(module.urllib.request, 'urlopen', side_effect=not_found):
            result = client.delete_document('ds-42', 'doc-missing')
        self.assertEqual(result, {'removed': True, 'already_absent': True})
        # 错误映射：可重试标记 + 不泄漏 Key/响应体
        cases = [
            (urllib.error.HTTPError('http://x', 401, 'Unauthorized', {},
                                    io.BytesIO(secret_body)),
             'DIFY_REMOVE_AUTH_FAILED', 401),
            (urllib.error.HTTPError('http://x', 403, 'Forbidden', {},
                                    io.BytesIO(secret_body)),
             'DIFY_REMOVE_AUTH_FAILED', 403),
            (urllib.error.HTTPError('http://x', 429, 'Too Many', {},
                                    io.BytesIO(secret_body)),
             'DIFY_REMOVE_REJECTED', 429),
            (urllib.error.HTTPError('http://x', 500, 'Server Error', {},
                                    io.BytesIO(secret_body)),
             'DIFY_REMOVE_FAILED', 500),
            (urllib.error.HTTPError('http://x', 503, 'Unavailable', {},
                                    io.BytesIO(secret_body)),
             'DIFY_REMOVE_FAILED', 503),
            (urllib.error.URLError('dns fail ' + key), 'DIFY_REMOVE_NETWORK_ERROR', None),
            (TimeoutError('timed out ' + key), 'DIFY_REMOVE_NETWORK_ERROR', None),
        ]
        for error, expected_code, expected_status in cases:
            with patch.object(module.urllib.request, 'urlopen', side_effect=error):
                with self.assertRaises(DifyKnowledgeError) as ctx:
                    client.delete_document('ds-42', 'doc-1')
            exc = ctx.exception
            self.assertEqual(exc.code, expected_code)
            self.assertEqual(exc.http_status, expected_status)
            self.assertTrue(exc.retryable)
            self.assertNotIn(key, str(exc))
            self.assertNotIn(key, exc.message)
            self.assertNotIn('response body', exc.message)
        self.assertNotIn(key, repr(client))
        self.assertNotIn(key, str(client))
        # 缺少 dataset/document 标识：明确失败且不触达网络
        with patch.object(module.urllib.request, 'urlopen',
                          side_effect=AssertionError('不应发起请求')):
            with self.assertRaises(DifyKnowledgeError) as ctx:
                client.delete_document('', 'doc-1')
        self.assertEqual(ctx.exception.code, 'DIFY_RESPONSE_INVALID')


if __name__ == '__main__':
    unittest.main()

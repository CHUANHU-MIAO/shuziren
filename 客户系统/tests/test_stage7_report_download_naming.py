"""阶段 7：正式成果 Word/PDF 下载文件名测试。

需求（2026-12-25）：下载名统一为
    YYYYMMDD-HHMM + 项目名称 + 报告类型 + .docx/.pdf
不含报告/成果内部编号或版本号；不安全字符替换为下划线。

覆盖：
1. Word 下载（Flask test_client + 临时 SQLite）：Content-Disposition 含
   filename*=UTF-8'' 与 20261225-1015 磁县中心敬老院...可行性研究报告.docx 编码名；
2. PDF 下载：同样命名规则与 .pdf 后缀；用临时合成 PDF 文件验证路由命名
   （不依赖本机 LibreOffice，不触碰生产文件）；
3. 命名辅助函数：自定义 report_type、缺失字段回退（report_name / 可行性研究报告）、
   文件系统与 Content-Disposition 不安全字符/控制字符替换。
"""

import datetime
import os
import re
import secrets
import tempfile
import unittest
from types import SimpleNamespace
from urllib.parse import quote, unquote

from web.blueprints.ai_reports import _deliverable_download_name, _download_name_part


CRED = {
    'initial_password': 'Dl7-' + secrets.token_urlsafe(18),
    'secret_key': secrets.token_urlsafe(32),
    'token': 'svc-' + secrets.token_urlsafe(24),
}


class DeliverableDownloadNamingTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-dlname-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_TASK_RETRY_BACKOFF_SECONDS',
            'AI_TASK_MAX_RETRIES', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + cls._tempdir.name.replace('\\', '/') + '/dlname.db')
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = 'Dl7Init-' + secrets.token_urlsafe(12)
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_TASK_RETRY_BACKOFF_SECONDS = 0
        Config.AI_TASK_MAX_RETRIES = 2
        Config.AI_SERVICE_TOKEN = CRED['token']

        from web.app import create_app
        from web.extensions import db
        from web.models import Project, User
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()
        with cls.app.app_context():
            user = User(username='dlname-engineer', role='engineer')
            user.set_password(CRED['initial_password'])
            user.last_active_time = datetime.datetime.utcnow()
            db.session.add(user)
            db.session.commit()
            cls.user_id = user.id
            project = Project(
                name='磁县中心敬老院消防安全及护理能力提升项目',
                user_id=user.id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.project_id = project.id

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

    def setUp(self):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={
            'username': 'dlname-engineer', 'password': CRED['initial_password']})
        self.assertIn(resp.status_code, (200, 302))

    def _new_report(self, name, report_type=None):
        payload = {'report_name': name}
        if report_type is not None:
            payload['report_type'] = report_type
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json=payload)
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        return resp.get_json()['data']['id']

    def _leaf_sections(self, report_id):
        resp = self.client.get('/api/ai/reports/%d' % report_id)
        self.assertEqual(resp.status_code, 200)
        tree = resp.get_json()['data']['sections']
        leaves = []
        for chapter in tree:
            children = chapter.get('children') or []
            if children:
                leaves.extend(child['id'] for child in children)
            else:
                leaves.append(chapter['id'])
        self.assertTrue(leaves)
        return leaves

    def _approve_all(self, report_id):
        refs = [{'type': 'fact', 'ref_id': 1, 'label': '项目基础信息表'}]
        for section_id in self._leaf_sections(report_id):
            resp = self.client.post('/api/ai/sections/%d/versions' % section_id, json={
                'content': '## 测试小节\n下载命名验证正文。',
                'source_reference': refs,
            })
            self.assertEqual(resp.status_code, 201)
            version_id = resp.get_json()['data']['id']
            resp = self.client.post('/api/ai/sections/%d/status' % section_id,
                                    json={'section_status': '待人工审核'})
            self.assertEqual(resp.status_code, 200)
            resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                    % (section_id, version_id),
                                    json={'review_result': '通过',
                                          'review_comment': '下载命名测试'})
            self.assertEqual(resp.status_code, 200)

    def _generate(self, report_id):
        resp = self.client.post('/api/ai/reports/%d/deliverables' % report_id,
                                json={'note': '下载命名验证'})
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        return resp.get_json()['data']

    def _assert_named_download(self, disposition, suffix, suffix_after_stamp):
        self.assertTrue(disposition.lower().startswith('attachment'), disposition)
        self.assertIn("filename*=UTF-8''", disposition)
        encoded = disposition.split("filename*=UTF-8''", 1)[1].split(';', 1)[0]
        decoded = unquote(encoded)
        pattern = r'^\d{8}-\d{4}' + re.escape(suffix_after_stamp) + re.escape(suffix) + r'$'
        self.assertRegex(decoded, pattern)
        self.assertNotRegex(decoded, r'(^|-)report-|-[0-9]+-正式版|V\d+\.\d+')
        self.assertNotIn('V1.0', disposition)
        self.assertIn(quote(decoded, safe=''), disposition)
        return decoded

    def test_word_download_uses_new_name(self):
        report_id = self._new_report('Word 下载命名验证报告')
        self._approve_all(report_id)
        deliverable = self._generate(report_id)
        before = datetime.datetime.now().strftime('%Y%m%d-%H%M')
        resp = self.client.get('/api/ai/reports/%d/deliverables/%d/download'
                               % (report_id, deliverable['id']))
        after = datetime.datetime.now().strftime('%Y%m%d-%H%M')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers['Content-Type'],
                         'application/vnd.openxmlformats-officedocument'
                         '.wordprocessingml.document')
        self.assertTrue(resp.data[:2] == b'PK')
        decoded = self._assert_named_download(
            resp.headers.get('Content-Disposition', ''),
            '.docx', '磁县中心敬老院消防安全及护理能力提升项目可行性研究报告')
        self.assertIn(decoded[:13], {before, after}, decoded)
        self.assertNotIn('%s-正式版' % report_id, resp.headers['Content-Disposition'])
        self.assertNotIn(quote(deliverable['deliverable_code'], safe=''),
                         resp.headers['Content-Disposition'])

    def test_pdf_download_uses_new_name(self):
        report_id = self._new_report('PDF 下载命名验证报告')
        self._approve_all(report_id)
        deliverable = self._generate(report_id)
        # 临时合成 PDF 文件并登记 pdf_path，避免依赖本机 LibreOffice；不改成果内容
        import json as _json
        from web.config import Config
        from web.extensions import db
        from web.report_models import ReportDeliverable
        relative = os.path.splitext(deliverable['word_path'])[0] + '.pdf'
        absolute = os.path.join(Config.BASEDIR, 'instance', 'deliverables', relative)
        os.makedirs(os.path.dirname(absolute), exist_ok=True)
        with open(absolute, 'wb') as handle:
            handle.write(b'%PDF-1.4\n% synthetic download-name test\n')
        with self.app.app_context():
            row = db.session.get(ReportDeliverable, deliverable['id'])
            row.pdf_path = relative
            log = _json.loads(row.generation_log or '{}')
            log['pdf_file'] = relative
            row.generation_log = _json.dumps(log, ensure_ascii=False)
            db.session.commit()
        before = datetime.datetime.now().strftime('%Y%m%d-%H%M')
        resp = self.client.get('/api/ai/reports/%d/deliverables/%d/pdf/download'
                               % (report_id, deliverable['id']))
        after = datetime.datetime.now().strftime('%Y%m%d-%H%M')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers['Content-Type'], 'application/pdf')
        self.assertTrue(resp.data.startswith(b'%PDF'))
        decoded = self._assert_named_download(
            resp.headers.get('Content-Disposition', ''),
            '.pdf', '磁县中心敬老院消防安全及护理能力提升项目可行性研究报告')
        self.assertIn(decoded[:13], {before, after}, decoded)
        self.assertNotIn(deliverable['deliverable_code'],
                         resp.headers['Content-Disposition'])

    def test_download_name_uses_report_type_and_fallbacks(self):
        report = SimpleNamespace(report_name='备用报告名', report_type='项目申请报告')
        project = SimpleNamespace(name='磁县中心敬老院消防安全及护理能力提升项目')
        name = _deliverable_download_name(report, project, 'docx')
        self.assertRegex(name, r'^\d{8}-\d{4}磁县中心敬老院消防安全及护理能力提升项目'
                               r'项目申请报告\.docx$')

        # 项目名缺失 -> 报告名兜底；报告类型缺失 -> 可行性研究报告
        name = _deliverable_download_name(
            SimpleNamespace(report_name='备用报告名', report_type=''), None, 'pdf')
        self.assertRegex(name, r'^\d{8}-\d{4}备用报告名可行性研究报告\.pdf$')

        name = _deliverable_download_name(
            SimpleNamespace(report_name='', report_type=''), None, 'pdf')
        self.assertRegex(name, r'^\d{8}-\d{4}项目可行性研究报告\.pdf$')

    def test_download_name_sanitizes_unsafe_and_control_chars(self):
        self.assertEqual(_download_name_part('磁县/中心:敬老院*?"<>|项目'),
                         '磁县_中心_敬老院______项目')
        self.assertEqual(_download_name_part('磁县\n敬老院\t项目\r'), '磁县_敬老院_项目')
        self.assertEqual(_download_name_part('  磁县敬老院.  '), '磁县敬老院')
        name = _deliverable_download_name(
            SimpleNamespace(report_name='备用', report_type='可行性研究报告'),
            SimpleNamespace(name='磁县/中心:敬老院*?"<>|项目'), 'docx')
        self.assertRegex(name, r'^\d{8}-\d{4}磁县_中心_敬老院______项目可行性研究报告\.docx$')
        self.assertNotRegex(name, r'[\\/:*?"<>|\x00-\x1f\x7f]')


if __name__ == '__main__':
    unittest.main()

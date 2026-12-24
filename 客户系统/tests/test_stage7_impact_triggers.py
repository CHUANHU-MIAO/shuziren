"""阶段 5 C9-2：资料上传/替换、计算记录新增/确认的自动影响触发测试。

覆盖：
1. 资料同名上传/替换 → 旧同名 Attachment 依赖标记「可能受影响」并生成通知；
   不同文件名、其它项目的依赖不被误标；
2. 无依赖上传正常；mark_impacted 抛异常时上传仍成功且 Attachment/Log 已落库；
   未选择文件（uploaded_count=0）不触发；
3. 计算记录新增（服务 API）→ 同项目同引擎旧记录依赖标记；不同引擎/其它项目
   不被误标；幂等命中不重复触发；失败/非法请求不触发；触发后无新 AI 任务、
   章节状态/正文/报告状态不变；project_id 为空时不跨项目扫描；
4. 计算记录人工确认 → 创建者/管理员成功并标记依赖；非创建者 403 不标记；
   重复确认/无需确认/404 不触发；mark_impacted 抛异常时确认仍 200 且已保存。

安全说明：所有凭据运行时随机生成，源码不含凭据字面量；临时目录 + Config
备份恢复；全部使用合成数据，不触碰真实数据库/上传目录/客户资料。
"""

import datetime
import io
import os
import secrets
import tempfile
import unittest
from unittest import mock


def _make_test_credentials():
    return {
        'token': 'svc-' + secrets.token_urlsafe(24),
        'initial_password': 'Trg-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
        'service_id': 'svc-trigger-' + secrets.token_hex(4),
    }


CRED = _make_test_credentials()


class ImpactTriggersTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-triggers-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        test_db = os.path.join(cls._tempdir.name, 'triggers.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + test_db
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = CRED['initial_password']
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = CRED['token']
        Config.AI_SERVICE_ID = CRED['service_id']

        from web.app import create_app
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

        from web.extensions import db
        from web.models import Project, User
        with cls.app.app_context():
            users = {}
            for role in ('admin', 'engineer', 'engineer2', 'visitor'):
                user = User.query.filter_by(username='trg-%s' % role).first()
                if user is None:
                    user = User(
                        username='trg-%s' % role,
                        role='visitor' if role == 'visitor' else (
                            'engineer' if role.startswith('engineer') else 'admin'),
                    )
                    user.set_password(CRED['initial_password'])
                    user.last_active_time = datetime.datetime.utcnow()
                    db.session.add(user)
                    db.session.commit()
                users[role] = user
            project_a = Project(name='C9-2 影响触发测试项目A',
                                user_id=users['engineer'].id, is_valid=1)
            project_b = Project(name='C9-2 影响触发测试项目B',
                                user_id=users['engineer2'].id, is_valid=1)
            db.session.add_all([project_a, project_b])
            db.session.commit()
            cls.project_a_id = project_a.id
            cls.project_b_id = project_b.id
            cls.owner_id = users['engineer'].id
            cls.owner2_id = users['engineer2'].id
            cls.admin_id = users['admin'].id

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

    # ---- 夹具辅助 ----

    def _login_as(self, role):
        self.client.get('/auth/logout')
        self.client.post('/auth/login', data={
            'username': 'trg-%s' % role,
            'password': CRED['initial_password'],
        })

    def _headers(self):
        return {'Authorization': 'Bearer %s' % CRED['token'],
                'Content-Type': 'application/json'}

    def _make_section(self, project_id, report_name, role='engineer'):
        self._login_as(role)
        resp = self.client.post('/api/ai/projects/%d/reports' % project_id,
                                json={'report_name': report_name})
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        report_id = resp.get_json()['data']['id']
        sections = self.client.get('/api/ai/reports/%d' % report_id).get_json()['data']['sections']
        section_id = sections[0]['children'][0]['id']
        return section_id, report_id

    def _add_dep(self, section_id, data_type, data_ref_id):
        from web.services import report_review_service
        with self.app.app_context():
            dep = report_review_service.add_dependency(section_id, {
                'data_type': data_type, 'data_ref_id': data_ref_id})
            return dep.id

    def _dep_status(self, dep_id):
        from web.report_models import SectionDataDependency
        with self.app.app_context():
            return SectionDataDependency.query.get(dep_id).impact_status

    def _notification_count(self, user_id):
        from web.notification_models import Notification
        with self.app.app_context():
            return Notification.query.filter_by(
                user_id=user_id, category='依赖影响').count()

    def _upload(self, project_id, filename, content, role='engineer'):
        self._login_as(role)
        return self.client.post(
            '/files/upload/%d' % project_id,
            data={'files': (io.BytesIO(content), filename)},
            content_type='multipart/form-data')

    def _service_post(self, engine, payload):
        return self.client.post('/api/service/calculations/%s' % engine,
                                json=payload, headers=self._headers())

    # ---- 资料上传/替换 ----

    def test_file_replace_marks_dependency_and_notifies(self):
        from web.ai_models import AiTask
        from web.models import Attachment, Log
        from web.notification_models import Notification
        from web.report_models import (
            Report, ReportSection, ReportSectionVersion, SectionDataDependency,
        )

        section_id, report_id = self._make_section(self.project_a_id, 'C9-2 文件替换报告')

        # 首次上传 plan.pdf → 取得旧 Attachment id 并登记 file 依赖
        resp = self._upload(self.project_a_id, 'plan.pdf', b'old-content')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/project/detail/%d' % self.project_a_id, resp.headers['Location'])
        with self.app.app_context():
            old_rows = Attachment.query.filter_by(
                project_id=self.project_a_id, filename='plan.pdf').all()
            self.assertEqual(len(old_rows), 1)
            old_id = old_rows[0].id
        dep_plan = self._add_dep(section_id, 'file', old_id)

        # 同项目不同文件名的依赖（不应被误标）
        with self.app.app_context():
            from web.extensions import db
            other_att = Attachment(project_id=self.project_a_id, filename='other.pdf',
                                   save_name='other.pdf')
            db.session.add(other_att)
            db.session.commit()
            other_id = other_att.id
        dep_other = self._add_dep(section_id, 'file', other_id)

        # 另一个项目的同名文件依赖（不应被误标）
        section_b, _ = self._make_section(self.project_b_id, 'C9-2 文件替换报告B', role='engineer2')
        with self.app.app_context():
            from web.extensions import db
            b_att = Attachment(project_id=self.project_b_id, filename='plan.pdf',
                               save_name='plan.pdf')
            db.session.add(b_att)
            db.session.commit()
            b_att_id = b_att.id
        dep_b = self._add_dep(section_b, 'file', b_att_id)

        with self.app.app_context():
            before_notify = Notification.query.filter_by(
                user_id=self.owner_id, category='依赖影响').count()
            before_tasks = AiTask.query.count()
            before_section = ReportSection.query.get(section_id)
            before_section_status = before_section.section_status
            before_version_id = before_section.current_version_id
            before_report_status = Report.query.get(report_id).report_status
            before_versions = ReportSectionVersion.query.filter_by(section_id=section_id).count()

        # 再次上传同名 plan.pdf（替换）
        resp = self._upload(self.project_a_id, 'plan.pdf', b'new-content')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/project/detail/%d' % self.project_a_id, resp.headers['Location'])

        with self.app.app_context():
            rows = Attachment.query.filter_by(
                project_id=self.project_a_id, filename='plan.pdf').all()
            self.assertEqual(len(rows), 2)
            self.assertTrue(any(row.id != old_id for row in rows))
        # 上传流程/落库正常，磁盘内容为替换后的新文件
        from flask import current_app
        with self.app.app_context():
            upload_folder = current_app.config['UPLOAD_FOLDER']
            saved_path = os.path.join(upload_folder, str(self.project_a_id), 'plan.pdf')
            with open(saved_path, 'rb') as handle:
                self.assertEqual(handle.read(), b'new-content')
            self.assertEqual(Log.query.filter_by(
                project_id=self.project_a_id, content='上传了文件: plan.pdf').count(), 2)

        # 依赖状态：plan.pdf 旧记录 → 可能受影响；其它文件名/其它项目不被误标
        self.assertEqual(self._dep_status(dep_plan), '可能受影响')
        self.assertEqual(self._dep_status(dep_other), '无影响')
        self.assertEqual(self._dep_status(dep_b), '无影响')
        with self.app.app_context():
            dep = SectionDataDependency.query.get(dep_plan)
            self.assertIsNotNone(dep.marked_at)
            self.assertIn('plan.pdf', dep.impact_note)
            self.assertIn('上传或替换', dep.impact_note)

        # 通知生成：收件人=项目创建者；内容/深链沿用既有实现
        with self.app.app_context():
            self.assertEqual(Notification.query.filter_by(
                user_id=self.owner_id, category='依赖影响').count(), before_notify + 1)
            latest = Notification.query.filter_by(
                user_id=self.owner_id, category='依赖影响').order_by(Notification.id.desc()).first()
            self.assertEqual(latest.project_id, self.project_a_id)
            self.assertIn('可能受影响', latest.title)
            self.assertIn('plan.pdf', latest.content)
            self.assertEqual(latest.link_ref, '/project/%d/report/%d#sec-%d' % (
                self.project_a_id, report_id, section_id))
            # 不自动建任务、不改章节状态/正文/报告状态
            self.assertEqual(AiTask.query.count(), before_tasks)
            section = ReportSection.query.get(section_id)
            self.assertEqual(section.section_status, before_section_status)
            self.assertEqual(section.current_version_id, before_version_id)
            self.assertEqual(Report.query.get(report_id).report_status, before_report_status)
            self.assertEqual(ReportSectionVersion.query.filter_by(
                section_id=section_id).count(), before_versions)

    def test_upload_without_dependency_and_failure_isolation(self):
        from web.models import Attachment, Log

        # 无依赖上传仍成功
        resp = self._upload(self.project_a_id, 'nodep.pdf', b'x1')
        self.assertEqual(resp.status_code, 302)
        with self.app.app_context():
            self.assertEqual(Attachment.query.filter_by(
                project_id=self.project_a_id, filename='nodep.pdf').count(), 1)
            att_id = Attachment.query.filter_by(
                project_id=self.project_a_id, filename='nodep.pdf').first().id
            self.assertEqual(Log.query.filter_by(
                project_id=self.project_a_id, content='上传了文件: nodep.pdf').count(), 1)

        section_id, _ = self._make_section(self.project_a_id, 'C9-2 上传异常隔离报告')
        dep_id = self._add_dep(section_id, 'file', att_id)

        # mark_impacted 抛异常：上传仍 302 成功，Attachment/Log 落库，依赖保持无影响
        with mock.patch('web.services.report_review_service.mark_impacted',
                        side_effect=RuntimeError('模拟影响标记失败')):
            resp = self._upload(self.project_a_id, 'nodep.pdf', b'x2')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/project/detail/%d' % self.project_a_id, resp.headers['Location'])
        with self.app.app_context():
            self.assertEqual(Attachment.query.filter_by(
                project_id=self.project_a_id, filename='nodep.pdf').count(), 2)
            self.assertEqual(Log.query.filter_by(
                project_id=self.project_a_id, content='上传了文件: nodep.pdf').count(), 2)
        self.assertEqual(self._dep_status(dep_id), '无影响')

    def test_upload_empty_selection_does_not_trigger(self):
        self._login_as('engineer')
        with mock.patch('web.services.report_review_service.mark_impacted') as fake:
            # 未提交任何文件字段（无选择）
            resp = self.client.post('/files/upload/%d' % self.project_a_id,
                                    data={}, content_type='multipart/form-data')
            self.assertEqual(resp.status_code, 302)
            # 提交空文件名（uploaded_count=0）
            resp = self.client.post(
                '/files/upload/%d' % self.project_a_id,
                data={'files': (io.BytesIO(b''), '')},
                content_type='multipart/form-data')
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(fake.call_count, 0)

    # ---- 计算记录新增 ----

    def test_calculation_new_marks_same_project_same_engine(self):
        from web.ai_models import AiTask
        from web.calc_models import CalculationRecord
        from web.notification_models import Notification
        from web.report_models import (
            Report, ReportSection, ReportSectionVersion, SectionDataDependency,
        )

        section_id, report_id = self._make_section(self.project_a_id, 'C9-2 计算新增报告')

        # 旧投资计算记录（同项目同引擎）
        old_resp = self._service_post('investment', {
            'engineering_total': 5000, 'engineering_total_unit': 'wan',
            'project_id': self.project_a_id})
        self.assertEqual(old_resp.status_code, 200)
        old_id = old_resp.get_json()['data']['id']
        dep_old = self._add_dep(section_id, 'calculation', old_id)

        # 同项目不同引擎（财务成功记录）
        fin_resp = self._service_post('finance', {
            'cash_flows': [-1000, 400, 400, 400], 'cash_flows_unit': 'wan',
            'discount_rate': 0.06, 'project_id': self.project_a_id})
        self.assertEqual(fin_resp.status_code, 200)
        fin_id = fin_resp.get_json()['data']['id']
        dep_fin = self._add_dep(section_id, 'calculation', fin_id)

        # 其它项目同引擎记录（不应被 A 项目触发误标）
        other_resp = self._service_post('investment', {
            'engineering_total': 3000, 'engineering_total_unit': 'wan',
            'project_id': self.project_b_id})
        self.assertEqual(other_resp.status_code, 200)
        other_id = other_resp.get_json()['data']['id']
        dep_other = self._add_dep(section_id, 'calculation', other_id)

        with self.app.app_context():
            before_notify = Notification.query.filter_by(
                user_id=self.owner_id, category='依赖影响').count()
            before_tasks = AiTask.query.count()
            before_section = ReportSection.query.get(section_id)
            before_status = before_section.section_status
            before_version = before_section.current_version_id
            before_report_status = Report.query.get(report_id).report_status
            before_versions = ReportSectionVersion.query.filter_by(section_id=section_id).count()

        key = 'trg-new-' + secrets.token_hex(6)
        payload = {'engineering_total': 6000, 'engineering_total_unit': 'wan',
                   'project_id': self.project_a_id, 'idempotency_key': key}
        resp = self._service_post('investment', payload)
        self.assertEqual(resp.status_code, 200)
        new_id = resp.get_json()['data']['id']
        self.assertNotEqual(new_id, old_id)

        # 同项目同引擎旧记录依赖 → 可能受影响；不同引擎/其它项目不被误标
        self.assertEqual(self._dep_status(dep_old), '可能受影响')
        self.assertEqual(self._dep_status(dep_fin), '无影响')
        self.assertEqual(self._dep_status(dep_other), '无影响')
        with self.app.app_context():
            dep = SectionDataDependency.query.get(dep_old)
            self.assertIn('计算记录已新增', dep.impact_note)
            self.assertIn('investment', dep.impact_note)
            self.assertIn('#%d' % new_id, dep.impact_note)
            # 仅生成一条通知（同一批 id 一次调用，收件人去重）
            self.assertEqual(Notification.query.filter_by(
                user_id=self.owner_id, category='依赖影响').count(), before_notify + 1)
            latest = Notification.query.filter_by(
                user_id=self.owner_id, category='依赖影响').order_by(Notification.id.desc()).first()
            self.assertEqual(latest.project_id, self.project_a_id)
            self.assertIn('可能受影响', latest.title)
            self.assertIn('计算记录已新增', latest.content)
            self.assertEqual(latest.link_ref, '/project/%d/report/%d#sec-%d' % (
                self.project_a_id, report_id, section_id))
            # 触发不自动建 AI 任务、不改章节状态/正文/报告状态
            self.assertEqual(AiTask.query.count(), before_tasks)
            section = ReportSection.query.get(section_id)
            self.assertEqual(section.section_status, before_status)
            self.assertEqual(section.current_version_id, before_version)
            self.assertEqual(Report.query.get(report_id).report_status, before_report_status)
            self.assertEqual(ReportSectionVersion.query.filter_by(
                section_id=section_id).count(), before_versions)

        # 幂等重复同 key：不再触发（即使人工把依赖改回无影响）
        with self.app.app_context():
            from web.extensions import db
            dep = SectionDataDependency.query.get(dep_old)
            dep.impact_status = '无影响'
            dep.impact_note = '人工确认无影响'
            db.session.commit()
            before_notify2 = Notification.query.filter_by(
                user_id=self.owner_id, category='依赖影响').count()
            record_count = CalculationRecord.query.filter_by(
                project_id=self.project_a_id, engine='investment').count()
        repeat = self._service_post('investment', payload)
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(repeat.get_json()['data']['id'], new_id)
        self.assertEqual(self._dep_status(dep_old), '无影响')
        with self.app.app_context():
            self.assertEqual(Notification.query.filter_by(
                user_id=self.owner_id, category='依赖影响').count(), before_notify2)
            self.assertEqual(CalculationRecord.query.filter_by(
                project_id=self.project_a_id, engine='investment').count(), record_count)

    def test_calculation_failed_or_invalid_does_not_trigger(self):
        from web.calc_models import CalculationRecord

        section_id, _ = self._make_section(self.project_a_id, 'C9-2 计算失败不触发报告')
        ok = self._service_post('investment', {
            'engineering_total': 4000, 'engineering_total_unit': 'wan',
            'project_id': self.project_a_id})
        self.assertEqual(ok.status_code, 200)
        old_id = ok.get_json()['data']['id']
        dep_id = self._add_dep(section_id, 'calculation', old_id)

        with self.app.app_context():
            before_notify = self._notification_count(self.owner_id)
            before_records = CalculationRecord.query.count()

        # 校验失败 → 422，新失败记录落库，但不触发
        resp = self._service_post('investment', {
            'engineering_total': 5000, 'project_id': self.project_a_id})
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.get_json()['data']['status'], '失败')
        # 非 JSON 请求体 → 400，不落库、不触发
        resp = self.client.post('/api/service/calculations/investment',
                                data='not-json', headers=self._headers())
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self._dep_status(dep_id), '无影响')
        with self.app.app_context():
            self.assertEqual(self._notification_count(self.owner_id), before_notify)
            self.assertEqual(CalculationRecord.query.count(), before_records + 1)

    def test_calculation_without_project_only_marks_new_record(self):
        section_id, _ = self._make_section(self.project_a_id, 'C9-2 无项目计算报告')
        ok = self._service_post('investment', {
            'engineering_total': 4500, 'engineering_total_unit': 'wan',
            'project_id': self.project_a_id})
        self.assertEqual(ok.status_code, 200)
        existing_id = ok.get_json()['data']['id']
        dep_id = self._add_dep(section_id, 'calculation', existing_id)

        before = self._notification_count(self.owner_id)
        resp = self._service_post('investment', {
            'engineering_total': 5500, 'engineering_total_unit': 'wan'})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertIsNone(data['project_id'])
        # project_id 为空：不跨项目全表扫描，既有项目记录依赖不被误标
        self.assertEqual(self._dep_status(dep_id), '无影响')
        self.assertEqual(self._notification_count(self.owner_id), before)

    def test_helper_no_project_marks_new_record_id(self):
        from web.calc_models import CalculationRecord
        from web.extensions import db
        from web.services import impact_trigger_service

        section_id, _ = self._make_section(self.project_a_id, 'C9-2 无项目辅助报告')
        with self.app.app_context():
            record = CalculationRecord(
                project_id=None, engine='investment', formula_code='x',
                input_snapshot='{}', unit_system='wan-yuan', status='成功',
                called_by='service')
            db.session.add(record)
            db.session.commit()
            record_id = record.id
        dep_id = self._add_dep(section_id, 'calculation', record_id)
        with self.app.app_context():
            impacted = impact_trigger_service.notify_calculation_created({
                'id': record_id, 'project_id': None,
                'status': '成功', 'engine': 'investment'})
            self.assertIn(section_id, impacted)
        self.assertEqual(self._dep_status(dep_id), '可能受影响')

    def test_session_preview_new_marks_and_idempotent(self):
        from web.report_models import SectionDataDependency
        from web.calc_models import CalculationRecord

        section_id, _ = self._make_section(self.project_a_id, 'C9-2 试算新增报告')
        rows = [
            {'name': '电力', 'annual_qty': 100000, 'equivalent_coef': 0.1229,
             'equivalent_coef_val': 0.285, 'unit_price': 0.8, 'include_in_total': True},
        ]
        self._login_as('engineer')
        old = self.client.post('/api/service/calculations/energy/preview', json={
            'rows': rows, 'project_id': self.project_a_id})
        self.assertEqual(old.status_code, 200, old.get_data(as_text=True))
        old_id = old.get_json()['data']['id']
        dep_id = self._add_dep(section_id, 'calculation', old_id)

        key = 'trg-preview-' + secrets.token_hex(6)
        payload = {'rows': rows, 'project_id': self.project_a_id, 'idempotency_key': key}
        resp = self.client.post('/api/service/calculations/energy/preview', json=payload)
        self.assertEqual(resp.status_code, 200)
        new_id = resp.get_json()['data']['id']
        self.assertNotEqual(new_id, old_id)
        self.assertEqual(self._dep_status(dep_id), '可能受影响')

        # 置回无影响后同幂等键重复请求 → 幂等命中，不重复触发
        with self.app.app_context():
            from web.extensions import db
            dep = SectionDataDependency.query.get(dep_id)
            dep.impact_status = '无影响'
            dep.impact_note = '人工确认无影响'
            db.session.commit()
        before = self._notification_count(self.owner_id)
        with self.app.app_context():
            records_before = CalculationRecord.query.filter_by(
                project_id=self.project_a_id, engine='energy').count()
        repeat = self.client.post('/api/service/calculations/energy/preview', json=payload)
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(repeat.get_json()['data']['id'], new_id)
        self.assertEqual(self._dep_status(dep_id), '无影响')
        self.assertEqual(self._notification_count(self.owner_id), before)
        with self.app.app_context():
            self.assertEqual(CalculationRecord.query.filter_by(
                project_id=self.project_a_id, engine='energy').count(), records_before)

        # 试算失败（422）不触发
        fail = self.client.post('/api/service/calculations/energy/preview', json={
            'rows': [], 'project_id': self.project_a_id,
            'idempotency_key': 'trg-preview-fail-' + secrets.token_hex(6)})
        self.assertEqual(fail.status_code, 422)
        self.assertEqual(self._dep_status(dep_id), '无影响')
        self.assertEqual(self._notification_count(self.owner_id), before)

    # ---- 计算记录人工确认 ----

    def _make_confirm_record(self, project_id, engine='investment',
                             needs_human_confirm=True, confirmed_at=None):
        from web.calc_models import CalculationRecord
        from web.extensions import db
        with self.app.app_context():
            record = CalculationRecord(
                project_id=project_id, engine=engine, formula_code='x',
                input_snapshot='{}', unit_system='wan-yuan', status='失败',
                needs_human_confirm=needs_human_confirm, confirmed_at=confirmed_at,
                called_by='service')
            db.session.add(record)
            db.session.commit()
            return record.id

    def test_confirm_marks_dependency_and_permissions(self):
        from web.calc_models import CalculationRecord
        from web.notification_models import Notification

        section_id, report_id = self._make_section(self.project_a_id, 'C9-2 计算确认报告')
        record_id = self._make_confirm_record(self.project_a_id)
        dep_id = self._add_dep(section_id, 'calculation', record_id)

        # 非创建者的项目负责人 → 403 且不标记
        self._login_as('engineer2')
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self._dep_status(dep_id), '无影响')

        # 项目创建者确认成功 → 已保存 confirmed_* 且依赖标记、通知生成
        self._login_as('engineer')
        before_notify = self._notification_count(self.owner_id)
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['confirmed_by'], self.owner_id)
        self.assertIsNotNone(data['confirmed_at'])
        self.assertEqual(self._dep_status(dep_id), '可能受影响')
        with self.app.app_context():
            record = CalculationRecord.query.get(record_id)
            self.assertIsNotNone(record.confirmed_at)
            self.assertEqual(record.confirmed_by, self.owner_id)
            self.assertEqual(self._notification_count(self.owner_id), before_notify + 1)
            latest = Notification.query.filter_by(
                user_id=self.owner_id, category='依赖影响').order_by(Notification.id.desc()).first()
            self.assertIn('计算记录已人工确认', latest.content)
            self.assertIn('#%d' % record_id, latest.content)
            self.assertEqual(latest.link_ref, '/project/%d/report/%d#sec-%d' % (
                self.project_a_id, report_id, section_id))
            first_confirmed_at = record.confirmed_at

        # 重复确认 → 400，不再改变 confirmed_at/不重复通知
        before_notify2 = self._notification_count(self.owner_id)
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 400)
        with self.app.app_context():
            self.assertEqual(
                CalculationRecord.query.get(record_id).confirmed_at, first_confirmed_at)
        self.assertEqual(self._notification_count(self.owner_id), before_notify2)

        # 无需确认记录 → 400 不触发
        record2 = self._make_confirm_record(self.project_a_id, needs_human_confirm=False)
        dep2 = self._add_dep(section_id, 'calculation', record2)
        resp = self.client.post('/api/service/calculations/%d/confirm' % record2)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self._dep_status(dep2), '无影响')

        # 记录不存在 → 404
        resp = self.client.post('/api/service/calculations/999999/confirm')
        self.assertEqual(resp.status_code, 404)

    def test_admin_confirm_failure_isolation(self):
        from web.calc_models import CalculationRecord

        section_id, _ = self._make_section(self.project_b_id, 'C9-2 计算确认隔离报告',
                                           role='engineer2')
        record_id = self._make_confirm_record(self.project_b_id, engine='energy')
        dep_id = self._add_dep(section_id, 'calculation', record_id)

        self._login_as('admin')
        with mock.patch('web.services.report_review_service.mark_impacted',
                        side_effect=RuntimeError('模拟影响标记失败')):
            resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['confirmed_by'], self.admin_id)
        self.assertIsNotNone(data['confirmed_at'])
        with self.app.app_context():
            record = CalculationRecord.query.get(record_id)
            self.assertEqual(record.confirmed_by, self.admin_id)
            self.assertIsNotNone(record.confirmed_at)
        self.assertEqual(self._dep_status(dep_id), '无影响')


if __name__ == '__main__':
    unittest.main()

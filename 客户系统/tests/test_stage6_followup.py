"""阶段 6 第二期：报告定时跟进子系统测试（DEV-001 阶段6 第9~12条、REPORT-001 §10）。

覆盖：
1. 报告状态→已完成 自动创建跟进记录 + 站内通知，scheduled_at = now + 4 天
   （DEV-001"约4—5天"取下限 FOLLOWUP_DELAY_DAYS=4）；
2. execute_followup 写 checks（目录清单 + 四类状态核实键存在）且状态流转，
   绝不修改业务表（执行前后 projects 行内容逐字段一致）；
3. 手动触发端点 + 权限（非该项目创建者 403，创建者/管理员 200）；
4. 取消后再执行被拒；
5. followup_code 同项目内递增 F1/F2；
6. 调度线程 run_pending_followups：到期记录被执行。
凭据全部运行时 secrets 随机生成，源码不含任何凭据字面量。
"""

import datetime
import os
import secrets
import tempfile
import unittest


def _make_test_credentials():
    return {
        'initial_password': 'Rev-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
    }


CRED = _make_test_credentials()


class ReportFollowupTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage6p2-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'FOLLOWUP_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name + '/s6p2.db'
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = CRED['initial_password']
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.FOLLOWUP_SCHEDULER_ENABLED = False

        from web.app import create_app
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

        from web.extensions import db
        from web.models import Project, User
        with cls.app.app_context():
            now = datetime.datetime.utcnow()
            owner = User.query.filter_by(username='s6p2-engineer').first()
            if owner is None:
                owner = User(username='s6p2-engineer', role='engineer')
                owner.set_password(CRED['initial_password'])
                owner.last_active_time = now
                db.session.add(owner)
            other = User.query.filter_by(username='s6p2-other').first()
            if other is None:
                other = User(username='s6p2-other', role='engineer')
                other.set_password(CRED['initial_password'])
                other.last_active_time = now
                db.session.add(other)
            db.session.commit()
            cls.owner_id = owner.id
            cls.other_id = other.id
            project = Project(name='阶段6第二期跟进测试项目', user_id=owner.id, is_valid=1)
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
        self._login_as('s6p2-engineer')

    def _login_as(self, username):
        self.client.get('/auth/logout')
        self.client.post('/auth/login', data={'username': username,
                                              'password': CRED['initial_password']})

    def _new_report(self, name):
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': name})
        self.assertEqual(resp.status_code, 201)
        return resp.get_json()['data']['id']

    def _complete_report(self, report_id):
        """报告状态机走到终态"已完成"（待编制→编制中→审核中→待确认→已完成）。"""
        for status in ('编制中', '审核中', '待确认', '已完成'):
            resp = self.client.patch('/api/ai/reports/%d/status' % report_id,
                                     json={'report_status': status})
            self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))

    def _followups(self, report_id):
        resp = self.client.get('/api/ai/reports/%d/followups' % report_id)
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()['data']

    def _project_snapshot(self):
        """业务表只读快照：projects 行全部列值（用于执行前后对比）。"""
        from web.models import Project
        with self.app.app_context():
            project = Project.query.get(self.project_id)
            state = project.__dict__.copy()
            state.pop('_sa_instance_state', None)
            return {key: str(value) for key, value in state.items()}

    # ---- (a) 报告完成自动调度 + 通知 ----

    def test_completion_schedules_followup_and_notification(self):
        from web.extensions import db
        from web.notification_models import Notification
        report_id = self._new_report('自动调度验证报告')
        self._complete_report(report_id)

        rows = self._followups(report_id)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        # 编号格式 F<n>；具体序号取决于同一项目内已创建的跟进条数（递增关系见编号递增用例）
        self.assertTrue(row['followup_code'].startswith('F')
                        and row['followup_code'][1:].isdigit())
        self.assertEqual(row['status'], '待跟进')
        self.assertEqual(row['trigger_source'], '定时')
        self.assertIsNone(row['executed_at'])

        # scheduled_at = 报告完成 + FOLLOWUP_DELAY_DAYS（约4—5天取下限 4 天）
        with self.app.app_context():
            from web.followup_models import ReportFollowup
            followup = db.session.get(ReportFollowup, row['id'])
            delay = (followup.scheduled_at - datetime.datetime.utcnow()).total_seconds()
            self.assertAlmostEqual(delay / 86400.0, 4.0, delta=0.05)
            notifications = Notification.query.filter_by(user_id=self.owner_id).all()
            self.assertTrue(any('跟进' in n.title for n in notifications))

        # 同报告已有待跟进记录时复用，不重复创建（"已完成"是终态只触发一次）
        from web.services import followup_service
        with self.app.app_context():
            followup, created = followup_service.schedule_followup_for_report(report_id)
            self.assertFalse(created)
        self.assertEqual(len(self._followups(report_id)), 1)

    # ---- (b) 执行核实：checks + 只读业务表 ----

    def test_execute_writes_checks_and_never_modifies_business_tables(self):
        from web.extensions import db
        from web.models import Project
        # 先在业务表登记正式状态（测试前置写库，与跟进无关）
        with self.app.app_context():
            project = Project.query.get(self.project_id)
            project.contract_status = '已签订'
            project.invoice_status = '已开票'
            project.payment_status = '部分回款'
            db.session.commit()

        report_id = self._new_report('执行核实验证报告')
        self._complete_report(report_id)
        followup_id = self._followups(report_id)[0]['id']

        # 项目目录放一个资料文件，验证目录清单被如实记录
        project_dir = os.path.join(self.app.config['UPLOAD_FOLDER'],
                                   str(self.project_id))
        os.makedirs(project_dir, exist_ok=True)
        with open(os.path.join(project_dir, '选址意见书.pdf'), 'wb') as handle:
            handle.write(b'followup-directory-check')

        snapshot_before = self._project_snapshot()
        resp = self.client.post('/api/ai/followups/%d/execute' % followup_id)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        snapshot_after = self._project_snapshot()
        self.assertEqual(snapshot_before, snapshot_after)  # 绝不修改业务表

        data = resp.get_json()['data']
        self.assertEqual(data['status'], '已跟进')
        self.assertIsNotNone(data['executed_at'])
        checks = data['checks']
        # (a) 目录变化检查：清单 + 首次基线
        self.assertIn('directory', checks)
        directory = checks['directory']
        self.assertTrue(directory['is_baseline'])
        self.assertEqual(directory['file_count'], 1)
        self.assertEqual([f['name'] for f in directory['files']], ['选址意见书.pdf'])
        self.assertIn('summary', directory)
        # (b) 四类状态核实键存在，合同/应收款/回款读自 projects 正式字段
        self.assertIn('business_status', checks)
        business = checks['business_status']
        for key in ('approval', 'contract', 'receivable', 'payment'):
            self.assertIn(key, business)
        self.assertEqual(business['approval']['module'], '未找到对应模块')
        self.assertEqual(business['contract']['contract_status'], '已签订')
        self.assertEqual(business['receivable']['invoice_status'], '已开票')
        self.assertEqual(business['payment']['payment_status'], '部分回款')
        # 已跟进后不可重复执行
        resp = self.client.post('/api/ai/followups/%d/execute' % followup_id)
        self.assertEqual(resp.status_code, 400)

    # ---- (c) 手动触发权限 ----

    def test_manual_execute_permission(self):
        report_id = self._new_report('权限验证报告')
        self._complete_report(report_id)
        followup_id = self._followups(report_id)[0]['id']

        # 非该项目创建者（其他 engineer）→ 403，状态不变
        self._login_as('s6p2-other')
        resp = self.client.post('/api/ai/followups/%d/execute' % followup_id)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self._followups(report_id)[0]['status'], '待跟进')
        resp = self.client.post('/api/ai/followups/%d/cancel' % followup_id)
        self.assertEqual(resp.status_code, 403)

        # 该项目创建者 → 200
        self._login_as('s6p2-engineer')
        resp = self.client.post('/api/ai/followups/%d/execute' % followup_id)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['status'], '已跟进')

    # ---- (d) 取消后再执行被拒 ----

    def test_cancelled_followup_cannot_execute(self):
        report_id = self._new_report('取消验证报告')
        self._complete_report(report_id)
        followup_id = self._followups(report_id)[0]['id']
        resp = self.client.post('/api/ai/followups/%d/cancel' % followup_id,
                                json={'note': '阶段6测试取消'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['status'], '已取消')
        resp = self.client.post('/api/ai/followups/%d/execute' % followup_id)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('取消', resp.get_json()['error'])
        resp = self.client.post('/api/ai/followups/%d/cancel' % followup_id)
        self.assertEqual(resp.status_code, 400)  # 已取消不可再取消

    # ---- (e) followup_code 递增 F1/F2 ----

    def test_followup_code_increments(self):
        report_a = self._new_report('编号递增报告A')
        self._complete_report(report_a)
        report_b = self._new_report('编号递增报告B')
        self._complete_report(report_b)
        code_a = self._followups(report_a)[0]['followup_code']
        code_b = self._followups(report_b)[0]['followup_code']
        # 全类共享同一项目，编号按项目内创建顺序递增；
        # 基线取执行时已有最大序号（消除与本类其他用例的执行顺序耦合）
        import re as _re
        from web.followup_models import ReportFollowup
        with self.app.app_context():
            existing = [f.followup_code for f in
                        ReportFollowup.query.filter_by(project_id=self.project_id).all()]
        nums = [int(_re.search(r'F(\d+)', code).group(1)) for code in existing
                if code and _re.search(r'F(\d+)', code)]
        max_before = max(nums) - 2 if nums else 0  # 去掉本用例刚创建的两条
        self.assertTrue(code_a.startswith('F') and code_a[1:].isdigit())
        self.assertGreaterEqual(int(code_a[1:]), max_before + 1)
        self.assertEqual(int(code_b[1:]), int(code_a[1:]) + 1)

    # ---- (f) 调度线程执行到期记录 ----

    def test_scheduler_runs_due_followups(self):
        from web.extensions import db
        from web.services.followup_scheduler import FollowupScheduler
        report_id = self._new_report('调度线程验证报告')
        self._complete_report(report_id)
        followup_id = self._followups(report_id)[0]['id']

        with self.app.app_context():
            from web.followup_models import ReportFollowup
            followup = db.session.get(ReportFollowup, followup_id)
            followup.scheduled_at = datetime.datetime.utcnow() - datetime.timedelta(minutes=1)
            db.session.commit()
            scheduler = FollowupScheduler(self.app)
            executed = scheduler.run_pending_followups()
            self.assertIn(followup_id, executed)
            db.session.expire_all()
            followup = db.session.get(ReportFollowup, followup_id)
            self.assertEqual(followup.status, '已跟进')
            self.assertIsNotNone(followup.executed_at)
            self.assertTrue(followup.checks)


if __name__ == '__main__':
    unittest.main()

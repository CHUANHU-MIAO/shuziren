"""阶段 7 / F1：项目工作台（/project/detail/<id>）与报告工作区页面路由契约测试。

覆盖：
1. 登录的 owner 访问工作台 200：首屏 reportCard / 阶段进度 wb-stages / workbench.js|css，
   页签与既有事实、上传、任务、引用入口仍存在；旧报告控件与旧报告 JS 不再出现在详情页；
2. 访客只读（不出现报告摘要卡、事实操作按钮、档案与日志页签、上传区）；
   非创建者工程师可看但无编辑项目/事实确认入口；管理员具备编辑与事实确认入口；
3. 报告工作区两条页面路由：未登录 302 到登录页；未关联访客回首页；已关联访客回项目详情；
   报告不存在或不属于当前项目 → 404；路由表存在 GET 规则。
   本 worktree 中 report_workspace.html 由报告工作区线提供，因此不断言有效报告 200 渲染。

使用临时 SQLite 与合成数据；不读写生产数据库与真实上传文件。
运行：cd 客户系统 && python -m unittest tests.test_stage7_workbench -v
"""

import datetime
import os
import tempfile
import unittest


class WorkbenchPageTest(unittest.TestCase):
    PASSWORD = 'WorkbenchPass123!'

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-workbench-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'workbench.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'workbench-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'workbench-test-initial-admin-pass'
        Config.AI_TASK_SCHEDULER_ENABLED = False

        from web.app import create_app
        from web.extensions import db
        from web.models import Project, User

        cls.app = create_app()
        cls.app.config.update(TESTING=True)

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            users = {}
            for key, role in (
                ('owner', 'engineer'),
                ('other', 'engineer'),
                ('admin', 'admin'),
                ('visitor', 'visitor'),
                ('visitor_unassigned', 'visitor'),
            ):
                user = User(username='wb_%s' % key, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[key] = user
            db.session.flush()

            project = Project(name='工作台阶段测试项目', user_id=users['owner'].id, is_valid=1,
                              location='河北省邯郸市', owner='测试业主单位', total_investment=1200,
                              contract_amount=58, contract_status='已签订', invoice_status='已开票',
                              invoiced_amount=30, payment_status='部分结清', settled_amount=20,
                              payment_settlement_status='未结提成', author='测试编制人')
            other_project = Project(name='另一项目（用于报告归属校验）', user_id=users['other'].id,
                                    is_valid=1)
            db.session.add_all([project, other_project])
            db.session.flush()
            users['visitor'].visitor_projects_rel = [project]
            db.session.commit()
            cls.user_ids = {key: user.id for key, user in users.items()}
            cls.project_id = project.id
            cls.other_project_id = other_project.id

    @classmethod
    def tearDownClass(cls):
        from web.config import Config
        from web.extensions import db
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in cls._config_backup.items():
            setattr(Config, key, value)
        cls._tempdir.cleanup()

    # ---------- 夹具 ----------
    def setUp(self):
        from web.ai_models import AiTask
        from web.document_models import FileParseTask, ProjectDocumentIndex, ProjectFact
        from web.extensions import db
        from web.models import Attachment, Log

        self.client = self.app.test_client()
        with self.app.app_context():
            for model in (AiTask, ProjectFact, ProjectDocumentIndex, FileParseTask, Attachment, Log):
                model.query.delete()
            db.session.commit()

    def _login(self, key):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={
            'username': 'wb_%s' % key, 'password': self.PASSWORD,
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 302, '登录失败：%s' % key)

    def _create_attachment(self, filename='建设方案.docx'):
        from web.extensions import db
        from web.models import Attachment
        with self.app.app_context():
            row = Attachment(
                project_id=self.project_id, filename=filename, save_name=filename,
                file_type='contract', upload_time=datetime.datetime.utcnow(),
                upload_user='wb_owner',
            )
            db.session.add(row)
            db.session.commit()
            return row.id

    def _create_fact(self, name='总投资', value='120', status='待确认'):
        from web.document_models import ProjectFact
        from web.extensions import db
        with self.app.app_context():
            row = ProjectFact(
                project_id=self.project_id, fact_type='投资', fact_name=name,
                fact_value=value, unit='万元', source_location='表格 1 行 1',
                verification_status=status, version=1,
            )
            db.session.add(row)
            db.session.commit()
            return row.id

    def _create_task(self, status='待执行'):
        from web.ai_models import AiTask
        from web.extensions import db
        with self.app.app_context():
            row = AiTask(
                project_id=self.project_id,
                initiator_user_id=self.user_ids['owner'],
                task_type='资料分析', task_name='资料完整性检查', status=status,
                priority=1, input_payload='{}',
            )
            db.session.add(row)
            db.session.commit()
            return row.id

    def _create_report(self, project_id=None, name='工作台测试可研报告'):
        from web.services import report_service
        with self.app.app_context():
            report, _sections = report_service.create_report(
                project_id or self.project_id,
                {'report_name': name, 'template_type': 'government'},
                created_by=self.user_ids['owner'],
            )
            return report.id

    # ---------- 工作台页面：内容与信息架构 ----------
    def test_owner_workbench_contains_core_sections_and_no_old_report_controls(self):
        attachment_id = self._create_attachment()
        self._create_fact()
        task_id = self._create_task()
        self._login('owner')
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)

        for anchor in (
            'id="reportCard"', 'id="wb-stages"', 'class="wb-stages"',
            'data-stage="docs"', 'data-stage="facts"', 'data-stage="sections"',
            'data-stage="review"', 'data-stage="deliverables"', 'data-stage="archive"',
            'workbench.css', 'workbench.js', 'window.WORKBENCH',
            '资料与依据', '资料与事实', '已解析资料', '候选事实', '全部确认',
            '高级发起', '项目档案', '操作日志', 'id="uploadForm"', 'id="citationPanel"',
            'parseAttachment(%d' % attachment_id, 'factAction(', 'editFact(',
            'verifyAllFacts', 'verify-batch', 'applyFactStatus',
            'showCitations(%d)' % task_id, 'onclick="viewTaskResult(%d)"' % task_id,
            '/project/edit/%d' % self.project_id,
            'AI 输出均为草稿/分析结果', '工作流输入（JSON）',
        ):
            self.assertIn(anchor, body, anchor)

        # 旧报告编制控件与旧报告 JS 不再存在于详情页
        for forbidden in (
            'id="reportSelect"', 'id="reportStatusWrap"', 'id="reportTreeWrap"',
            'id="deliverablesWrap"', 'id="followupsWrap"', 'id="reportActionMsg"',
            'createReport()', 'loadReportTree(', 'loadReportDeliverables',
            'loadReportFollowups', 'generateReportDeliverable', 'REPORT_CAN_MANAGE',
            '/consistency', '生成 Word 正式成果', '生成前检查',
        ):
            self.assertNotIn(forbidden, body, forbidden)

        # 新内联脚本不使用原生弹窗
        for forbidden_call in ('window.alert(', 'alert(', 'window.confirm(', 'window.prompt(', 'prompt('):
            self.assertNotIn(forbidden_call, body, forbidden_call)

        # 资料与依据默认显示，其余页签默认隐藏
        self.assertNotIn('id="panel-files" role="tabpanel" aria-labelledby="tab-files" tabindex="0" hidden', body)
        self.assertIn('id="panel-tasks" role="tabpanel" aria-labelledby="tab-tasks" tabindex="0" hidden', body)

    def test_visitor_workbench_is_readonly_without_report_entry(self):
        self._create_attachment()
        self._create_fact()
        self._login('visitor')
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)

        self.assertIn('资料与依据', body)
        self.assertIn('AI 任务', body)
        self.assertIn('候选事实', body)
        self.assertIn('总投资', body)
        self.assertIn('下载', body)
        self.assertNotIn('id="reportCard"', body)
        self.assertNotIn('window.location', body)
        self.assertNotIn('factAction(', body)
        self.assertNotIn('id="verifyAllBtn"', body)
        self.assertNotIn('id="tab-archive"', body)
        self.assertNotIn('id="panel-archive"', body)
        self.assertNotIn('id="tab-logs"', body)
        self.assertNotIn('id="uploadForm"', body)
        self.assertNotIn('parseAttachment(', body)
        self.assertNotIn('data-wb-confirm-delete', body)

    def test_other_engineer_can_view_but_cannot_edit_project_or_confirm_facts(self):
        self._create_attachment()
        self._create_fact()
        self._login('other')
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)

        self.assertIn('id="reportCard"', body)
        self.assertIn('候选事实', body)
        self.assertIn('parseAttachment(', body)
        self.assertNotIn('/project/edit/%d' % self.project_id, body)
        self.assertNotIn('factAction(', body)
        self.assertNotIn('id="verifyAllBtn"', body)
        self.assertNotIn('data-wb-confirm-delete', body)
        self.assertIn('只能下载和上传文件，无法删除文件', body)

    def test_admin_has_edit_and_fact_confirm_entries(self):
        self._create_attachment()
        self._create_fact()
        self._login('admin')
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)

        self.assertIn('id="reportCard"', body)
        self.assertIn('/project/edit/%d' % self.project_id, body)
        self.assertIn('factAction(', body)
        self.assertIn('id="verifyAllBtn"', body)
        self.assertIn('data-wb-confirm-delete', body)

    def test_archived_project_values_are_kept_in_archive_tab(self):
        self._login('owner')
        body = self.client.get('/project/detail/%d' % self.project_id).get_data(as_text=True)
        for value in (
            '项目档案', '合同与回款', '合同金额', '合同情况', '已签订',
            '开票情况', '已开票', '30.0 万元', '结款情况', '部分结清',
            '20.0 万元', '结算提成', '未结提成', '业主姓名', '编制人员',
            '测试编制人', '河北省邯郸市', '测试业主单位', '1200.0 万元',
        ):
            self.assertIn(value, body, value)

    # ---------- 报告工作区路由：访问控制 ----------
    def test_report_routes_exist_as_get(self):
        rules = {rule.rule: rule for rule in self.app.url_map.iter_rules()}
        for path in ('/project/<int:project_id>/report', '/project/<int:project_id>/report/<int:report_id>'):
            self.assertIn(path, rules)
            self.assertIn('GET', rules[path].methods)
            self.assertTrue(rules[path].endpoint.endswith('.report_workspace'))

    def test_report_workspace_requires_login(self):
        anonymous = self.app.test_client()
        for path in (
            '/project/%d/report' % self.project_id,
            '/project/%d/report/999999' % self.project_id,
        ):
            resp = anonymous.get(path, follow_redirects=False)
            self.assertEqual(resp.status_code, 302, path)
            self.assertIn('/auth/login', resp.headers.get('Location', ''))

    def test_report_workspace_unassigned_visitor_redirects_home(self):
        self._login('visitor_unassigned')
        for path in (
            '/project/%d/report' % self.project_id,
            '/project/%d/report/999999' % self.project_id,
        ):
            resp = self.client.get(path, follow_redirects=False)
            self.assertEqual(resp.status_code, 302, path)
            location = resp.headers.get('Location', '')
            self.assertTrue(location.endswith('/home'), location)

    def test_report_workspace_assigned_visitor_redirects_to_project_detail(self):
        self._login('visitor')
        report_id = self._create_report()
        for path in (
            '/project/%d/report' % self.project_id,
            '/project/%d/report/%d' % (self.project_id, report_id),
        ):
            resp = self.client.get(path, follow_redirects=False)
            self.assertEqual(resp.status_code, 302, path)
            location = resp.headers.get('Location', '')
            self.assertIn('/project/detail/%d' % self.project_id, location)

    def test_report_workspace_missing_or_foreign_report_returns_404(self):
        self._login('owner')
        missing = self.client.get('/project/%d/report/999999' % self.project_id, follow_redirects=False)
        self.assertEqual(missing.status_code, 404)

        foreign_report_id = self._create_report(project_id=self.other_project_id, name='另一项目报告')
        foreign = self.client.get(
            '/project/%d/report/%d' % (self.project_id, foreign_report_id), follow_redirects=False)
        self.assertEqual(foreign.status_code, 404)

        # 项目本身不存在时由 get_or_404 返回 404（不进入模板渲染）
        no_project = self.client.get('/project/999999/report', follow_redirects=False)
        self.assertEqual(no_project.status_code, 404)


if __name__ == '__main__':
    unittest.main()

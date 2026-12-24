"""阶段 7 / 项目详情页：上传项目资料与 AI 生成“成果文件”分区展示测试。

覆盖：
1. owner：/project/detail/<pid> 200；页签「项目资料」默认显示、「成果文件」默认隐藏且位于
   「项目资料」之后、「AI 任务」之前；旧锚点（资料与依据/资料与事实/已解析资料/候选事实/
   全部确认）仍在；上传资料与 AI 成果严格分区；select#file_type 仅项目资料(material)/
   合同文件(contract)，不含成果文件/value="report"；历史 file_type=report/input 附件显示为
   「项目资料」；成果报告名/编号/状态/时间/Word、PDF 下载链接/报告工作区链接按时间倒序展示；
   GET 只读，不修改任何成果数据；
2. 已授权访客只读可见成果文件与下载链接，不出现报告工作区链接、上传与档案/日志；
   未授权访客维持重定向；
3. 空成果/无报告：空态与说明；上传的资料不会伪造成成果；只有报告没有成果也保持空态；
4. 项目隔离：其它项目的成果/报告名不出现；
5. 报告映射缺失时回退「报告 #id」；admin/other 工程师可见工作区链接；
6. 新页签/面板无内联事件、内联样式与 script；workbench.js 已增加 deliverables/outputs alias。

使用临时 SQLite 与合成数据；不触碰生产数据库、真实附件或密钥。
运行：cd 客户系统 && python -m unittest tests.test_stage7_project_materials_split -v
"""

import datetime
import os
import re
import tempfile
import unittest


class ProjectMaterialsSplitTest(unittest.TestCase):
    PASSWORD = 'MaterialsSplitPass123!'
    UNIQUE_REPORT = '唯一可研报告·资料成果分区'
    CODE_GENERATED = '成果码-V1.0-A1'
    CODE_ARCHIVED = '成果码-V2.0-B2'
    CODE_VOIDED = '成果码-V3.0-C3'

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-materials-split-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'materials.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'materials-split-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'materials-split-test-initial-admin-pass'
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
                ('visitor_free', 'visitor'),
            ):
                user = User(username='ms_%s' % key, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[key] = user
            db.session.flush()

            project = Project(name='资料与成果分区测试项目', user_id=users['owner'].id, is_valid=1,
                              location='河北省邯郸市', owner='测试业主单位', total_investment=1200)
            other_project = Project(name='其它项目（成果隔离校验）', user_id=users['owner'].id,
                                    is_valid=1)
            empty_project = Project(name='无报告无成果测试项目', user_id=users['owner'].id, is_valid=1)
            db.session.add_all([project, other_project, empty_project])
            db.session.flush()
            users['visitor'].visitor_projects_rel = [project]
            db.session.commit()
            cls.user_ids = {key: user.id for key, user in users.items()}
            cls.project_id = project.id
            cls.other_project_id = other_project.id
            cls.empty_project_id = empty_project.id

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

    def setUp(self):
        from web.ai_models import AiTask
        from web.document_models import FileParseTask, ProjectDocumentIndex, ProjectFact
        from web.extensions import db
        from web.models import Attachment, Log
        from web.report_models import Report, ReportDeliverable, ReportSnapshot

        self.client = self.app.test_client()
        with self.app.app_context():
            ReportDeliverable.query.delete()
            ReportSnapshot.query.delete()
            Report.query.delete()
            for model in (AiTask, ProjectFact, ProjectDocumentIndex, FileParseTask, Attachment, Log):
                model.query.delete()
            db.session.commit()

    # ---------- 夹具 ----------
    def _login(self, key):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={
            'username': 'ms_%s' % key, 'password': self.PASSWORD,
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 302, '登录失败：%s' % key)

    def _create_attachment(self, file_type='material', filename='项目资料.pdf', project_id=None):
        from web.extensions import db
        from web.models import Attachment
        with self.app.app_context():
            row = Attachment(
                project_id=project_id or self.project_id, filename=filename, save_name=filename,
                file_type=file_type, upload_time=datetime.datetime.utcnow(),
                upload_user='ms_owner',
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

    def _create_report(self, project_id, name):
        from web.extensions import db
        from web.report_models import Report
        with self.app.app_context():
            row = Report(project_id=project_id, report_name=name)
            db.session.add(row)
            db.session.commit()
            return row.id

    def _create_deliverable(self, report_id, code, status='已生成', word_path=None,
                            pdf_path=None, created_at=None, project_id=None, snapshot_id=None):
        from web.extensions import db
        from web.report_models import ReportDeliverable
        with self.app.app_context():
            row = ReportDeliverable(
                project_id=project_id or self.project_id, report_id=report_id,
                deliverable_code=code, deliverable_status=status,
                word_path=word_path, pdf_path=pdf_path, snapshot_id=snapshot_id,
            )
            if created_at is not None:
                row.created_at = created_at
            db.session.add(row)
            db.session.commit()
            return row.id

    def _create_snapshot(self, report_id):
        from web.extensions import db
        from web.report_models import ReportSnapshot
        with self.app.app_context():
            row = ReportSnapshot(report_id=report_id, snapshot_code='R1', snapshot_items='[]')
            db.session.add(row)
            db.session.commit()
            return row.id

    def _deliverable_rows(self):
        from web.report_models import ReportDeliverable
        with self.app.app_context():
            rows = ReportDeliverable.query.order_by(ReportDeliverable.id.asc()).all()
            return [
                (row.id, row.report_id, row.project_id, row.deliverable_code, row.snapshot_id,
                 row.word_path, row.pdf_path, row.deliverable_status, row.created_at)
                for row in rows
            ]

    @staticmethod
    def _between(text, start_marker, end_marker):
        start = text.index(start_marker)
        end = text.index(end_marker, start + len(start_marker))
        return text[start:end]

    # ---------- 1. owner：分区、标签、上传、排序与只读 ----------
    def test_owner_sees_material_and_deliverable_split_with_downloads(self):
        contract_id = self._create_attachment('contract', '合同扫描件.pdf')
        legacy_report_id = self._create_attachment('report', '历史成果类附件.docx')
        input_id = self._create_attachment('input', '建设方案.docx')
        material_id = self._create_attachment('material', '设计资料.pdf')
        self._create_fact()

        report_id = self._create_report(self.project_id, self.UNIQUE_REPORT)
        snapshot_id = self._create_snapshot(report_id)
        d_generated = self._create_deliverable(
            report_id, self.CODE_GENERATED, status='已生成',
            word_path='%d/%s.docx' % (report_id, 'v1'), pdf_path='%d/%s.pdf' % (report_id, 'v1'),
            created_at=datetime.datetime(2026, 12, 24, 10, 30), snapshot_id=snapshot_id,
        )
        d_archived = self._create_deliverable(
            report_id, self.CODE_ARCHIVED, status='已归档',
            word_path='%d/%s.docx' % (report_id, 'v2'),
            created_at=datetime.datetime(2026, 12, 23, 9, 5),
        )
        d_voided = self._create_deliverable(
            report_id, self.CODE_VOIDED, status='已废止',
            word_path='%d/%s.docx' % (report_id, 'v3'), pdf_path='%d/%s.pdf' % (report_id, 'v3'),
            created_at=datetime.datetime(2026, 12, 22, 8, 0),
        )

        self._login('owner')
        before_rows = self._deliverable_rows()
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        after_rows = self._deliverable_rows()

        # GET 只读：成果记录与状态/路径均未变化
        self.assertEqual(before_rows, after_rows)
        self.assertEqual(len(after_rows), 3)

        # 页签：项目资料默认激活；成果文件默认未选中且在项目资料之后、AI 任务之前
        tab_files = self._between(body, 'id="tab-files"', '</button>')
        self.assertIn('aria-selected="true"', tab_files)
        self.assertIn('aria-controls="panel-files"', tab_files)
        self.assertIn('项目资料', tab_files)
        tab_deliverables = self._between(body, 'id="tab-deliverables"', '</button>')
        self.assertIn('data-tab="deliverables"', tab_deliverables)
        self.assertIn('aria-controls="panel-deliverables"', tab_deliverables)
        self.assertIn('aria-selected="false"', tab_deliverables)
        self.assertIn('tabindex="-1"', tab_deliverables)
        self.assertIn('成果文件', tab_deliverables)
        self.assertIn('wb-tab-count">3<', tab_deliverables)
        self.assertIn('/project/%d/report/%d#deliverables' % (self.project_id, report_id), body)

        # 面板默认态与顺序
        self.assertIn('id="panel-files" role="tabpanel" aria-labelledby="tab-files" tabindex="0"', body)
        self.assertNotIn(
            'id="panel-files" role="tabpanel" aria-labelledby="tab-files" tabindex="0" hidden', body)
        self.assertIn(
            'id="panel-deliverables" role="tabpanel" aria-labelledby="tab-deliverables" tabindex="0" hidden',
            body)
        self.assertIn('id="panel-tasks" role="tabpanel" aria-labelledby="tab-tasks" tabindex="0" hidden', body)
        self.assertLess(body.index('id="panel-files"'), body.index('id="panel-deliverables"'))
        self.assertLess(body.index('id="panel-deliverables"'), body.index('id="panel-tasks"'))

        files_panel = self._between(body, 'id="panel-files"', 'id="panel-deliverables"')
        deliverable_panel = self._between(body, 'id="panel-deliverables"', 'id="panel-tasks"')

        # 项目资料面板标题/旧锚点保留
        self.assertIn('<h2 class="wb-panel-title">项目资料</h2>', files_panel)
        for anchor in ('资料与依据', '资料与事实', '资料文件与解析状态', '已解析资料',
                       '候选事实', '全部确认', '计算记录'):
            self.assertIn(anchor, files_panel, anchor)

        # 上传 select：无成果文件/report；项目资料默认选中；合同文件保留
        select_html = self._between(body, 'id="file_type"', '</select>')
        self.assertNotIn('value="report"', select_html)
        self.assertNotIn('成果文件', select_html)
        self.assertIn('<option value="material" selected>项目资料</option>', select_html)
        self.assertIn('<option value="contract">合同文件</option>', select_html)
        self.assertIn('资料类型', body)
        hint = self._between(body, 'id="fileTypeHint"', '</p>')
        self.assertIn('项目资料', hint)
        self.assertIn('AI 解析识别与编制参考', hint)
        self.assertIn('「成果文件」页签', hint)

        # 附件标签：contract=合同文件；report/input/material 等一律项目资料（历史 report 不再叫成果文件）
        for attachment_id, expected in (
            (contract_id, '合同文件'), (legacy_report_id, '项目资料'),
            (input_id, '项目资料'), (material_id, '项目资料'),
        ):
            item = self._between(body, 'data-wb-file="%d"' % attachment_id, '</li>')
            tag = re.search(r'<span class="wb-file-tag">([^<]*)</span>', item)
            self.assertIsNotNone(tag, '附件缺少类型标签：%d' % attachment_id)
            self.assertEqual(tag.group(1).strip(), expected)
            self.assertNotIn('成果文件', item)

        # 项目资料面板内不出现任何 AI 成果条目/编号/报告名/工作区链接
        self.assertNotIn(self.UNIQUE_REPORT, files_panel)
        for code in (self.CODE_GENERATED, self.CODE_ARCHIVED, self.CODE_VOIDED):
            self.assertNotIn(code, files_panel, code)
        self.assertNotIn('data-deliverable-id', files_panel)
        self.assertNotIn('#deliverables', files_panel)
        self.assertNotIn('/project/%d/report/%d' % (self.project_id, report_id), files_panel)

        # 成果文件面板：标题、描述、列表与数量
        self.assertIn('<h2 class="wb-panel-title">成果文件</h2>', deliverable_panel)
        self.assertIn('AI 根据项目资料生成的正式成果（Word/PDF）与项目资料分开管理', deliverable_panel)
        self.assertIn('id="deliverableList"', deliverable_panel)
        self.assertIn('wbDeliverableCount">3<', deliverable_panel)
        self.assertIn(self.UNIQUE_REPORT, deliverable_panel)
        for code in (self.CODE_GENERATED, self.CODE_ARCHIVED, self.CODE_VOIDED):
            self.assertIn(code, deliverable_panel, code)
        for status in ('已生成', '已归档', '已废止'):
            self.assertIn(status, deliverable_panel, status)
        self.assertIn('已废止成果仅保留记录与文件，不作为正式成果使用。', deliverable_panel)

        # 时间倒序：2026-12-24 > 2026-12-23 > 2026-12-22
        pos1 = body.index('data-deliverable-id="%d"' % d_generated)
        pos2 = body.index('data-deliverable-id="%d"' % d_archived)
        pos3 = body.index('data-deliverable-id="%d"' % d_voided)
        self.assertLess(pos1, pos2)
        self.assertLess(pos2, pos3)

        item_generated = self._between(body, 'data-deliverable-id="%d"' % d_generated, '</li>')
        self.assertIn(self.UNIQUE_REPORT, item_generated)
        self.assertIn(self.CODE_GENERATED, item_generated)
        self.assertIn('生成时间：2026-12-24 10:30', item_generated)
        self.assertIn('快照 #%d' % snapshot_id, item_generated)
        self.assertIn('<span class="wb-badge" data-tone="success">已生成</span>', item_generated)
        self.assertIn(
            'href="/api/ai/reports/%d/deliverables/%d/download"' % (report_id, d_generated),
            item_generated)
        self.assertIn(
            'href="/api/ai/reports/%d/deliverables/%d/pdf/download"' % (report_id, d_generated),
            item_generated)
        self.assertIn(
            'href="/project/%d/report/%d#deliverables"' % (self.project_id, report_id),
            item_generated)
        self.assertIn('查看成果与跟进', item_generated)

        item_archived = self._between(body, 'data-deliverable-id="%d"' % d_archived, '</li>')
        self.assertIn(self.CODE_ARCHIVED, item_archived)
        self.assertIn('生成时间：2026-12-23 09:05', item_archived)
        self.assertIn('<span class="wb-badge" data-tone="neutral">已归档</span>', item_archived)
        self.assertIn(
            'href="/api/ai/reports/%d/deliverables/%d/download"' % (report_id, d_archived),
            item_archived)
        # 无 pdf_path 不渲染 PDF 下载链接
        self.assertNotIn('/deliverables/%d/pdf/download' % d_archived, item_archived)

        item_voided = self._between(body, 'data-deliverable-id="%d"' % d_voided, '</li>')
        self.assertIn(self.CODE_VOIDED, item_voided)
        self.assertIn('<span class="wb-badge" data-tone="danger">已废止</span>', item_voided)
        self.assertIn('已废止成果仅保留记录与文件，不作为正式成果使用。', item_voided)
        self.assertIn(
            'href="/api/ai/reports/%d/deliverables/%d/download"' % (report_id, d_voided),
            item_voided)
        self.assertIn(
            'href="/api/ai/reports/%d/deliverables/%d/pdf/download"' % (report_id, d_voided),
            item_voided)

        # 旧禁止锚点不因本分区回归
        for forbidden in (
            'id="deliverablesWrap"', 'generateReportDeliverable', 'loadReportDeliverables',
            '生成 Word 正式成果', '生成前检查',
        ):
            self.assertNotIn(forbidden, body, forbidden)

    # ---------- 2. 已授权访客：只读可见成果与下载，但无工作区链接/上传 ----------
    def test_visitor_sees_readonly_deliverables_without_workspace_link(self):
        report_id = self._create_report(self.project_id, self.UNIQUE_REPORT)
        did = self._create_deliverable(
            report_id, self.CODE_GENERATED, status='已生成',
            word_path='%d/v1.docx' % report_id, pdf_path='%d/v1.pdf' % report_id,
            created_at=datetime.datetime(2026, 12, 24, 10, 30),
        )

        self._login('visitor')
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        deliverable_panel = self._between(body, 'id="panel-deliverables"', 'id="panel-tasks"')

        self.assertIn('id="tab-deliverables"', body)
        self.assertIn(
            'id="panel-deliverables" role="tabpanel" aria-labelledby="tab-deliverables" tabindex="0" hidden',
            body)
        self.assertIn(self.UNIQUE_REPORT, deliverable_panel)
        self.assertIn(self.CODE_GENERATED, deliverable_panel)
        self.assertIn('data-deliverable-id="%d"' % did, deliverable_panel)
        self.assertIn('已生成', deliverable_panel)
        self.assertIn(
            'href="/api/ai/reports/%d/deliverables/%d/download"' % (report_id, did),
            deliverable_panel)
        self.assertIn(
            'href="/api/ai/reports/%d/deliverables/%d/pdf/download"' % (report_id, did),
            deliverable_panel)

        # 访客不显示报告工作区入口
        self.assertNotIn('#deliverables', deliverable_panel)
        self.assertNotIn('查看成果与跟进', body)
        self.assertNotIn('/project/%d/report/%d#deliverables' % (self.project_id, report_id), body)

        # 旧访客只读口径不被破坏
        self.assertIn('资料与依据', body)
        self.assertIn('AI 任务', body)
        self.assertIn('候选事实', body)
        for forbidden in (
            'id="reportCard"', 'factAction(', 'id="verifyAllBtn"', 'id="tab-archive"',
            'id="panel-archive"', 'id="tab-logs"', 'id="uploadForm"', 'parseAttachment(',
            'data-wb-confirm-delete',
        ):
            self.assertNotIn(forbidden, body, forbidden)

        # 空成果时访客不显示去“我的工作/报告工作区”的引导
        from web.extensions import db
        from web.report_models import Report, ReportDeliverable
        with self.app.app_context():
            ReportDeliverable.query.delete()
            Report.query.delete()
            db.session.commit()
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn('暂无 AI 生成成果文件', body)
        empty = self._between(body, 'id="deliverableEmpty"', '</div>')
        self.assertIn('在报告工作区生成正式成果后会列在这里；上传的项目资料不会进入此处。', empty)
        self.assertNotIn('/my_projects', empty)
        self.assertNotIn('前往我的工作', empty)

        # 未关联访客仍被重定向回首页
        self._login('visitor_free')
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers.get('Location', '').endswith('/home'),
                        resp.headers.get('Location', ''))

    # ---------- 3. 空成果/无报告/仅报告：空态与项目隔离 ----------
    def test_empty_state_and_project_isolation(self):
        self._create_attachment('material', '仅上传的项目资料.pdf', project_id=self.empty_project_id)
        self._create_attachment('report', '仅上传的历史成果类资料.pdf', project_id=self.empty_project_id)

        main_report = self._create_report(self.project_id, '主项目专属报告')
        self._create_deliverable(main_report, 'MAIN-V1.0-9371', status='已生成',
                                 word_path='%d/v1.docx' % main_report,
                                 project_id=self.project_id)
        other_report = self._create_report(self.other_project_id, '其它项目专属报告')
        self._create_deliverable(other_report, 'OTHER-V1.0-4826', status='已生成',
                                 word_path='%d/v1.docx' % other_report,
                                 project_id=self.other_project_id)

        self._login('owner')

        # 无报告：空态 + 说明 + 非访客引导；上传的资料不进入成果列表
        resp = self.client.get('/project/detail/%d' % self.empty_project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn('id="deliverableEmpty"', body)
        self.assertIn('暂无 AI 生成成果文件', body)
        empty = self._between(body, 'id="deliverableEmpty"', '</div>')
        self.assertIn('在报告工作区生成正式成果后会列在这里；上传的项目资料不会进入此处。', empty)
        self.assertIn('href="/my_projects"', empty)
        self.assertIn('前往我的工作', empty)
        self.assertNotIn('data-deliverable-id', body)
        self.assertNotIn('id="deliverableList"', body)
        self.assertNotIn('MAIN-V1.0-9371', body)
        self.assertNotIn('OTHER-V1.0-4826', body)
        self.assertIn('仅上传的项目资料.pdf', body)
        self.assertIn('仅上传的历史成果类资料.pdf', body)

        # 只有报告、尚未生成成果：仍是空态，不报错
        self._create_report(self.empty_project_id, '空项目已有报告但无成果')
        resp = self.client.get('/project/detail/%d' % self.empty_project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn('暂无 AI 生成成果文件', body)
        self.assertNotIn('data-deliverable-id', body)
        self.assertNotIn('id="deliverableList"', body)

        # 项目隔离：当前项目页不含其它项目的成果编号/报告名，反之亦然
        body_main = self.client.get('/project/detail/%d' % self.project_id).get_data(as_text=True)
        self.assertIn('MAIN-V1.0-9371', body_main)
        self.assertIn('主项目专属报告', body_main)
        self.assertNotIn('OTHER-V1.0-4826', body_main)
        self.assertNotIn('其它项目专属报告', body_main)

        body_other = self.client.get('/project/detail/%d' % self.other_project_id).get_data(as_text=True)
        self.assertIn('OTHER-V1.0-4826', body_other)
        self.assertIn('其它项目专属报告', body_other)
        self.assertNotIn('MAIN-V1.0-9371', body_other)
        self.assertNotIn('主项目专属报告', body_other)

    # ---------- 4. 报告映射缺失回退；admin/other 工程师的工作区入口 ----------
    def test_fallback_report_label_and_other_roles_see_workspace_link(self):
        # 成果指向的报告不在当前项目的报告映射中：回退“报告 #id”，不报错
        foreign_report = self._create_report(self.other_project_id, '外部报告（映射缺失）')
        fallback_id = self._create_deliverable(
            foreign_report, 'FALLBACK-01', status='已归档', word_path='x.docx',
            project_id=self.project_id)

        self._login('owner')
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        deliverable_panel = self._between(body, 'id="panel-deliverables"', 'id="panel-tasks"')
        self.assertIn('报告 #%d' % foreign_report, deliverable_panel)
        self.assertIn('FALLBACK-01', deliverable_panel)
        self.assertIn('data-deliverable-id="%d"' % fallback_id, deliverable_panel)
        self.assertNotIn('外部报告（映射缺失）', body)

        # 正常报告 + 成果：other 工程师与 admin 都能看到工作区链接和下载链接
        report_id = self._create_report(self.project_id, self.UNIQUE_REPORT)
        did = self._create_deliverable(
            report_id, self.CODE_GENERATED, status='已生成',
            word_path='%d/v1.docx' % report_id, pdf_path='%d/v1.pdf' % report_id)
        for key in ('other', 'admin'):
            self._login(key)
            resp = self.client.get('/project/detail/%d' % self.project_id)
            self.assertEqual(resp.status_code, 200, key)
            body = resp.get_data(as_text=True)
            deliverable_panel = self._between(body, 'id="panel-deliverables"', 'id="panel-tasks"')
            self.assertIn(self.CODE_GENERATED, deliverable_panel, key)
            self.assertIn(
                'href="/project/%d/report/%d#deliverables"' % (self.project_id, report_id),
                deliverable_panel, key)
            self.assertIn('查看成果与跟进', deliverable_panel, key)
            self.assertIn(
                'href="/api/ai/reports/%d/deliverables/%d/download"' % (report_id, did),
                deliverable_panel, key)

    # ---------- 5. 新增区无内联事件/样式/脚本；JS hash alias ----------
    def test_new_markup_has_no_inline_handlers_and_js_has_hash_aliases(self):
        report_id = self._create_report(self.project_id, self.UNIQUE_REPORT)
        self._create_deliverable(report_id, self.CODE_GENERATED, status='已生成',
                                 word_path='%d/v1.docx' % report_id,
                                 pdf_path='%d/v1.pdf' % report_id)
        self._login('owner')
        body = self.client.get('/project/detail/%d' % self.project_id).get_data(as_text=True)

        tab = self._between(body, 'id="tab-deliverables"', '</button>')
        panel = self._between(body, 'id="panel-deliverables"', 'id="panel-tasks"')
        for name, fragment in (('tab-deliverables', tab), ('panel-deliverables', panel)):
            self.assertIsNone(re.search(r'\son[a-z]+\s*=', fragment, re.I),
                              '%s 不应有内联事件处理器' % name)
            self.assertNotIn(' style=', fragment, name)
            self.assertNotIn('<script', fragment.lower(), name)
            self.assertNotIn('innerHTML', fragment, name)
        for forbidden in ('id="deliverablesWrap"', 'generateReportDeliverable', 'loadReportDeliverables'):
            self.assertNotIn(forbidden, body, forbidden)

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        js_path = os.path.join(base_dir, 'web', 'static', 'js', 'workbench.js')
        with open(js_path, 'r', encoding='utf-8') as handle:
            js = handle.read()
        # 新页签 hash 直达；既有 alias 不丢失
        for alias in ("'deliverables': 'deliverables'", "'outputs': 'deliverables'",
                      "'tasks': 'tasks'", "'logs': 'logs'", "'materials': 'files'"):
            self.assertIn(alias, js, alias)

        css_path = os.path.join(base_dir, 'web', 'static', 'css', 'workbench.css')
        with open(css_path, 'r', encoding='utf-8') as handle:
            css = handle.read()
        for selector in ('.wb-deliverable-list', '.wb-deliverable', '.wb-deliverable-main',
                         '.wb-deliverable-info', '.wb-deliverable-actions',
                         '.wb-deliverable-note'):
            self.assertIn(selector, css, selector)
        self.assertIn('overflow-wrap: anywhere', css)


if __name__ == '__main__':
    unittest.main()

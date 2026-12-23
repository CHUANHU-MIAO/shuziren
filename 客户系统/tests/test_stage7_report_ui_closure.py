"""阶段 7 今日主线 B：报告编制页面最小闭环回归测试。

覆盖：
1. 阶段 5 报告类 8 个全码工作流（WF-04/05/06/07/08/09/11/12）在 execute_task
   发往 Dify 的最终 inputs 中强制绑定 task_id/project_id，覆盖任务 payload
   与步骤 input_reference 两条路径中的伪造值；其他工作流（WF-01/02/03/FACT
   及自定义）行为不变；
2. 章节保存未带 source_reference 时沿用上一版；显式空数组可清空；恢复历史
   版本时沿用被恢复版本的来源引用；
3. 页面 HTML 含报告状态、章节审核、正式成果、定时跟进、任务结果查看与
   AI 质量审查 / 章节起草入口，权限标志按管理员/项目创建者区分；
4. 页面使用的 API 链路：章节送审与人工审核（退回→重新送审→通过）、报告
   →已完成自动生成 4 天后跟进、跟进执行、成果生成前置检查 409 返回
   problems/checks。

测试使用临时 SQLite 与合成数据；凭据运行时随机生成。
"""

import datetime
import json
import re
import secrets
import tempfile
import unittest


CRED = {
    'password': 'Ui7-' + secrets.token_urlsafe(18),
    'secret_key': secrets.token_urlsafe(32),
    'token': 'svc-' + secrets.token_urlsafe(24),
}

REPORT_WORKFLOWS = {
    'wf-04-project-background',
    'wf-05-construction-conditions',
    'wf-06-market-analysis',
    'wf-07-investment-assist',
    'wf-08-finance-assist',
    'wf-09-energy-assist',
    'wf-11-report-section-drafting',
    'wf-12-report-quality-review',
}


class ReportUiClosureTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-ui-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_TASK_RETRY_BACKOFF_SECONDS',
            'AI_TASK_MAX_RETRIES', 'AI_SERVICE_TOKEN',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + cls._tempdir.name.replace('\\', '/') + '/stage7_ui.db')
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = 'Ui7Init-' + secrets.token_urlsafe(12)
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

        now = datetime.datetime.utcnow()
        with cls.app.app_context():
            users = {}
            for key, role in (('owner', 'engineer'), ('other', 'engineer'),
                              ('admin', 'admin'), ('visitor', 'visitor')):
                user = User(username='ui7-%s' % key, role=role, last_active_time=now)
                user.set_password(CRED['password'])
                db.session.add(user)
                users[key] = user
            db.session.flush()
            project = Project(name='阶段7页面闭环测试项目', user_id=users['owner'].id, is_valid=1)
            db.session.add(project)
            db.session.flush()
            users['visitor'].visitor_projects_rel = [project]
            db.session.commit()
            cls.user_ids = {key: user.id for key, user in users.items()}
            cls.project_id = project.id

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
        from web.ai_models import AiTask, AiTaskFile, AiTaskLog, AiTaskStep, WorkflowRun
        from web.extensions import db
        with self.app.app_context():
            for model in (AiTaskLog, WorkflowRun, AiTaskStep, AiTaskFile, AiTask):
                model.query.delete()
            db.session.commit()
        self._logout()

    def _logout(self):
        self.client.get('/auth/logout')

    def _login(self, key):
        self._logout()
        resp = self.client.post('/auth/login', data={
            'username': 'ui7-%s' % key, 'password': CRED['password']})
        self.assertEqual(resp.status_code, 302, key)

    def _create_report(self, name):
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': name, 'template_type': 'government'})
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        return resp.get_json()['data']['id']

    def _leaf_section(self, report_id):
        resp = self.client.get('/api/ai/reports/%d' % report_id)
        self.assertEqual(resp.status_code, 200)
        tree = resp.get_json()['data']['sections']
        for chapter in tree:
            if chapter.get('children'):
                return chapter['children'][0]['id']
        return tree[0]['id']

    # ---------- 后端：报告类工作流强制注入 ----------

    def test_report_workflow_constant_matches_build_script_full_codes(self):
        from web.services.ai_task_service import REPORT_WORKFLOW_CODES
        self.assertEqual(REPORT_WORKFLOW_CODES, REPORT_WORKFLOWS)

    def test_report_workflows_inject_task_and_project_override_forged_values(self):
        from tests.test_stage1_ai_tasks import FakeDifyClient, ok_result
        from web.ai_models import AiTask, WorkflowRun
        from web.services.ai_task_service import create_task, process_next_task
        with self.app.app_context():
            for code in sorted(REPORT_WORKFLOWS):
                # 路径 1：任务 input_payload
                task = create_task(
                    self.project_id, self.user_ids['owner'], '报告编制', '注入-任务-' + code,
                    workflow_code=code,
                    input_payload={
                        'task_id': 987654, 'project_id': 987655,
                        'report_id': 321, 'section_id': 654, 'knowledge_query': 'q',
                    })
                fake = FakeDifyClient([ok_result({'summary': 'ok'})])
                done = process_next_task(client=fake)
                self.assertEqual(done.id, task.id, code)
                self.assertEqual(len(fake.calls), 1, code)
                sent = fake.calls[0]['inputs']
                self.assertEqual(sent.get('task_id'), task.id, code)
                self.assertEqual(sent.get('project_id'), self.project_id, code)
                self.assertEqual(sent.get('report_id'), 321, code)
                self.assertEqual(sent.get('section_id'), 654, code)
                stored = AiTask.query.get(task.id)
                snapshot = json.loads(
                    WorkflowRun.query.filter_by(task_id=stored.id).one().input_snapshot)
                self.assertEqual(snapshot['inputs']['task_id'], task.id, code)
                self.assertEqual(snapshot['inputs']['project_id'], self.project_id, code)

                # 路径 2：步骤 input_reference（优先于任务 payload）
                task2 = create_task(
                    self.project_id, self.user_ids['owner'], '报告编制', '注入-步骤-' + code,
                    workflow_code=code,
                    input_payload={'task_id': 111, 'project_id': 222, 'report_id': 1},
                    steps=[{
                        'step_code': 'run_workflow', 'step_name': '调用工作流',
                        'input_payload': {
                            'task_id': 333, 'project_id': 444,
                            'report_id': 777, 'section_id': 888, 'knowledge_query': 'k',
                        },
                    }])
                fake2 = FakeDifyClient([ok_result({'summary': 'ok'})])
                done2 = process_next_task(client=fake2)
                self.assertEqual(done2.id, task2.id, code)
                sent2 = fake2.calls[0]['inputs']
                self.assertEqual(sent2.get('task_id'), task2.id, code)
                self.assertEqual(sent2.get('project_id'), self.project_id, code)
                self.assertEqual(sent2.get('report_id'), 777, code)
                self.assertEqual(sent2.get('section_id'), 888, code)
                self.assertEqual(sent2.get('knowledge_query'), 'k', code)
                self.assertEqual(AiTask.query.filter_by(status='待执行').count(), 0)

    def test_non_report_workflows_keep_existing_input_behavior(self):
        from tests.test_stage1_ai_tasks import FakeDifyClient, ok_result
        from web.services.ai_task_service import create_task, process_next_task
        with self.app.app_context():
            # WF-01：不注入 task_id（保持调用方传入），project_id 仍由既有项目上下文补全
            task = create_task(
                self.project_id, self.user_ids['owner'], '资料分析', 'wf01不改写',
                workflow_code='wf-01-project-analysis',
                input_payload={'task_id': 777, 'project_id': 666, 'query': '保留查询'})
            fake = FakeDifyClient([ok_result({'summary': 'ok'})])
            process_next_task(client=fake)
            sent = fake.calls[0]['inputs']
            self.assertEqual(sent['task_id'], 777)
            self.assertEqual(sent['query'], '保留查询')
            self.assertEqual(sent['project_id'], self.project_id)

            for code in ('wf-02-completeness-check', 'wf-fact-extraction',
                         'wf-03-policy-standard-research'):
                task = create_task(
                    self.project_id, self.user_ids['owner'], '资料分析', '非报告-' + code,
                    workflow_code=code,
                    input_payload={'task_id': 4321, 'project_id': 8765, 'query': 'q'})
                fake = FakeDifyClient([ok_result({'summary': 'ok'})])
                process_next_task(client=fake)
                sent = fake.calls[0]['inputs']
                self.assertEqual(sent['task_id'], 4321, code)

            task = create_task(
                self.project_id, self.user_ids['owner'], '自定义', '自定义工作流',
                workflow_code='custom-workflow',
                input_payload={'task_id': 11, 'project_id': 22, 'any': 'x'})
            fake = FakeDifyClient([ok_result({'summary': 'ok'})])
            process_next_task(client=fake)
            sent = fake.calls[0]['inputs']
            self.assertEqual(sent['task_id'], 11)
            self.assertEqual(sent['project_id'], 22)
            self.assertEqual(sent['any'], 'x')

    # ---------- 后端：source_reference 沿用上一版 ----------

    def test_source_reference_inherited_on_save_and_restore(self):
        self._login('owner')
        report_id = self._create_report('来源引用沿用测试报告')
        section_id = self._leaf_section(report_id)
        refs = [
            {'type': 'fact', 'ref_id': 1, 'label': '项目基础信息表'},
            {'type': 'file', 'ref_id': 2, 'label': '建设方案'},
        ]
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': 'V1 正文', 'source_reference': refs})
        self.assertEqual(resp.status_code, 201)
        v1 = resp.get_json()['data']
        self.assertEqual(v1['version_number'], 1)
        self.assertEqual(v1['source_reference'], refs)

        # 未携带 source_reference：沿用上一版（不清空）
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': 'V2 正文（页面保存未带来源引用）'})
        self.assertEqual(resp.status_code, 201)
        v2 = resp.get_json()['data']
        self.assertEqual(v2['version_number'], 2)
        self.assertEqual(v2['source_reference'], refs)

        # 显式空数组：允许清空
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': 'V3 正文（显式清空）', 'source_reference': []})
        self.assertEqual(resp.status_code, 201)
        v3 = resp.get_json()['data']
        self.assertEqual(v3['version_number'], 3)
        self.assertEqual(v3['source_reference'], [])

        # 恢复历史 V1：新版本沿用被恢复 V1 的来源引用，而非当前 V3 的空数组
        resp = self.client.post('/api/ai/sections/%d/versions/%d/restore'
                                % (section_id, v1['id']))
        self.assertEqual(resp.status_code, 201)
        v4 = resp.get_json()['data']
        self.assertEqual(v4['version_number'], 4)
        self.assertEqual(v4['source_reference'], refs)

        versions = self.client.get('/api/ai/sections/%d/versions' % section_id).get_json()['data']
        self.assertEqual([row['version_number'] for row in versions], [4, 3, 2, 1])
        self.assertEqual(versions[0]['source_reference'], refs)
        self.assertEqual(versions[1]['source_reference'], [])

    # ---------- 页面 HTML：控件与权限锚点 ----------

    def _workspace_config(self, body):
        """从报告工作区页面解析 window.REPORT_WORKSPACE 配置。"""
        matched = re.search(r'window\.REPORT_WORKSPACE\s*=\s*(\{.*?\})\s*;', body, re.S)
        self.assertIsNotNone(matched, '报告工作区缺少 window.REPORT_WORKSPACE 配置')
        return json.loads(matched.group(1))

    def test_page_contains_closure_controls_and_permission_flags(self):
        self._login('owner')
        # 1) 项目详情页原地升级为工作台：只留报告摘要/下一步主入口，旧深水区控件迁出
        resp = self.client.get('/project/detail/%d' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        for anchor in ('id="reportCard"', 'id="wb-stages"', 'id="wbNextLink"',
                       'id="wbReportReview"', 'js/workbench.js'):
            self.assertIn(anchor, body, anchor)
        for old_anchor in ('id="reportSelect"', 'id="reportStatusWrap"',
                           'id="deliverablesWrap"', 'id="followupsWrap"',
                           'id="reportActionMsg"'):
            self.assertNotIn(old_anchor, body, old_anchor)

        # 2) 报告工作区：原报告闭环控件、文案与接口链路迁到三栏工作区
        resp = self.client.get('/project/%d/report' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        cfg = self._workspace_config(body)
        self.assertEqual(cfg['projectId'], self.project_id)
        self.assertIsNone(cfg['initialReportId'])
        self.assertEqual(cfg['role'], 'engineer')
        self.assertTrue(cfg['isOwner'])
        self.assertTrue(cfg['canEdit'])
        self.assertTrue(cfg['canReview'])
        for anchor in (
            'id="rwReportSelect"', 'id="rwReportStatus"', 'id="rwAdvanceBtn"',
            'id="rwOutline"', 'id="rwEditContent"', 'id="rwSaveBtn"',
            'id="rwSendBtn"', 'id="rwReviewBody"', 'id="rwDraftBtn"',
            'id="rwQualityBtn"', 'id="rwQualityResult"', 'id="rwConsistencyBtn"',
            'id="rwGenerateBtn"', 'id="rwDeliverables"', 'id="rwFollowups"',
            'js/report_workspace.js',
        ):
            self.assertIn(anchor, body, anchor)
        for text in ('生成前检查', '生成 Word 成果', 'AI 起草本章', '质量审查',
                     '送审', '保存为新版本', '跟进'):
            self.assertIn(text, body, text)

        # 工作区 JS 必须覆盖原闭环的接口与任务解析（页面已不再内联大段 JS）
        js = self.client.get('/static/js/report_workspace.js').get_data(as_text=True)
        for token in ('/consistency', '/deliverables', '/followups',
                      'review_result', '/review', 'source_reference',
                      'wf-12-report-quality-review', 'wf-11-report-section-drafting',
                      '报告状态变为已完成', 'result_payload'):
            self.assertIn(token, js, token)
        self.assertNotIn('innerHTML', js, '报告工作区 JS 不得用 innerHTML 拼动态文本')

    def test_page_permissions_for_other_engineer_visitor_and_admin(self):
        self._login('other')
        resp = self.client.get('/project/%d/report' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        cfg = self._workspace_config(body)
        self.assertTrue(cfg['canEdit'])
        self.assertFalse(cfg['canReview'])
        self.assertFalse(cfg['isOwner'])
        self.assertEqual(cfg['role'], 'engineer')

        self._login('visitor')
        body = self.client.get('/project/detail/%d' % self.project_id).get_data(as_text=True)
        # 访客不显示报告编制卡（包含状态/成果/跟进子区）
        self.assertNotIn('id="reportCard"', body)
        self.assertNotIn('id="wbNextLink"', body)
        # 访客不能进入报告工作区：已授权访客也被挡回项目工作台
        resp = self.client.get('/project/%d/report' % self.project_id)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers['Location'].endswith(
            '/project/detail/%d' % self.project_id), resp.headers['Location'])
        self.assertNotIn('id="rwGenerateBtn"', resp.get_data(as_text=True))

        self._login('admin')
        body = self.client.get('/project/detail/%d' % self.project_id).get_data(as_text=True)
        self.assertIn('id="reportCard"', body)
        resp = self.client.get('/project/%d/report' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        cfg = self._workspace_config(body)
        self.assertEqual(cfg['role'], 'admin')
        self.assertFalse(cfg['isOwner'])
        self.assertTrue(cfg['canEdit'])
        self.assertTrue(cfg['canReview'])
        self.assertIn('id="rwGenerateBtn"', body)

    # ---------- 页面使用的 API 链路 ----------

    def test_review_resubmit_report_status_followup_and_consistency_chain(self):
        self._login('owner')
        report_id = self._create_report('闭环链路测试报告')
        section_id = self._leaf_section(report_id)
        refs = [{'type': 'fact', 'ref_id': 1, 'label': '项目基础信息'}]

        # 生成前检查：无版本/未审核时返回 409 problems/checks（页面按该结构渲染）
        resp = self.client.post('/api/ai/reports/%d/deliverables' % report_id, json={})
        self.assertEqual(resp.status_code, 409)
        conflict = resp.get_json()
        self.assertIn('problems', conflict)
        self.assertIn('checks', conflict)
        self.assertTrue(any(p.get('code') == 'UNREVIEWED_SECTIONS'
                            for p in conflict['problems']))
        consist = self.client.get('/api/ai/reports/%d/consistency' % report_id)
        self.assertEqual(consist.status_code, 200)
        self.assertIn('unreviewed_sections', consist.get_json()['data'])

        # 保存 V1（待编制自动转编制中）→ 送审 → 待人工审核
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': '第一版正文', 'source_reference': refs})
        self.assertEqual(resp.status_code, 201)
        v1_id = resp.get_json()['data']['id']
        resp = self.client.post('/api/ai/sections/%d/status' % section_id,
                                json={'section_status': '待人工审核'})
        self.assertEqual(resp.status_code, 200)

        # 审核退回修改
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                % (section_id, v1_id),
                                json={'review_result': '退回修改', 'review_comment': '补充依据'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '退回修改')

        # 页面送审逻辑：退回修改先回编制中，再送待人工审核
        for status in ('编制中', '待人工审核'):
            resp = self.client.post('/api/ai/sections/%d/status' % section_id,
                                    json={'section_status': status})
            self.assertEqual(resp.status_code, 200, status)
        resp = self.client.post('/api/ai/sections/%d/versions' % section_id,
                                json={'content': '第二版正文（按意见修改）'})
        self.assertEqual(resp.status_code, 201)
        v2_id = resp.get_json()['data']['id']
        self.assertEqual(resp.get_json()['data']['source_reference'], refs)
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                % (section_id, v2_id),
                                json={'review_result': '通过', 'review_comment': '同意'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['section']['section_status'], '已审核')

        # 报告状态合法流转到已完成 → 自动生成待跟进（约 4 天后）
        for status in ('编制中', '审核中', '待确认', '已完成'):
            resp = self.client.patch('/api/ai/reports/%d/status' % report_id,
                                     json={'report_status': status})
            self.assertEqual(resp.status_code, 200, status)
        followups = self.client.get('/api/ai/reports/%d/followups' % report_id).get_json()['data']
        self.assertEqual(len(followups), 1)
        followup = followups[0]
        self.assertEqual(followup['status'], '待跟进')
        scheduled = datetime.datetime.fromisoformat(
            followup['scheduled_at'].replace('Z', ''))
        self.assertGreater(scheduled, datetime.datetime.utcnow() + datetime.timedelta(days=3))

        # 立即执行 → 已跟进，checks 可展开
        resp = self.client.post('/api/ai/followups/%d/execute' % followup['id'])
        self.assertEqual(resp.status_code, 200)
        executed = resp.get_json()['data']
        self.assertEqual(executed['status'], '已跟进')
        self.assertIsNotNone(executed['executed_at'])
        self.assertIn('business_status', executed['checks'])
        self.assertIn('directory', executed['checks'])

        # 非法状态流转返回可读 400
        resp = self.client.patch('/api/ai/reports/%d/status' % report_id,
                                 json={'report_status': '编制中'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('不允许', resp.get_json()['error'])

        # 非创建者审核 403 / 访客不满足条件 403（页面按角色隐藏）
        self._login('other')
        resp = self.client.post('/api/ai/sections/%d/versions/%d/review'
                                % (section_id, v2_id),
                                json={'review_result': '通过'})
        self.assertEqual(resp.status_code, 403)

    def test_wf12_task_detail_exposes_problems_payload_for_ui_rendering(self):
        from web.ai_models import AiTask
        from web.extensions import db
        from web.services.ai_task_service import create_task
        self._login('owner')
        problems_json = json.dumps([
            {'level': '高', 'section': '1.1 项目概况', 'issue': '投资金额前后不一致',
             'suggestion': '统一为 120 万元', 'need_human': True},
            {'level': '低', 'section': '2 建设背景', 'issue': '引用年份格式不统一',
             'suggestion': '统一为四位年份', 'need_human': False},
        ], ensure_ascii=False)
        with self.app.app_context():
            task = create_task(
                self.project_id, self.user_ids['owner'], '报告质量审查', 'WF-12结果展示测试',
                workflow_code='wf-12-report-quality-review',
                input_payload={'report_id': 1})
            task.status = '已完成'
            task.result_payload = json.dumps({
                'problems': problems_json, 'report_title': '测试报告',
            }, ensure_ascii=False)
            task.result_summary = '截断摘要'  # 页面不应依赖该字段展示问题清单
            db.session.commit()
            task_id = task.id
        resp = self.client.get('/api/ai/tasks/%d' % task_id)
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['workflow_code'], 'wf-12-report-quality-review')
        self.assertEqual(data['result_payload']['report_title'], '测试报告')
        parsed = json.loads(data['result_payload']['problems'])
        self.assertEqual(parsed[0]['level'], '高')
        self.assertEqual(parsed[0]['need_human'], True)
        for key in ('steps', 'workflow_runs', 'logs', 'result_payload', 'error_message'):
            self.assertIn(key, data)

        # 非登录不可访问任务详情
        self._logout()
        self.assertIn(self.client.get('/api/ai/tasks/%d' % task_id).status_code, (302, 401))


if __name__ == '__main__':
    unittest.main()

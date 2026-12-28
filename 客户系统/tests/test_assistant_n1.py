"""编制助手 N1 后端端到端测试（合成数据、临时 SQLite、不连 Dify/生产）。

覆盖：项目对话与带来源问答、许愿替换变更集（先确认后应用）、过期/放弃、增量版本与快照、
回滚=新版本（含 304 必备章节保留 / 锁定拒绝）、历史版本下载、时间线聚合、整本生成计划确认
建任务、304 结构校验拦截、权限边界。
"""

import datetime
import io
import json
import secrets
import tempfile
import unittest


CRED = {
    'initial_password': 'Asst-' + secrets.token_urlsafe(18),
    'secret_key': secrets.token_urlsafe(32),
}


class AssistantN1Test(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-assistant-n1-')
        keys = ['BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER', 'STANDARD_FILES_FOLDER',
                'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD', 'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN']
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + cls._tempdir.name + '/assistant.db'
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = CRED['initial_password']
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = None

        from web.app import create_app
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

        from web.extensions import db
        from web.models import Project, User
        with cls.app.app_context():
            users = {}
            for name, role in (('admin', 'admin'), ('engineer', 'engineer'), ('engineer2', 'engineer'),
                               ('visitor', 'visitor')):
                user = User(username='asst-' + name, role=role)
                user.set_password(CRED['initial_password'])
                user.last_active_time = datetime.datetime.utcnow()
                db.session.add(user)
                db.session.flush()
                users[name] = user.id
            cls.users = users
            project = Project(name='编制助手N1合成测试项目', user_id=users['engineer'], is_valid=1,
                              project_type='可行性研究报告', location='合成测试地点')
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

    def _login(self, name='engineer'):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={'username': 'asst-' + name, 'password': CRED['initial_password']})
        self.assertIn(resp.status_code, (200, 302))

    def _create_report(self, name='合成测试可研报告', template='government'):
        resp = self.client.post('/api/ai/projects/%d/reports' % self.project_id,
                                json={'report_name': name, 'template_type': template})
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        return resp.get_json()['data']

    def _section(self, report_id, code):
        from web.extensions import db
        from web.report_models import ReportSection
        with self.app.app_context():
            return db.session.query(ReportSection).filter_by(report_id=report_id, section_code=code).first()

    def _set_section_content(self, report_id, code, content):
        sec = self._section(report_id, code)
        self.assertIsNotNone(sec)
        resp = self.client.post('/api/ai/sections/%d/versions' % sec.id,
                                json={'content': content, 'change_summary': '初始合成稿'})
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        return sec.id

    def _send(self, content, report_id=None, section_id=None):
        payload = {'content': content}
        if report_id is not None:
            payload['report_id'] = report_id
        if section_id is not None:
            payload['section_id'] = section_id
        return self.client.post('/api/ai/projects/%d/assistant/messages' % self.project_id, json=payload)

    # ---- tests ----

    def test_01_conversation_and_source_backed_answers(self):
        self._login('engineer')
        resp = self.client.get('/api/ai/projects/%d/assistant' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['messages'], [])

        from web.extensions import db
        from web.models import Attachment
        with self.app.app_context():
            db.session.add(Attachment(project_id=self.project_id, filename='合成合同-已签回.pdf',
                                      save_name='synthetic-contract.pdf', file_type='contract',
                                      upload_user='asst-engineer'))
            db.session.commit()
        resp = self._send('合同签回来了吗？')
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        data = resp.get_json()['data']
        self.assertIn('answer', data['message']['kind'])
        self.assertIn('合成合同-已签回.pdf', data['message']['content'])
        self.assertIn('合同状态', data['message']['content'])
        self.assertTrue(data['message']['meta']['sources'])
        self.assertTrue(any(s['type'] == 'file' for s in data['message']['meta']['sources']))

        resp = self._send('项目结款了没有？')
        self.assertEqual(resp.status_code, 200)
        content = resp.get_json()['data']['message']['content']
        self.assertIn('结款状态', content)
        self.assertIn('未填写', content)

    def test_02_change_set_preview_apply_and_trace(self):
        self._login('engineer')
        report = self._create_report('助手测试报告A')
        type(self).report_a = report['id']
        type(self).section_a = self._set_section_content(
            self.report_a, '1.2', '项目单位：磁县中心敬老院。\n本项目为合成测试敬老院改造项目。')
        resp = self._send('把第1.2章的“磁县中心敬老院”改成“磁县民政局”', report_id=self.report_a)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        data = resp.get_json()['data']
        cs = data['change_set']
        self.assertIsNotNone(cs)
        self.assertEqual(cs['kind'], 'section_modify')
        self.assertEqual(cs['status'], '待确认')
        self.assertEqual(len(cs['items']), 1)
        self.assertIn('磁县民政局', cs['items'][0]['new_content'])
        self.assertIn('磁县中心敬老院', cs['items'][0]['diff_text'])
        self.assertIn('-', cs['items'][0]['diff_text'])
        self.assertEqual(cs['items'][0]['status'], '待确认')

        # 确认前不写入：当前版本仍是 V1，内容未变
        from web.extensions import db
        from web.report_models import ReportSection, ReportSectionVersion
        with self.app.app_context():
            sec = ReportSection.query.get(self.section_a)
            before = ReportSectionVersion.query.get(sec.current_version_id)
            self.assertEqual(before.version_number, 1)
            self.assertIn('磁县中心敬老院', before.content)
            old_version_id = before.id

        resp = self.client.get('/api/ai/projects/%d/assistant' % self.project_id)
        self.assertTrue(any(p['id'] == cs['id'] for p in resp.get_json()['data']['pending_change_sets']))

        resp = self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id'])
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        applied = resp.get_json()['data']
        self.assertEqual(applied['change_set']['status'], '已应用')
        self.assertEqual(len(applied['applied']), 1)
        self.assertEqual(applied['applied'][0]['version_number'], 2)
        self.assertEqual(applied['stale'], [])
        snap = applied['snapshot']
        self.assertIsNotNone(snap)
        self.assertEqual(snap['snapshot_code'], 'R1')
        self.assertEqual(snap['source_type'], 'assistant_change')
        self.assertEqual(len(snap['changed_sections']), 1)
        self.assertEqual(snap['changed_sections'][0]['to_version_number'], 2)

        with self.app.app_context():
            sec = ReportSection.query.get(self.section_a)
            current = ReportSectionVersion.query.get(sec.current_version_id)
            self.assertEqual(current.version_number, 2)
            self.assertIn('磁县民政局', current.content)
            self.assertNotIn('磁县中心敬老院', current.content)
            old = ReportSectionVersion.query.get(old_version_id)
            self.assertIn('磁县中心敬老院', old.content)
            self.assertEqual(current.source_change_item_id, cs['items'][0]['id'])
            self.assertTrue(current.content_hash)

        # 重复应用 409
        self.assertEqual(self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id']).status_code, 409)

        content = self._send('这个项目改过几次？', report_id=self.report_a).get_json()['data']['message']['content']
        self.assertIn('章节新增版本：2 个', content)
        self.assertIn('报告版本（快照）：1 个', content)
        content = self._send('为什么改过？', report_id=self.report_a).get_json()['data']['message']['content']
        self.assertIn('磁县民政局', content)
        self.assertIn('变更集', content)

    def test_03_stale_and_discard_never_write(self):
        self._login('engineer')
        # 基于当前 V2 内容生成方案
        resp = self._send('把第1.2章的“磁县民政局”改成“测试单位”', report_id=self.report_a)
        cs = resp.get_json()['data']['change_set']
        self.assertIsNotNone(cs)
        # 另一个人/操作抢先改了章节 → 生成 V3
        sec = self._section(self.report_a, '1.2')
        resp = self.client.post('/api/ai/sections/%d/versions' % sec.id,
                                json={'content': '项目单位：磁县民政局。\n补充说明。', 'change_summary': '他人并发修改'})
        self.assertEqual(resp.status_code, 201)
        resp = self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id'])
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['applied'], [])
        self.assertEqual(len(data['stale']), 1)
        self.assertEqual(data['change_set']['status'], '已过期')
        self.assertIsNone(data['snapshot'])
        with self.app.app_context():
            from web.extensions import db
            from web.report_models import ReportSection, ReportSectionVersion
            cur = ReportSectionVersion.query.get(db.session.get(ReportSection, self.section_a).current_version_id)
            self.assertIn('补充说明。', cur.content)
            self.assertNotIn('测试单位', cur.content)

        # 新方案 → 放弃，同样不写入
        cs2 = self._send('把第1.2章的“补充说明。”改成“保留说明。”', report_id=self.report_a).get_json()['data']['change_set']
        self.assertIsNotNone(cs2)
        resp = self.client.post('/api/ai/assistant/change-sets/%d/discard' % cs2['id'])
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['change_set']['status'], '已放弃')
        self.assertEqual(self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs2['id']).status_code, 409)
        with self.app.app_context():
            from web.extensions import db
            from web.report_models import ReportSection, ReportSectionVersion
            cur = ReportSectionVersion.query.get(db.session.get(ReportSection, self.section_a).current_version_id)
            self.assertNotIn('保留说明。', cur.content)

    def test_04_versions_rollback_and_download(self):
        self._login('engineer')
        # 在 V3（补充说明。）基础上应用一次修改 → 生成 R2
        cs = self._send('把第1.2章的“磁县民政局”改成“磁县养老服务中心”', report_id=self.report_a).get_json()['data']['change_set']
        self.assertIsNotNone(cs)
        resp = self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id'])
        self.assertEqual(resp.status_code, 200)
        r2 = resp.get_json()['data']['snapshot']
        self.assertEqual(r2['snapshot_code'], 'R2')
        self.assertEqual(r2['parent_snapshot_id'], r2['parent_snapshot_id'])
        self.assertIsNotNone(r2['parent_snapshot_id'])

        resp = self.client.get('/api/ai/reports/%d/versions' % self.report_a)
        self.assertEqual(resp.status_code, 200)
        versions = resp.get_json()['data']['versions']
        self.assertEqual(versions[0]['snapshot_code'], 'R2')
        self.assertGreaterEqual(len(versions), 2)
        r1 = [v for v in versions if v['snapshot_code'] == 'R1'][0]
        self.assertTrue(r1['items'])

        resp = self.client.get('/api/ai/reports/%d/versions/%d' % (self.report_a, r2['id']))
        self.assertEqual(resp.status_code, 200)
        detail = resp.get_json()['data']
        sec_item = [i for i in detail['items'] if i['section_id'] == self.section_a][0]
        self.assertIn('磁县养老服务中心', sec_item['content'])
        self.assertIn('补充说明', sec_item['content'])

        # 回滚到 R1 → 生成 R3，而不是删除 R2
        resp = self.client.post('/api/ai/reports/%d/versions/%d/rollback' % (self.report_a, r1['id']))
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        rb = resp.get_json()['data']
        self.assertTrue(rb['changed'])
        self.assertEqual(rb['snapshot']['snapshot_code'], 'R3')
        self.assertEqual(rb['snapshot']['source_type'], 'rollback')
        self.assertEqual(rb['snapshot']['source_ref_id'], r1['id'])
        with self.app.app_context():
            from web.extensions import db
            from web.report_models import ReportSection, ReportSectionVersion
            sec = db.session.get(ReportSection, self.section_a)
            cur = ReportSectionVersion.query.get(sec.current_version_id)
            self.assertEqual(cur.version_number, 5)  # V1 初始 / V2 修改 / V3 并发 / V4 修改应用 / V5 回滚
            self.assertIn('磁县民政局', cur.content)
            self.assertNotIn('磁县养老服务中心', cur.content)
            self.assertEqual(cur.review_status, '未审核')
            # 旧版本还在
            self.assertEqual(ReportSectionVersion.query.filter_by(section_id=sec.id).count(), 5)
        versions = self.client.get('/api/ai/reports/%d/versions' % self.report_a).get_json()['data']['versions']
        self.assertEqual(len([v for v in versions if v['snapshot_code'] in ('R1', 'R2', 'R3')]), 3)
        # 再次回滚到 R1：当前已与 R1 一致 → 不生成新版本
        resp = self.client.post('/api/ai/reports/%d/versions/%d/rollback' % (self.report_a, r1['id']))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()['data']['changed'])

        # 下载历史快照 / 章节历史版本
        resp = self.client.get('/api/ai/reports/%d/versions/%d/download' % (self.report_a, rb['snapshot']['id']))
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn('历史版本（非正式成果）', body)
        self.assertIn('磁县民政局', body)
        self.assertIn('attachment', resp.headers.get('Content-Disposition', ''))
        with self.app.app_context():
            from web.extensions import db
            from web.report_models import ReportSectionVersion
            old_ver = ReportSectionVersion.query.filter_by(section_id=self.section_a, version_number=2).first()
            vid = old_ver.id
        resp = self.client.get('/api/ai/sections/%d/versions/%d/download' % (self.section_a, vid))
        self.assertEqual(resp.status_code, 200)
        self.assertIn('attachment', resp.headers.get('Content-Disposition', ''))
        self.assertIn('磁县民政局', resp.get_data(as_text=True))

    def test_05_locked_rollback_denied_and_permissions(self):
        self._login('engineer')
        from web.extensions import db
        from web.report_models import ReportSection, ReportSnapshot, ReportSectionVersion
        # 先应用一次修改使当前与 R1 不同
        cs = self._send('把第1.2章的“磁县民政局”改成“锁定前修改”', report_id=self.report_a).get_json()['data']['change_set']
        self.assertIsNotNone(cs)
        self.assertEqual(self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id']).status_code, 200)
        with self.app.app_context():
            sec = db.session.get(ReportSection, self.section_a)
            r1 = ReportSnapshot.query.filter_by(report_id=self.report_a, snapshot_code='R1').first()
            before_version_id = sec.current_version_id
            sec.section_status = '已锁定'
            db.session.commit()
            r1_id = r1.id
        resp = self.client.post('/api/ai/reports/%d/versions/%d/rollback' % (self.report_a, r1_id))
        self.assertEqual(resp.status_code, 409)
        with self.app.app_context():
            sec = db.session.get(ReportSection, self.section_a)
            self.assertEqual(sec.current_version_id, before_version_id)

        # 访客（无授权）只读问答也拒绝
        self._login('visitor')
        self.assertEqual(self.client.get('/api/ai/projects/%d/assistant' % self.project_id).status_code, 403)
        self.assertEqual(self.client.get('/api/ai/reports/%d/versions' % self.report_a).status_code, 403)
        self.assertEqual(self.client.get('/api/ai/projects/%d/timeline' % self.project_id).status_code, 403)
        resp = self._send('把第1.2章的“磁县民政局”改成“访客不该写入”', report_id=self.report_a)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id']).status_code, 403)

    def test_06_timeline(self):
        self._login('engineer')
        resp = self.client.get('/api/ai/projects/%d/timeline' % self.project_id)
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertIn('counts', data)
        self.assertIn('section_versions', data['counts'])
        self.assertIn('report_versions', data['counts'])
        self.assertGreaterEqual(data['counts']['report_versions'], 3)
        types = {e['type'] for e in data['events']}
        self.assertIn('section_version', types)
        self.assertIn('report_version', types)
        self.assertIn('change_set', types)
        self.assertIn('attachment', types)
        for e in data['events'][:5]:
            self.assertRegex(e['time'], r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$')
            self.assertIn('reason', e)
            self.assertIn('actor', e)
        # 倒序
        times = [e['time'] for e in data['events']]
        self.assertEqual(times, sorted(times, reverse=True))

    def test_07_whole_generation_plan_confirm_creates_tasks(self):
        self._login('engineer')
        resp = self._send('帮我生成整本报告', report_id=self.report_a)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        data = resp.get_json()['data']
        self.assertEqual(data['message']['kind'], 'plan')
        cs = data['change_set']
        self.assertIsNotNone(cs)
        self.assertEqual(cs['kind'], 'report_generation')
        self.assertEqual(cs['status'], '待确认')
        self.assertTrue(cs['payload']['structure']['ok'])
        self.assertGreaterEqual(len(cs['items']), 38)

        resp = self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id'])
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        result = resp.get_json()['data']
        self.assertEqual(len(result['tasks']), len(cs['items']))
        self.assertEqual(result['change_set']['status'], '已应用')
        self.assertEqual(result['errors'], [])
        from web.extensions import db
        from web.ai_models import AiTask
        with self.app.app_context():
            tasks = AiTask.query.filter_by(project_id=self.project_id, task_type='wf-11-report-section-drafting').all()
            self.assertGreaterEqual(len(tasks), len(result['tasks']))
            task_ids = {t.id for t in tasks}
            self.assertTrue(all(t['id'] in task_ids for t in result['tasks']))
            sample = AiTask.query.get(result['tasks'][0]['id'])
            self.assertEqual(sample.workflow_code, 'wf-11-report-section-drafting')
            payload = json.loads(sample.input_payload)
            self.assertEqual(payload['report_id'], self.report_a)
        # 再次应用 → 409
        self.assertEqual(self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id']).status_code, 409)

        # 模拟所有计划任务成功回写：全部章节由计划任务生成后自动形成一个报告版本快照（且仅一次）
        from web.report_models import ReportSection, ReportSnapshot
        from web.services import assistant_service, report_service
        from web.assistant_models import AssistantChangeItem, AssistantChangeSet
        with self.app.app_context():
            tasks_by_section = {t['section_id']: t['id'] for t in result['tasks']}
            items = AssistantChangeItem.query.filter_by(change_set_id=cs['id']).all()
            before_snap_count = ReportSnapshot.query.filter_by(report_id=self.report_a).count()
            created = None
            for idx, item in enumerate(items):
                section = db.session.get(ReportSection, item.section_id)
                from web.report_models import ReportSectionVersion
                prev = ReportSectionVersion.query.get(section.current_version_id) if section.current_version_id else None
                if section.id == self.section_a and prev is not None:
                    new_content = prev.content  # 保留后续用例依赖的 1.2 正文内容
                else:
                    new_content = 'AI 合成整本内容 %s' % (section.section_code or '')
                ver = report_service.save_section_version(
                    section.id, {'content': new_content, 'change_summary': '整本生成测试'},
                    generated_by_task_id=tasks_by_section[section.id])
                created = assistant_service.maybe_create_generation_snapshot(tasks_by_section[section.id])
                if idx < len(items) - 1:
                    self.assertIsNone(created)  # 尚未全部完成不建整本快照
            # 检查最终一次调用创建的快照（若最后章节刚好是最后一个，created 非空）
            if created is None:
                created = assistant_service.maybe_create_generation_snapshot(tasks_by_section[items[-1].section_id])
            self.assertIsNotNone(created)
            self.assertEqual(created.source_type, 'assistant_generation')
            self.assertEqual(created.source_ref_id, cs['id'])
            changed = json.loads(created.changed_sections or '[]')
            self.assertEqual(len(changed), len(items))
            after = db.session.get(AssistantChangeSet, cs['id'])
            self.assertEqual(after.snapshot_id, created.id)
            self.assertEqual(ReportSnapshot.query.filter_by(report_id=self.report_a).count(), before_snap_count + 1)
            # 幂等：再次调用不重复创建
            again = assistant_service.maybe_create_generation_snapshot(tasks_by_section[items[-1].section_id])
            self.assertIsNone(again)
            self.assertEqual(ReportSnapshot.query.filter_by(report_id=self.report_a).count(), before_snap_count + 1)

    def test_08_single_chapter_draft_and_304_structure_guard(self):
        self._login('engineer')
        resp = self._send('生成第1章', report_id=self.report_a)
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['message']['kind'], 'task')
        self.assertIsNone(data['change_set'])
        self.assertEqual(len(data['tasks']), 4)
        codes = {t['section_code'] for t in data['tasks']}
        self.assertEqual(codes, {'1.1', '1.2', '1.3', '1.4'})
        # 终态后重复“生成第1章”应创建新任务，不被旧幂等键吞掉
        resp2 = self._send('生成第1章', report_id=self.report_a)
        data2 = resp2.get_json()['data']
        self.assertEqual(data2['message']['kind'], 'task')
        self.assertNotEqual({t['id'] for t in data['tasks']}, {t['id'] for t in data2['tasks']})

        # 新建一份报告并删掉一个 304 必需章节 → 整本计划必须被拦截
        report_b = self._create_report('助手测试报告B-缺章')
        from web.extensions import db
        from web.report_models import ReportSection
        with self.app.app_context():
            victim = db.session.query(ReportSection).filter_by(report_id=report_b['id'], section_code='4.3').first()
            victim_title = victim.section_title
            db.session.delete(victim)
            db.session.commit()
        resp = self._send('生成整本报告', report_id=report_b['id'])
        self.assertEqual(resp.status_code, 200)
        msg = resp.get_json()['data']['message']
        self.assertEqual(msg['kind'], 'error')
        self.assertIn('缺少', msg['content'])
        self.assertIn(victim_title, msg['content'])
        self.assertIsNone(resp.get_json()['data']['change_set'])

        # 结构服务直接校验
        with self.app.app_context():
            from web.report_models import Report
            from web.services import version_service
            rep = db.session.get(Report, report_b['id'])
            result = version_service.validate_report_structure(rep)
            self.assertFalse(result['ok'])
            self.assertTrue(any(m['title'] == victim_title for m in result['missing']))
            # 增补章节不破坏结构
            db.session.add(ReportSection(report_id=rep.id, project_id=rep.project_id, section_code='99',
                                         section_title='项目专项实施方案', section_order=99, section_status='待编制'))
            db.session.commit()
            result2 = version_service.validate_report_structure(rep)
            self.assertIn('项目专项实施方案', result2['extra_titles'])
            # 其他报告类型（企业投资 304）同样满足"可多不可少"
            report_c = self._create_report('助手测试报告C-企业投资', template='enterprise')
            rep_c = db.session.get(Report, report_c['id'])
            result_c = version_service.validate_report_structure(rep_c)
            self.assertTrue(result_c['ok'])
            self.assertEqual(result_c['template_type'], 'enterprise')
            self.assertGreaterEqual(result_c['present_count'], 38)

    def test_09_fact_answer_and_reference_material(self):
        self._login('engineer')
        from web.extensions import db
        from web.document_models import ProjectFact
        from web.models import Attachment
        with self.app.app_context():
            db.session.add(ProjectFact(project_id=self.project_id, fact_type='项目单位', fact_name='项目单位',
                                       fact_value='合成参考单位', verification_status='已确认'))
            db.session.add(Attachment(project_id=self.project_id, filename='合成参考资料-参考报告.docx',
                                      save_name='ref.docx', file_type='reference', upload_user='asst-engineer'))
            db.session.commit()
        resp = self._send('项目单位是谁？')
        content = resp.get_json()['data']['message']['content']
        self.assertIn('合成参考单位', content)
        self.assertIn('已确认', content)
        # 合同类问题中即使没有合同附件，也应列出参考资料线索
        resp = self._send('合同签回来了吗？')
        content = resp.get_json()['data']['message']['content']
        self.assertIn('合成参考资料-参考报告.docx', content)
        # 参考资料上传类型进入项目附件查询
        with self.app.app_context():
            ref = Attachment.query.filter_by(project_id=self.project_id, file_type='reference').first()
            self.assertIsNotNone(ref)

    def test_10_review_hardening(self):
        self._login('engineer')
        from web.extensions import db
        from web.report_models import (ReportDeliverable, ReportSection, ReportSectionVersion,
                                       ReportSnapshot)
        with self.app.app_context():
            sec = db.session.get(ReportSection, self.section_a)
            sec.section_status = '已审核'  # 模拟已审核章节
            db.session.commit()
            version_count = ReportSectionVersion.query.filter_by(section_id=sec.id).count()

        # 1) 以“确认”开头的普通问题不能误触发待确认变更集应用
        cs = self._send('把第1.2章的“锁定前修改”改成“审核后改写”', report_id=self.report_a).get_json()['data']['change_set']
        self.assertIsNotNone(cs)
        resp = self._send('确认一下这个项目改过几次？', report_id=self.report_a)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['message']['kind'], 'answer')
        self.assertIsNone(resp.get_json()['data']['change_set'])
        from web.assistant_models import AssistantChangeSet
        with self.app.app_context():
            self.assertEqual(db.session.get(AssistantChangeSet, cs['id']).status, '待确认')
            self.assertEqual(ReportSectionVersion.query.filter_by(section_id=self.section_a).count(), version_count)

        # 3) 应用后已审核章节必须回到草稿态，新版本未审核
        resp = self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs['id'])
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        with self.app.app_context():
            sec = db.session.get(ReportSection, self.section_a)
            cur = ReportSectionVersion.query.get(sec.current_version_id)
            self.assertIn('审核后改写', cur.content)
            self.assertEqual(cur.review_status, '未审核')
            self.assertEqual(sec.section_status, 'AI初稿完成')

        # 2) 带问号的明确“把 X 改成 Y”仍按修改指令生成变更集
        cs_q = self._send('把第1.2章的“审核后改写”改成“问号修改”，可以吗？', report_id=self.report_a).get_json()['data']['change_set']
        self.assertIsNotNone(cs_q)
        self.assertEqual(cs_q['kind'], 'section_modify')
        self.assertEqual(self.client.post('/api/ai/assistant/change-sets/%d/discard' % cs_q['id']).status_code, 200)
        # 4) 存在未废止正式成果时，应用修改与回滚都必须 409（成果保护）
        with self.app.app_context():
            db.session.add(ReportDeliverable(report_id=self.report_a, project_id=self.project_id,
                                             deliverable_code='V99.0', deliverable_status='已生成',
                                             snapshot_id=1))
            db.session.commit()
        cs2 = self._send('把第1.2章的“审核后改写”改成“成果保护后修改”', report_id=self.report_a).get_json()['data']['change_set']
        self.assertIsNotNone(cs2)
        self.assertEqual(self.client.post('/api/ai/assistant/change-sets/%d/apply' % cs2['id']).status_code, 409)
        with self.app.app_context():
            r1 = ReportSnapshot.query.filter_by(report_id=self.report_a, snapshot_code='R1').first()
            r1_id = r1.id
        resp = self.client.post('/api/ai/reports/%d/versions/%d/rollback' % (self.report_a, r1_id))
        self.assertEqual(resp.status_code, 409)
        # 成果保护下整本生成也直接拒绝
        resp = self._send('生成整本报告', report_id=self.report_a)
        self.assertEqual(resp.get_json()['data']['message']['kind'], 'error')
        self.assertIn('成果保护', resp.get_json()['data']['message']['content'])

    def test_11_dxf_text_parsing_and_dwg_explicit_failure(self):
        import os
        from web.services.document_parser import parse_file, DocumentParseError
        base = type(self)._tempdir.name
        dxf = os.path.join(base, '合成图纸.dxf')
        with open(dxf, 'w', encoding='utf-8') as handle:
            handle.write('0\nSECTION\n2\nENTITIES\n0\nTEXT\n8\n0\n1\n综合楼一层平面图\n0\nTEXT\n1\n消防通道宽度标注\n0\nENDSEC\n0\nEOF\n')
        result = parse_file(dxf, '合成图纸.dxf')
        self.assertEqual(result['parser_type'], 'dxf')
        self.assertFalse(result.get('needs_ocr'))
        self.assertIn('综合楼一层平面图', result['text'])
        self.assertIn('消防通道宽度标注', result['text'])
        self.assertTrue(result['chunks'])
        self.assertEqual(result['chunks'][0]['location'], 'DXF 文本（组码 1）')
        # DWG 不能静默当作已解析：明确失败并提示转换
        dwg = os.path.join(base, '合成图纸.dwg')
        with open(dwg, 'wb') as handle:
            handle.write(b'AC1032 binary dwg placeholder')
        with self.assertRaises(DocumentParseError) as ctx:
            parse_file(dwg, '合成图纸.dwg')
        self.assertIn('DWG', str(ctx.exception))
        self.assertIn('转换', str(ctx.exception))

    def test_12_opinion_attachment_parse_and_suggestions(self):
        self._login('engineer')
        import os
        from web.config import Config
        from web.extensions import db
        from web.models import Attachment
        from web.services import document_service
        folder = os.path.join(Config.UPLOAD_FOLDER, str(self.project_id))
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, '合成修改意见.txt'), 'w', encoding='utf-8') as handle:
            handle.write('1. 1.2 项目单位概况中的项目单位应改为磁县民政局。\n'
                         '2. 请补充投资估算有关说明。\n')
        with self.app.app_context():
            att = Attachment(project_id=self.project_id, filename='合成修改意见.txt',
                             save_name='合成修改意见.txt', file_type='opinion',
                             upload_time=datetime.datetime.utcnow(), upload_user='asst-engineer')
            db.session.add(att)
            db.session.commit()
            att_id = att.id
            document_service.parse_attachment(att_id, 'asst-engineer')
        resp = self._send('请分析修改意见并给出建议', report_id=self.report_a)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        data = resp.get_json()['data']
        self.assertEqual(data['message']['kind'], 'answer')
        content = data['message']['content']
        self.assertIn('合成修改意见.txt', content)
        self.assertIn('共拆出 2 条意见', content)
        self.assertIn('项目单位概况', content)
        self.assertIn('磁县民政局', content)
        self.assertIn('建议定位', content)
        self.assertIn('尚未改写任何章节正文', content)
        self.assertTrue(any(s['type'] == 'file' and '合成修改意见.txt' in s['label'] for s in data['message']['meta']['sources']))


    def test_13_freeform_rewrite_via_workflow(self):
        self._login('engineer')
        from unittest.mock import patch
        old_base = self.app.config.get('DIFY_BASE_URL')
        old_keys = self.app.config.get('DIFY_WORKFLOW_API_KEYS')
        try:
            # 未配置 wf-13 专用 Key：明确提示尚未配置，不生成变更集
            self.app.config['DIFY_WORKFLOW_API_KEYS'] = ''
            resp = self._send('把第1.2章压缩到 100 字以内', report_id=self.report_a)
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()['data']
            self.assertIsNone(data['change_set'])
            self.assertEqual(data['message']['kind'], 'text')
            self.assertIn('wf-13', data['message']['content'])

            # 配置 wf-13（用假 Dify 运行结果）→ 生成待确认变更集，仍不直接写正文
            self.app.config['DIFY_BASE_URL'] = 'http://dify.invalid/v1'
            self.app.config['DIFY_WORKFLOW_API_KEYS'] = json.dumps({'wf-13-assistant-rewrite': 'app-fake-test-key'})
            fake_result = {'status': 'succeeded', 'outputs': {'rewritten_content': '压缩后的合成新正文。'}}
            with patch('web.services.dify_client.DifyClient.run_workflow', return_value=fake_result) as mocked:
                resp = self._send('把第1.2章压缩到 100 字以内', report_id=self.report_a)
            self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
            cs = resp.get_json()['data']['change_set']
            self.assertIsNotNone(cs)
            self.assertEqual(cs['kind'], 'section_modify')
            self.assertEqual(cs['status'], '待确认')
            self.assertEqual(cs['items'][0]['new_content'], '压缩后的合成新正文。')
            self.assertEqual(cs['payload'].get('mode'), 'llm_rewrite')
            args = mocked.call_args
            inputs = args[0][0]
            self.assertIn('压缩到 100 字以内', inputs['instruction'])
            self.assertIn('section_title', inputs)
            self.assertIn('current_content', inputs)
            from web.extensions import db
            from web.report_models import ReportSection, ReportSectionVersion
            from web.assistant_models import AssistantChangeSet
            with self.app.app_context():
                sec = db.session.get(ReportSection, self.section_a)
                cur = ReportSectionVersion.query.get(sec.current_version_id)
                self.assertNotIn('压缩后的合成新正文', cur.content)
                self.assertEqual(db.session.get(AssistantChangeSet, cs['id']).status, '待确认')
            # 放弃方案，不写正文
            self.assertEqual(self.client.post('/api/ai/assistant/change-sets/%d/discard' % cs['id']).status_code, 200)
        finally:
            if old_base is None:
                self.app.config.pop('DIFY_BASE_URL', None)
            else:
                self.app.config['DIFY_BASE_URL'] = old_base
            self.app.config['DIFY_WORKFLOW_API_KEYS'] = old_keys if old_keys is not None else ''


if __name__ == '__main__':
    unittest.main()

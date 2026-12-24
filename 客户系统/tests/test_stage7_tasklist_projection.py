"""阶段 7 / F4 C10 其余：任务列表摘要投影与报告工作区重复任务列表请求去重测试。

覆盖：
1. task_to_dict 默认输出与基线键集合/顺序/摘要原值一致；include_summary=False
   省略 input_summary/result_summary，且不读取这两个字段，不修改 ORM 实体；
2. GET /api/ai/tasks 缺省与 1/true 返回完整摘要，0/false 返回精简投影：
   同一批任务条数/顺序/limit/其它字段一致，精简响应不含摘要内容；
   任意其它值按缺省（完整）处理；
3. 权限/过滤/参数边界保持既有规则：未登录 302、无权限 403、关联访客可读、
   跨项目工程师可读、缺 project_id 400、项目不存在 404、status/limit 仍生效；
4. 详情 GET /api/ai/tasks/<id> 始终返回完整摘要、result_payload 与 steps/runs/logs；
5. report_workspace.js 静态契约：loadRecentTasks 请求 URL 仅在列表处包含
   include_summary=0；loadReport 不再调用 loadRecentTasks；init 仍调用一次；
   任务创建/终止/失败/打开最近任务后的显式刷新调用保留；工作台不传新参数。

使用临时 SQLite 与合成数据；不读写生产数据库与真实上传文件。
运行：cd 客户系统 && python -m unittest tests.test_stage7_tasklist_projection -v
"""

import datetime
import json
import os
import re
import tempfile
import unittest
from urllib.parse import urlencode

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS_DIR = os.path.join(BASE_DIR, 'web', 'static', 'js')
REPORT_WORKSPACE_JS = os.path.join(JS_DIR, 'report_workspace.js')
WORKBENCH_JS = os.path.join(JS_DIR, 'workbench.js')

# task_to_dict 默认输出的完整键集合与顺序（改动前基线）。
TASK_DICT_KEYS = (
    'id', 'project_id', 'task_type', 'task_name', 'task_description', 'status', 'priority',
    'priority_label', 'initiator_user_id', 'assigned_agent', 'workflow_code', 'workflow_version',
    'input_summary', 'result_summary', 'error_message', 'retry_count', 'max_retries',
    'retry_of_task_id', 'created_at', 'started_at', 'completed_at', 'updated_at',
)
SUMMARY_KEYS = ('input_summary', 'result_summary')
PROJECTED_KEYS = tuple(key for key in TASK_DICT_KEYS if key not in SUMMARY_KEYS)

RESULT_MARKER_A = 'TASKLIST-RESULT-MARKER-A'
RESULT_MARKER_B = 'TASKLIST-RESULT-MARKER-B'
INPUT_MARKER_A = 'TASKLIST-INPUT-MARKER-A'
INPUT_MARKER_B = 'TASKLIST-INPUT-MARKER-B'
OTHER_PROJECT_MARKER = 'TASKLIST-OTHER-PROJECT-MARKER'

# 3000 字符的合成结果摘要（服务端本身会截断到 5000 以内，这里模拟最大负载量级）。
LONG_RESULT_A = RESULT_MARKER_A + '甲' * (3000 - len(RESULT_MARKER_A))
LONG_RESULT_B = RESULT_MARKER_B + '乙' * (3000 - len(RESULT_MARKER_B))
INPUT_SUMMARY_A = INPUT_MARKER_A + '-输入摘要' * 20
INPUT_SUMMARY_B = INPUT_MARKER_B + '-输入摘要' * 20


def _read(path):
    with open(path, 'r', encoding='utf-8') as handle:
        return handle.read()


def _function_body(js, name):
    """提取 JS 具名函数体（按花括号配平，跳过字符串与注释）。"""
    match = re.search(r'function\s+' + re.escape(name) + r'\s*\(', js)
    if not match:
        raise AssertionError('未找到函数定义：%s' % name)
    start = js.find('{', match.end())
    if start < 0:
        raise AssertionError('未找到函数体：%s' % name)
    depth = 0
    i = start
    length = len(js)
    while i < length:
        ch = js[i]
        nxt = js[i + 1] if i + 1 < length else ''
        if ch == '/' and nxt == '/':
            end = js.find('\n', i + 2)
            i = length if end < 0 else end + 1
            continue
        if ch == '/' and nxt == '*':
            end = js.find('*/', i + 2)
            if end < 0:
                raise AssertionError('块注释未闭合：%s' % name)
            i = end + 2
            continue
        if ch in ('"', "'", '`'):
            quote = ch
            i += 1
            while i < length:
                if js[i] == '\\':
                    i += 2
                    continue
                if js[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return js[start:i + 1]
        i += 1
    raise AssertionError('函数体花括号未配平：%s' % name)


class _SummaryAccessGuard:
    """包装 ORM 实体：一旦精简投影读取摘要字段就立即失败。"""

    def __init__(self, task):
        self._task = task

    def __getattr__(self, name):
        if name in SUMMARY_KEYS:
            raise AssertionError('include_summary=False 时不应读取字段：%s' % name)
        return getattr(self._task, name)


class TaskListProjectionTest(unittest.TestCase):
    PASSWORD = 'TaskListProjPass123!'

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage7-tasklist-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        Config.SQLALCHEMY_DATABASE_URI = (
            'sqlite:///' + os.path.join(cls._tempdir.name, 'tasklist.db').replace('\\', '/')
        )
        Config.UPLOAD_FOLDER = os.path.join(cls._tempdir.name, 'uploads')
        Config.STANDARD_FILES_FOLDER = os.path.join(Config.UPLOAD_FOLDER, 'standard_files')
        Config.SECRET_KEY = 'tasklist-test-only-secret'
        Config.ADMIN_INITIAL_PASSWORD = 'tasklist-test-initial-admin-pass'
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
                user = User(username='tasklist_%s' % key, role=role, last_active_time=now)
                user.set_password(cls.PASSWORD)
                db.session.add(user)
                users[key] = user
            db.session.flush()

            project = Project(name='任务列表投影测试项目', user_id=users['owner'].id, is_valid=1)
            other_project = Project(name='任务列表投影测试另一项目', user_id=users['other'].id, is_valid=1)
            db.session.add_all([project, other_project])
            db.session.flush()
            users['visitor'].visitor_projects_rel = [project]
            db.session.commit()
            cls.user_ids = {key: user.id for key, user in users.items()}
            cls.project_id = project.id
            cls.other_project_id = other_project.id
        cls.owner_id = cls.user_ids['owner']
        cls.base_time = datetime.datetime(2026, 3, 1, 8, 0, 0)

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
        from web.extensions import db
        from web.ai_models import AiTask, AiTaskFile, AiTaskLog, AiTaskStep, WorkflowRun

        self.client = self.app.test_client()
        with self.app.app_context():
            for model in (AiTaskLog, WorkflowRun, AiTaskStep, AiTaskFile, AiTask):
                model.query.delete()
            db.session.commit()

    def _login(self, key):
        self.client.get('/auth/logout')
        resp = self.client.post('/auth/login', data={
            'username': 'tasklist_%s' % key, 'password': self.PASSWORD,
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 302, '登录失败：%s' % key)
        self.assertNotIn('/auth/login', resp.headers.get('Location', ''), '登录未成功：%s' % key)

    def _add_task(self, project_id=None, *, task_name, created_at, task_type='报告起草',
                  input_summary=None, result_summary=None, result_payload=None,
                  status='已完成', initiator_user_id=None, priority=1):
        from web.extensions import db
        from web.ai_models import AiTask

        with self.app.app_context():
            task = AiTask(
                project_id=self.project_id if project_id is None else project_id,
                initiator_user_id=self.owner_id if initiator_user_id is None else initiator_user_id,
                task_type=task_type,
                task_name=task_name,
                task_description='合成测试任务',
                status=status,
                priority=priority,
                input_summary=input_summary,
                input_payload=json.dumps({'query': '合成输入载荷'}, ensure_ascii=False),
                result_summary=result_summary,
                result_payload=result_payload,
                error_message=None,
                retry_count=1,
                max_retries=2,
                created_at=created_at,
                updated_at=created_at,
                started_at=created_at,
                completed_at=created_at,
            )
            db.session.add(task)
            db.session.commit()
            return task.id

    def _seed_two_tasks(self):
        """通过 API 创建较旧任务 A（再补写长摘要），直接写入较新任务 B。"""
        self._login('owner')
        created = self.client.post('/api/ai/tasks', json={
            'project_id': self.project_id,
            'task_type': '报告起草',
            'task_name': '任务 A（API 创建）',
            'input_payload': {'query': '合成起草任务'},
        })
        self.assertEqual(created.status_code, 201)
        data = created.get_json()['data']
        # 创建接口的默认响应仍为完整摘要字段（向后兼容）。
        self.assertIn('result_summary', data)
        self.assertIn('input_summary', data)
        old_id = data['id']
        from web.extensions import db
        from web.ai_models import AiTask

        with self.app.app_context():
            task = AiTask.query.get(old_id)
            task.input_summary = INPUT_SUMMARY_A
            task.result_summary = LONG_RESULT_A
            task.result_payload = json.dumps({'summary': '详情载荷-完整'}, ensure_ascii=False)
            task.status = '已完成'
            task.created_at = self.base_time
            task.updated_at = self.base_time
            task.started_at = self.base_time
            task.completed_at = self.base_time
            db.session.commit()

        new_id = self._add_task(
            task_name='任务 B（直接写入）',
            created_at=self.base_time + datetime.timedelta(minutes=5),
            task_type='质量审查',
            input_summary=INPUT_SUMMARY_B,
            result_summary=LONG_RESULT_B,
            status='已完成',
            priority=2,
        )
        return old_id, new_id

    def _list(self, **params):
        query = urlencode({k: v for k, v in params.items() if v is not None})
        return self.client.get('/api/ai/tasks' + ('?' + query if query else ''))

    # ---------- task_to_dict 序列化 ----------
    def test_task_to_dict_default_and_projection(self):
        from web.extensions import db
        from web.ai_models import AiTask
        from web.services.ai_task_service import task_to_dict

        with self.app.app_context():
            task = AiTask.query.get(self._add_task(
                task_name='序列化基线任务',
                created_at=self.base_time,
                input_summary=INPUT_SUMMARY_A,
                result_summary=LONG_RESULT_A,
            ))
            full = task_to_dict(task)

            # 默认输出：键集合/顺序与改动前基线一致，摘要原值完整保留。
            self.assertEqual(list(full.keys()), list(TASK_DICT_KEYS))
            self.assertEqual(full['result_summary'], LONG_RESULT_A)
            self.assertEqual(len(full['result_summary']), 3000)
            self.assertEqual(full['input_summary'], INPUT_SUMMARY_A)
            self.assertEqual(full['id'], task.id)
            self.assertEqual(full['project_id'], self.project_id)
            self.assertEqual(full['task_type'], '报告起草')
            self.assertEqual(full['task_name'], '序列化基线任务')
            self.assertEqual(full['task_description'], '合成测试任务')
            self.assertEqual(full['status'], '已完成')
            self.assertEqual(full['priority'], 1)
            self.assertEqual(full['priority_label'], '普通')
            self.assertEqual(full['initiator_user_id'], self.owner_id)
            self.assertEqual(full['retry_count'], 1)
            self.assertEqual(full['max_retries'], 2)
            self.assertIsNone(full['retry_of_task_id'])
            self.assertEqual(full['created_at'], self.base_time.isoformat())
            self.assertEqual(full['started_at'], self.base_time.isoformat())
            self.assertEqual(full['completed_at'], self.base_time.isoformat())
            self.assertEqual(full['updated_at'], self.base_time.isoformat())

            # 精简输出：不返回两个摘要键，其余键/顺序/值与完整输出一致。
            projected = task_to_dict(task, include_summary=False)
            self.assertEqual(list(projected.keys()), list(PROJECTED_KEYS))
            for key in SUMMARY_KEYS:
                self.assertNotIn(key, projected)
            self.assertEqual(projected, {k: v for k, v in full.items() if k not in SUMMARY_KEYS})
            self.assertEqual(list(projected.keys()), [k for k in full.keys() if k not in SUMMARY_KEYS])

            # 精简模式不读取摘要属性（即使 ORM 对象上的访问会抛错也能完成）。
            guarded = task_to_dict(_SummaryAccessGuard(task), include_summary=False)
            self.assertEqual(guarded, projected)

            # 不修改 ORM 实体与持久化值。
            self.assertFalse(db.session.is_modified(task))
            self.assertEqual(task.result_summary, LONG_RESULT_A)
            self.assertEqual(task.input_summary, INPUT_SUMMARY_A)
            db.session.refresh(task)
            self.assertEqual(task.result_summary, LONG_RESULT_A)
            self.assertEqual(task.input_summary, INPUT_SUMMARY_A)

            # 关键字/位置参数两种显式关闭写法等价。
            self.assertEqual(task_to_dict(task, False), projected)

    # ---------- 列表 API：默认/精简投影 ----------
    def test_api_list_default_returns_full_summaries(self):
        old_id, new_id = self._seed_two_tasks()
        resp = self._list(project_id=self.project_id, limit=50)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(set(body.keys()), {'success', 'data'})
        self.assertTrue(body['success'])
        rows = body['data']
        self.assertEqual([row['id'] for row in rows], [new_id, old_id], '应按 created_at 倒序')
        for row in rows:
            # Flask jsonify 会按字母序输出 JSON 键；键的插入顺序由 task_to_dict 单元用例校验。
            self.assertEqual(set(row.keys()), set(TASK_DICT_KEYS), '默认列表应保持完整键集合')
            self.assertIn('result_summary', row)
            self.assertIn('input_summary', row)
        by_id = {row['id']: row for row in rows}
        self.assertEqual(by_id[old_id]['result_summary'], LONG_RESULT_A)
        self.assertEqual(len(by_id[old_id]['result_summary']), 3000)
        self.assertEqual(by_id[old_id]['input_summary'], INPUT_SUMMARY_A)
        self.assertEqual(by_id[new_id]['result_summary'], LONG_RESULT_B)
        self.assertEqual(by_id[new_id]['input_summary'], INPUT_SUMMARY_B)
        raw = resp.get_data(as_text=True)
        self.assertIn(RESULT_MARKER_A, raw)
        self.assertIn(RESULT_MARKER_B, raw)

    def test_api_list_include_summary_zero_projects_without_summaries(self):
        old_id, new_id = self._seed_two_tasks()
        full_resp = self._list(project_id=self.project_id, limit=50)
        proj_resp = self._list(project_id=self.project_id, limit=50, include_summary='0')
        self.assertEqual(full_resp.status_code, 200)
        self.assertEqual(proj_resp.status_code, 200)
        full_body = full_resp.get_json()
        proj_body = proj_resp.get_json()
        self.assertEqual(set(proj_body.keys()), {'success', 'data'})
        self.assertTrue(proj_body['success'])
        self.assertEqual([r['id'] for r in proj_body['data']], [new_id, old_id])
        self.assertEqual(len(proj_body['data']), len(full_body['data']))

        full_by_id = {r['id']: r for r in full_body['data']}
        for row in proj_body['data']:
            self.assertEqual(set(row.keys()), set(PROJECTED_KEYS))
            self.assertNotIn('result_summary', row)
            self.assertNotIn('input_summary', row)
            # 同一批任务除被投影的两个摘要外的其它字段完全一致。
            self.assertEqual(row, {k: v for k, v in full_by_id[row['id']].items() if k not in SUMMARY_KEYS})
        raw = proj_resp.get_data(as_text=True)
        for marker in (RESULT_MARKER_A, RESULT_MARKER_B, INPUT_MARKER_A, INPUT_MARKER_B):
            self.assertNotIn(marker, raw, '精简列表不应携带摘要内容：%s' % marker)
        self.assertNotIn('result_summary', raw)
        self.assertNotIn('input_summary', raw)

    def test_api_list_include_summary_truthy_and_unknown_values_keep_full_output(self):
        old_id, new_id = self._seed_two_tasks()
        full_ids = [new_id, old_id]
        # 缺省、1/true（含大小写与首尾空白）及任意其它值都按缺省完整输出处理。
        for value in (None, '1', 'true', 'TRUE', 'True', '2', 'yes', 'no', 'off', '', ' true '):
            params = {'project_id': self.project_id, 'limit': 50}
            if value is not None:
                params['include_summary'] = value
            resp = self._list(**params)
            self.assertEqual(resp.status_code, 200, 'include_summary=%r' % value)
            body = resp.get_json()
            self.assertTrue(body['success'], 'include_summary=%r' % value)
            self.assertEqual([r['id'] for r in body['data']], full_ids, 'include_summary=%r' % value)
            for row in body['data']:
                self.assertEqual(set(row.keys()), set(TASK_DICT_KEYS), 'include_summary=%r' % value)
            by_id = {r['id']: r for r in body['data']}
            self.assertEqual(by_id[old_id]['result_summary'], LONG_RESULT_A, 'include_summary=%r' % value)
            self.assertEqual(by_id[new_id]['result_summary'], LONG_RESULT_B, 'include_summary=%r' % value)

    def test_api_list_include_summary_false_variants_project(self):
        old_id, new_id = self._seed_two_tasks()
        for value in ('0', 'false', 'FALSE', 'False', ' 0 '):
            resp = self._list(project_id=self.project_id, limit=50, include_summary=value)
            self.assertEqual(resp.status_code, 200, 'include_summary=%r' % value)
            body = resp.get_json()
            self.assertTrue(body['success'], 'include_summary=%r' % value)
            self.assertEqual([r['id'] for r in body['data']], [new_id, old_id], 'include_summary=%r' % value)
            for row in body['data']:
                self.assertEqual(set(row.keys()), set(PROJECTED_KEYS), 'include_summary=%r' % value)
            raw = resp.get_data(as_text=True)
            self.assertNotIn(RESULT_MARKER_A, raw, 'include_summary=%r' % value)
            self.assertNotIn(RESULT_MARKER_B, raw, 'include_summary=%r' % value)

    # ---------- 过滤/limit/项目隔离不变 ----------
    def test_api_list_filter_limit_and_project_isolation_unchanged(self):
        old_id, new_id = self._seed_two_tasks()
        from web.extensions import db
        from web.ai_models import AiTask

        # 项目 A 的较旧任务改为失败；项目 B 另有一条不应出现在 A 列表的任务。
        with self.app.app_context():
            AiTask.query.get(old_id).status = '失败'
            db.session.commit()
        other_id = self._add_task(
            project_id=self.other_project_id,
            initiator_user_id=self.user_ids['other'],
            task_name='另一项目任务',
            created_at=self.base_time + datetime.timedelta(minutes=9),
            input_summary='OTHER-INPUT',
            result_summary=OTHER_PROJECT_MARKER + '丙' * 100,
        )

        for extras in ({}, {'include_summary': '0'}):
            # limit=1：两种模式都只返回最新一条（任务 B）。
            resp = self._list(project_id=self.project_id, limit=1, **extras)
            self.assertEqual(resp.status_code, 200, str(extras))
            rows = resp.get_json()['data']
            self.assertEqual([r['id'] for r in rows], [new_id], str(extras))

            # limit=0 仍按既有规则下限钳制为 1。
            resp0 = self._list(project_id=self.project_id, limit=0, **extras)
            self.assertEqual(resp0.status_code, 200, str(extras))
            self.assertEqual([r['id'] for r in resp0.get_json()['data']], [new_id], str(extras))

            # limit=999 仍按既有规则上限钳制且返回全部匹配任务。
            resp_all = self._list(project_id=self.project_id, limit=999, **extras)
            self.assertEqual(resp_all.status_code, 200, str(extras))
            self.assertEqual([r['id'] for r in resp_all.get_json()['data']], [new_id, old_id], str(extras))

            # status 过滤仍生效，且可与投影组合。
            resp_done = self._list(project_id=self.project_id, limit=50, status='已完成', **extras)
            self.assertEqual(resp_done.status_code, 200, str(extras))
            self.assertEqual([r['id'] for r in resp_done.get_json()['data']], [new_id], str(extras))
            resp_failed = self._list(project_id=self.project_id, limit=50, status='失败', **extras)
            self.assertEqual(resp_failed.status_code, 200, str(extras))
            self.assertEqual([r['id'] for r in resp_failed.get_json()['data']], [old_id], str(extras))
            resp_none = self._list(project_id=self.project_id, limit=50, status='排队中', **extras)
            self.assertEqual(resp_none.status_code, 200, str(extras))
            self.assertEqual(resp_none.get_json()['data'], [], str(extras))

            # 项目隔离：项目 A 的列表不出现项目 B 的任务与摘要。
            raw = self._list(project_id=self.project_id, limit=50, **extras).get_data(as_text=True)
            self.assertNotIn(OTHER_PROJECT_MARKER, raw, str(extras))
            self.assertNotIn('另一项目任务', raw, str(extras))

        # 项目 B 仍可按既有跨项目工程师可见规则读取，默认带完整摘要。
        resp_other = self._list(project_id=self.other_project_id, limit=50)
        self.assertEqual(resp_other.status_code, 200)
        rows_other = resp_other.get_json()['data']
        self.assertEqual([r['id'] for r in rows_other], [other_id])
        self.assertIn(OTHER_PROJECT_MARKER, rows_other[0]['result_summary'])
        self.assertEqual(other_id, rows_other[0]['id'])

    # ---------- 权限/参数边界不变 ----------
    def test_api_list_permissions_and_parameter_errors_unchanged(self):
        old_id, new_id = self._seed_two_tasks()
        path = '/api/ai/tasks?project_id=%d&include_summary=0' % self.project_id

        # 未登录：302 到登录页，不泄露摘要（含投影与默认两种请求）。
        anon = self.app.test_client()
        for url in ('/api/ai/tasks?project_id=%d' % self.project_id, path):
            resp = anon.get(url, follow_redirects=False)
            self.assertEqual(resp.status_code, 302, url)
            self.assertIn('/auth/login', resp.headers.get('Location', ''), url)
            body_text = resp.get_data(as_text=True)
            self.assertNotIn(RESULT_MARKER_A, body_text)
            self.assertNotIn(RESULT_MARKER_B, body_text)

        # 未关联访客：403，保持既有错误文案；投影参数不改变权限结果。
        self._login('visitor_unassigned')
        for url in ('/api/ai/tasks?project_id=%d' % self.project_id, path):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 403, url)
            body = resp.get_json()
            self.assertFalse(body['success'])
            self.assertEqual(body['error'], '无权限查看该项目的 AI 任务', url)

        # 未关联访客即使指定其它项目也 403。
        resp = self.client.get('/api/ai/tasks?project_id=%d&include_summary=0' % self.other_project_id)
        self.assertEqual(resp.status_code, 403)

        # 跨项目工程师：200 可读（既有协作口径），默认完整、投影精简。
        self._login('other')
        full = self.client.get('/api/ai/tasks?project_id=%d' % self.project_id)
        self.assertEqual(full.status_code, 200)
        self.assertEqual([r['id'] for r in full.get_json()['data']], [new_id, old_id])
        self.assertEqual(full.get_json()['data'][1]['result_summary'], LONG_RESULT_A)
        proj = self.client.get(path)
        self.assertEqual(proj.status_code, 200)
        for row in proj.get_json()['data']:
            self.assertNotIn('result_summary', row)
            self.assertNotIn('input_summary', row)

        # 管理员：200 可读。
        self._login('admin')
        self.assertEqual(self.client.get(path).status_code, 200)

        # 已关联访客：既有规则为可读项目任务列表（只读）；投影同样生效。
        self._login('visitor')
        full = self.client.get('/api/ai/tasks?project_id=%d' % self.project_id)
        self.assertEqual(full.status_code, 200)
        self.assertEqual(full.get_json()['data'][1]['result_summary'], LONG_RESULT_A)
        proj = self.client.get(path)
        self.assertEqual(proj.status_code, 200)
        for row in proj.get_json()['data']:
            self.assertNotIn('result_summary', row)
            self.assertNotIn('input_summary', row)

        # 缺 project_id：400（两种参数组合一致）。
        self._login('owner')
        for url in ('/api/ai/tasks', '/api/ai/tasks?include_summary=0', '/api/ai/tasks?project_id=abc&include_summary=0'):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 400, url)
            body = resp.get_json()
            self.assertFalse(body['success'], url)
            self.assertEqual(body['error'], 'project_id 必填', url)

        # 项目不存在：404（两种参数组合一致）。
        for url in ('/api/ai/tasks?project_id=999999', '/api/ai/tasks?project_id=999999&include_summary=0'):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 404, url)
            body = resp.get_json()
            self.assertFalse(body['success'], url)
            self.assertEqual(body['error'], '项目不存在', url)

    # ---------- 详情端点仍为完整输出 ----------
    def test_task_detail_still_returns_full_summary_and_payload(self):
        old_id, new_id = self._seed_two_tasks()
        self._login('owner')

        # 先以精简模式取列表，确认不影响随后详情。
        listing = self.client.get('/api/ai/tasks?project_id=%d&limit=50&include_summary=0' % self.project_id)
        self.assertEqual(listing.status_code, 200)
        for row in listing.get_json()['data']:
            self.assertNotIn('result_summary', row)

        # 详情端点不带/带 include_summary=0 都返回完整摘要与载荷、步骤/运行/日志列表。
        for url in ('/api/ai/tasks/%d' % old_id, '/api/ai/tasks/%d?include_summary=0' % old_id):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            body = resp.get_json()
            self.assertTrue(body['success'], url)
            data = body['data']
            self.assertEqual(data['id'], old_id)
            self.assertEqual(data['result_summary'], LONG_RESULT_A, url)
            self.assertEqual(len(data['result_summary']), 3000, url)
            self.assertEqual(data['input_summary'], INPUT_SUMMARY_A, url)
            self.assertEqual(data['result_payload'], {'summary': '详情载荷-完整'}, url)
            self.assertEqual(data['input_payload'], {'query': '合成起草任务'}, url)
            for key in ('steps', 'workflow_runs', 'logs', 'citations', 'knowledge_base'):
                self.assertIn(key, data, url)
            self.assertIsInstance(data['steps'], list, url)
            self.assertGreaterEqual(len(data['steps']), 1, 'API 创建的任务应保留步骤：%s' % url)

        # 未经精简的默认详情同样完整（回归）。
        resp = self.client.get('/api/ai/tasks/%d' % old_id)
        data = resp.get_json()['data']
        self.assertEqual(data['result_summary'], LONG_RESULT_A)
        self.assertEqual(data['input_summary'], INPUT_SUMMARY_A)
        self.assertIn('result_payload', data)

    # ---------- 报告工作区 JS 静态契约 ----------
    def test_report_workspace_js_requests_projection_once_and_dedupes_init(self):
        js = _read(REPORT_WORKSPACE_JS)

        # 整个文件只有列表 URL 一处 include_summary，且为列表投影参数。
        self.assertEqual(js.count('include_summary'), 1, 'include_summary 只应出现在任务列表 URL')
        self.assertEqual(js.count('&include_summary=0'), 1)
        self.assertIn(
            "'/api/ai/tasks?project_id=' + encodeURIComponent(String(projectId)) + '&limit=50&include_summary=0'",
            _function_body(js, 'loadRecentTasks'),
        )

        load_recent = _function_body(js, 'loadRecentTasks')
        self.assertEqual(load_recent.count('include_summary'), 1)
        # 保留项目级 URL 的编码方式、limit/过滤与 tasksSeq 防竞态/错误文案。
        self.assertIn('encodeURIComponent(String(projectId))', load_recent)
        self.assertIn('&limit=50', load_recent)
        self.assertIn('var seq = ++state.tasksSeq;', load_recent)
        self.assertIn('if (seq !== state.tasksSeq) return;', load_recent)
        self.assertIn("'加载最近任务失败'", load_recent)
        self.assertIn("'加载中…'", _function_body(js, 'renderRecentTasks'))

        # loadReport 不再调用 loadRecentTasks；原有报告级加载保持不变。
        load_report = _function_body(js, 'loadReport')
        self.assertNotIn('loadRecentTasks', load_report, 'loadReport 不应再请求最近任务')
        self.assertIn('loadDeliverables(id);', load_report)
        self.assertIn('loadFollowups(id);', load_report)

        # init 仍调用一次 loadRecentTasks（无报告项目也先加载项目级最近任务）。
        init_body = _function_body(js, 'init')
        self.assertEqual(init_body.count('loadRecentTasks()'), 1)
        self.assertIn('loadRecentTasks();', init_body)
        self.assertIn('refreshReports(', init_body)

        # 任务创建/完成/失败/打开最近任务后的显式刷新全部保留。
        for name in ('submitDraftTask', 'submitQualityTask', 'finishJob', 'pollJob', 'openRecentTask'):
            self.assertIn('loadRecentTasks();', _function_body(js, name), '缺少显式刷新：%s' % name)
        self.assertEqual(js.count('loadRecentTasks();'), 6, '显式调用数应为 init + 5 个任务动作处')

        # 工作区列表渲染与详情打开不依赖被省略的摘要字段（详情按需取完整数据）。
        self.assertNotIn('result_summary', js)
        self.assertNotIn('input_summary', js)
        self.assertIn("'/api/ai/tasks/' + Number(task.id)", _function_body(js, 'openRecentTask'))

        # 工作台不传新参数，继续使用完整列表输出中的 result_summary。
        workbench = _read(WORKBENCH_JS)
        self.assertNotIn('include_summary', workbench)
        self.assertIn('result_summary', workbench)


if __name__ == '__main__':
    unittest.main()

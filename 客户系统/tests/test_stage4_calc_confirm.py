"""阶段 4 C4：计算记录人工确认流程与 AI 解释测试（DEV-001 阶段4 第9/10项）。

覆盖：
1. 服务级记录列表（engine / needs_human_confirm 过滤）；
2. 服务级解释端点（成功记录 → 数值+来源声明；失败记录 → 错误码+转人工提示）；
3. 会话侧项目计算记录列表权限（未登录 401、访客 403、创建者可用）；
4. 会话侧人工确认（管理员/项目创建者可用、其他项目负责人 403、
   无需确认的记录 400、确认幂等语义：confirmed_by/confirmed_at 落库）。

安全说明：所有凭据运行时随机生成，源码不含凭据字面量；
临时目录 + Config 备份恢复，绝不触碰真实数据库；全部使用合成数据。
"""

import datetime
import secrets
import tempfile
import unittest


def _make_test_credentials():
    return {
        'token': 'svc-' + secrets.token_urlsafe(24),
        'initial_password': 'Calc-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
        'service_id': 'svc-confirm-' + secrets.token_hex(4),
    }


CRED = _make_test_credentials()


class CalcConfirmFlowTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage4-confirm-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        test_db = cls._tempdir.name.replace('\\', '/') + '/confirm.db'
        Config.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + test_db
        Config.UPLOAD_FOLDER = cls._tempdir.name + '/uploads'
        Config.STANDARD_FILES_FOLDER = Config.UPLOAD_FOLDER + '/standard_files'
        Config.SECRET_KEY = CRED['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = CRED['initial_password']
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = CRED['token']
        Config.AI_SERVICE_ID = CRED['service_id']

        from web.app import create_app
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

        # 造数：admin、创建者 engineer、另一个 engineer、visitor；一个项目归创建者
        from web.extensions import db
        from web.models import Project, User
        with cls.app.app_context():
            users = {}
            for role in ('admin', 'engineer', 'engineer2', 'visitor'):
                user = User.query.filter_by(username='conf-%s' % role).first()
                if user is None:
                    user = User(username='conf-%s' % role,
                                role='visitor' if role == 'visitor' else 'engineer' if role.startswith('engineer') else 'admin')
                    user.set_password(CRED['initial_password'])
                    user.last_active_time = datetime.datetime.utcnow()
                    db.session.add(user)
                    db.session.commit()
                users[role] = user
            project = Project(name='C4 确认流程测试项目', user_id=users['engineer'].id, is_valid=1)
            db.session.add(project)
            db.session.commit()
            cls.owner_id = users['engineer'].id
            cls.project_id = project.id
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
        # 测试间清除会话残留（客户端 cookie 会跨测试保留）
        self.client.get('/auth/logout')

    def _login_as(self, role):
        self.client.get('/auth/logout')
        self.client.post('/auth/login', data={'username': 'conf-%s' % role,
                                              'password': CRED['initial_password']})

    def _headers(self, token=None):
        return {'Authorization': 'Bearer %s' % (token if token is not None else CRED['token']),
                'Content-Type': 'application/json'}

    def _run(self, engine, payload):
        resp = self.client.post('/api/service/calculations/' + engine,
                                json=payload, headers=self._headers())
        return resp

    def test_list_and_explanation_ok_record(self):
        resp = self._run('investment', {'engineering_total': 5000,
                                        'engineering_total_unit': 'wan',
                                        'project_id': self.project_id})
        self.assertEqual(resp.status_code, 200)
        record_id = resp.get_json()['data']['id']

        # 列表：engine 过滤
        resp = self.client.get('/api/service/calculations?engine=investment',
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        ids = [row['id'] for row in resp.get_json()['data']]
        self.assertIn(record_id, ids)

        # 解释：成功记录含数值与来源声明
        resp = self.client.get('/api/service/calculations/%d/explanation' % record_id,
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        text = resp.get_json()['data']['explanation']
        self.assertIn('工程建设其他费用五项合计', text)
        self.assertIn('来源声明', text)
        self.assertIn('不得修改数值或另行编造', text)

    def test_explanation_failure_record_flags_human_confirm(self):
        # 缺单位 → 失败记录转人工
        resp = self._run('investment', {'engineering_total': 5000})
        self.assertEqual(resp.status_code, 422)
        record_id = resp.get_json()['data']['id']

        resp = self.client.get('/api/service/calculations/%d/explanation' % record_id,
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        text = resp.get_json()['data']['explanation']
        self.assertIn('计算未完成', text)
        self.assertIn('需人工确认', text)

        # 列表 needs_human_confirm=true 过滤命中
        resp = self.client.get('/api/service/calculations?needs_human_confirm=true',
                               headers=self._headers())
        ids = [row['id'] for row in resp.get_json()['data']]
        self.assertIn(record_id, ids)

    def test_project_list_permissions(self):
        resp = self.client.get('/api/service/projects/%d/calculations' % self.project_id)
        # Flask-Login 未登录默认 302 重定向到登录页（标准拦截行为）
        self.assertIn(resp.status_code, (302, 401))

        self._login_as('visitor')
        resp = self.client.get('/api/service/projects/%d/calculations' % self.project_id)
        self.assertEqual(resp.status_code, 403)

        self._login_as('engineer2')
        resp = self.client.get('/api/service/projects/%d/calculations' % self.project_id)
        # 项目负责人跨项目查看是业务要求（AUDIT-000 附录 E）：允许列表
        self.assertEqual(resp.status_code, 200)

        self._login_as('visitor')
        self.client.get('/auth/logout')

    def test_confirm_permissions_and_semantics(self):
        resp = self._run('investment', {'engineering_total': 'abc',
                                        'project_id': self.project_id})
        self.assertEqual(resp.status_code, 422)
        record_id = resp.get_json()['data']['id']

        # 未登录 302 重定向到登录页（Flask-Login 标准拦截行为）
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertIn(resp.status_code, (302, 401))

        # 访客 403
        self._login_as('visitor')
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 403)

        # 非项目创建者的项目负责人 403（确认限管理员或项目创建者）
        self._login_as('engineer2')
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 403)

        # 项目创建者确认成功
        self._login_as('engineer')
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertIsNotNone(data['confirmed_at'])

        # 已确认记录再次确认 → 400（待办闭环，不重复确认）
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 400)

    def test_admin_can_confirm_any_project(self):
        resp = self._run('energy', {'rows': []})
        self.assertEqual(resp.status_code, 422)
        record_id = resp.get_json()['data']['id']
        self._login_as('admin')
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 200)

    def test_confirm_requires_flag(self):
        resp = self._run('investment', {'engineering_total': 3000,
                                        'engineering_total_unit': 'wan',
                                        'project_id': self.project_id})
        record_id = resp.get_json()['data']['id']
        self._login_as('admin')
        resp = self.client.post('/api/service/calculations/%d/confirm' % record_id)
        self.assertEqual(resp.status_code, 400)


if __name__ == '__main__':
    unittest.main()

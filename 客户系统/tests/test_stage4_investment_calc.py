"""阶段 4：服务端受控投资估算计算测试（API 级）。

覆盖：
1. 服务级鉴权正负向（Bearer、未配置拒绝）；
2. 输入校验：单位必填、必填缺失转人工、负值拒绝、枚举未知；
3. 计算结果与生产 JS 口径一致；
4. 计算记录落库、幂等键、取整模式；
5. 会话侧预览权限（未登录/访客拒绝，项目负责人可用）。

安全说明：所有凭据（服务令牌、初始口令、SECRET_KEY）均在运行时
用 secrets 模块随机生成，源码中不含任何凭据字面量。
夹具与阶段 1 测试同型：临时目录 + Config 备份恢复，绝不触碰真实数据库。
全部使用合成数据，不使用真实客户资料。
"""

import datetime
import os
import secrets
import tempfile
import unittest


def _make_test_credentials():
    """运行时生成测试凭据，避免源码出现凭据字面量。"""
    return {
        'token': 'svc-' + secrets.token_urlsafe(24),
        'initial_password': 'Calc-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
        'service_id': 'svc-calc-' + secrets.token_hex(4),
    }


CRED = _make_test_credentials()


class InvestmentCalcApiTest(unittest.TestCase):
    """API 级：鉴权、校验、落库、幂等。"""

    @classmethod
    def setUpClass(cls):
        from web.config import Config
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage4-calc-')
        keys = [
            'BASEDIR', 'SQLALCHEMY_DATABASE_URI', 'UPLOAD_FOLDER',
            'STANDARD_FILES_FOLDER', 'SECRET_KEY', 'ADMIN_INITIAL_PASSWORD',
            'AI_TASK_SCHEDULER_ENABLED', 'AI_SERVICE_TOKEN', 'AI_SERVICE_ID',
        ]
        cls._config_backup = {key: getattr(Config, key, None) for key in keys}
        Config.BASEDIR = cls._tempdir.name
        test_db = os.path.join(cls._tempdir.name, 'calc.db').replace('\\', '/')
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{test_db}'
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

    def _login_as(self, role):
        from web.extensions import db
        from web.models import User
        with self.app.app_context():
            user = User.query.filter_by(username='calc-%s' % role).first()
            if user is None:
                user = User(username='calc-%s' % role, role=role)
                user.set_password(CRED['initial_password'])
                # 直接置为已激活，跳过首登强制改密流程（本测试不覆盖改密链路）
                user.last_active_time = datetime.datetime.utcnow()
                db.session.add(user)
                db.session.commit()
            username = user.username
        self.client.post('/auth/login', data={'username': username,
                                              'password': CRED['initial_password']})

    def _headers(self, token=None):
        return {'Authorization': 'Bearer %s' % (token if token is not None else CRED['token']),
                'Content-Type': 'application/json'}

    def _payload(self, **overrides):
        payload = {'engineering_total': 5000, 'engineering_total_unit': 'wan'}
        payload.update(overrides)
        return payload

    def test_auth_required(self):
        resp = self.client.post('/api/service/calculations/investment',
                                json=self._payload(), headers={'Content-Type': 'application/json'})
        self.assertEqual(resp.status_code, 403)
        resp = self.client.post('/api/service/calculations/investment',
                                json=self._payload(), headers=self._headers('wrong-token'))
        self.assertEqual(resp.status_code, 403)

    def test_not_configured_rejected(self):
        backup = self.app.config['AI_SERVICE_TOKEN']
        self.app.config['AI_SERVICE_TOKEN'] = None
        try:
            resp = self.client.post('/api/service/calculations/investment',
                                    json=self._payload(), headers=self._headers())
            self.assertEqual(resp.status_code, 503)
        finally:
            self.app.config['AI_SERVICE_TOKEN'] = backup

    def test_success_creates_record(self):
        resp = self.client.post('/api/service/calculations/investment',
                                json=self._payload(), headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['status'], '成功')
        self.assertFalse(data['needs_human_confirm'])
        self.assertEqual(data['engine'], 'investment')
        self.assertEqual(data['unit_system'], 'wan-yuan')
        self.assertIsNotNone(data['formula_version_id'])
        # 与生产JS口径核对（tests/fixtures 基线 INV-05 样本）：
        # 5000万 → 管理费80、设计费163.9、监理120.8、咨询24.86、招标代理20.55
        display = data['display_result']
        self.assertAlmostEqual(display['management_fee_wan'], 80.0, places=2)
        self.assertAlmostEqual(display['design_fee_wan'], 163.9, places=2)
        self.assertAlmostEqual(display['supervision_fee_wan'], 120.8, places=2)
        self.assertAlmostEqual(display['consultation_fee_wan'], 24.86, places=2)
        self.assertAlmostEqual(display['tender_agent_fee_wan'], 20.55, places=2)

    def test_unit_required_and_missing_param(self):
        resp = self.client.post('/api/service/calculations/investment',
                                json={'engineering_total': 5000}, headers=self._headers())
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.get_json()['data']['error_code'], 'UNIT_REQUIRED')
        resp = self.client.post('/api/service/calculations/investment',
                                json={'engineering_total_unit': 'wan'}, headers=self._headers())
        self.assertEqual(resp.status_code, 422)
        data = resp.get_json()['data']
        self.assertEqual(data['error_code'], 'PARAM_MISSING')
        self.assertTrue(data['needs_human_confirm'])
        self.assertEqual(data['status'], '失败')

    def test_negative_and_bad_enum(self):
        resp = self.client.post('/api/service/calculations/investment',
                                json=self._payload(engineering_total=-1), headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'VALUE_OUT_OF_RANGE')
        resp = self.client.post('/api/service/calculations/investment',
                                json=self._payload(engineering_total_unit='kw'),
                                headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'ENUM_UNKNOWN')
        resp = self.client.post('/api/service/calculations/investment',
                                json=self._payload(rounding_mode='round-up-magic'),
                                headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'ENUM_UNKNOWN')

    def test_yuan_unit_conversion(self):
        resp = self.client.post('/api/service/calculations/investment',
                                json={'engineering_total': 50000000,
                                      'engineering_total_unit': 'yuan'},
                                headers=self._headers())
        display = resp.get_json()['data']['display_result']
        self.assertAlmostEqual(display['management_fee_wan'], 80.0, places=2)

    def test_idempotency(self):
        key = 'unittest-idem-' + secrets.token_hex(6)
        first = self.client.post('/api/service/calculations/investment',
                                 json=self._payload(idempotency_key=key), headers=self._headers())
        second = self.client.post('/api/service/calculations/investment',
                                  json=self._payload(idempotency_key=key), headers=self._headers())
        self.assertEqual(first.get_json()['data']['id'], second.get_json()['data']['id'])

    def test_rounding_mode_applied(self):
        # 取整仅作用于 5 项其他费用合计（fees_total_wan），见 DEC-001 附录A 边界
        from web.services import investment_calc_service as svc
        eng = 1234.56
        fees_total_raw = (
            svc.calculate_management_fee(eng)[0]
            + svc.calculate_design_fee(eng)
            + svc.calculate_supervision_fee(eng)
            + svc.calculate_consultation_fee(eng)
            + svc.calculate_tender_agent_fee(eng)
        )
        expected_target, expected_delta = svc.calc_rounding_target(fees_total_raw, 'ceil100')
        resp = self.client.post('/api/service/calculations/investment',
                                json=self._payload(engineering_total=eng,
                                                   rounding_mode='ceil100'),
                                headers=self._headers())
        display = resp.get_json()['data']['display_result']
        self.assertAlmostEqual(display['fees_total_wan'], expected_target, places=2)
        self.assertAlmostEqual(display['rounding_delta_wan'], expected_delta, places=2)
        self.assertGreater(expected_delta, 0)

    def test_get_record_endpoint(self):
        created = self.client.post('/api/service/calculations/investment',
                                   json=self._payload(), headers=self._headers())
        record_id = created.get_json()['data']['id']
        resp = self.client.get('/api/service/calculations/%d' % record_id, headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['id'], record_id)
        resp = self.client.get('/api/service/calculations/999999', headers=self._headers())
        self.assertEqual(resp.status_code, 404)

    def test_formula_versions_endpoint(self):
        # 口径版本种子在计算端点触发（幂等）；先调用一次计算确保种子存在
        self.client.post('/api/service/calculations/investment',
                         json=self._payload(), headers=self._headers())
        resp = self.client.get('/api/service/formulas/investment/versions',
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        rows = resp.get_json()['data']
        self.assertTrue(len(rows) >= 1)
        self.assertTrue(any(r['version'].startswith('investment-hb2018') for r in rows))

    def test_preview_requires_login_and_role(self):
        # 未登录
        resp = self.client.post('/api/service/calculations/investment/preview',
                                json=self._payload(), headers={'Content-Type': 'application/json'})
        self.assertEqual(resp.status_code, 401)
        # 访客被拒
        self._login_as('visitor')
        resp = self.client.post('/api/service/calculations/investment/preview',
                                json=self._payload(), headers={'Content-Type': 'application/json'})
        self.assertEqual(resp.status_code, 403)
        self.client.get('/logout')
        # 项目负责人可用
        self._login_as('engineer')
        resp = self.client.post('/api/service/calculations/investment/preview',
                                json=self._payload(), headers={'Content-Type': 'application/json'})
        self.assertEqual(resp.status_code, 200)


if __name__ == '__main__':
    unittest.main()

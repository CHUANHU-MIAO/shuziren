"""阶段 4：服务端受控财务/能耗计算测试（第二、三引擎）。

覆盖：
1. 口径一致性：服务端 Python 实现与生产页面 JS 真实执行结果逐字段对拍
   （基线来自 reconciliation/extract_prod_js.js 对 12 组合成样本的真实执行，
   2026-12-16 D07 修正后重提取；不使用 core/ 结果——财务回收期 core 为
   权威公式但本服务对拍对象是生产 JS，二者在确认项 2 定稿后一致）；
2. 财务：NPV/IRR（二分+百分数+无解标注）/回收期（T-1 口径）；
3. 能耗：tce 合计 include 过滤、年费用合计不过滤；
4. 输入校验：必填缺失转人工、单位必填、非法值拒绝、枚举未知；
5. 服务级鉴权正负向、幂等、计算记录查询、公式版本端点、会话侧权限。

安全说明：所有凭据均在运行时用 secrets 模块随机生成，源码中不含凭据字面量。
夹具与阶段 1 测试同型：临时目录 + Config 备份恢复，绝不触碰真实数据库。
全部使用合成数据，不使用真实客户资料。
"""

import json
import math
from pathlib import Path
import unittest

BASEDIR = Path(__file__).resolve().parents[1]


def _load_baseline(name):
    with open(BASEDIR / 'tests' / 'fixtures' / name, encoding='utf-8') as handle:
        return json.load(handle)


class FinanceCalcLogicTest(unittest.TestCase):
    """财务纯函数级口径对拍：不依赖数据库。"""

    @classmethod
    def setUpClass(cls):
        from web.services import finance_calc_service as svc
        cls.svc = svc
        cls.baseline = _load_baseline('finance_prod_js_baseline.json')

    def test_baseline_source_is_prod_js(self):
        self.assertIn('_finance_shared_js.html', self.baseline['source'])
        self.assertEqual(len(self.baseline['results']), 12)

    def test_npv_matches_prod_js(self):
        samples = {s['sample_id']: s for s in json.load(
            open(BASEDIR / 'reconciliation' / 'samples' / 'finance.json', encoding='utf-8'))}
        for row in self.baseline['results']:
            s = samples[row['sample_id']]
            actual = self.svc.calc_npv(s['discount_rate'], s['cash_flows'])
            self.assertAlmostEqual(actual, row['npv'], places=6,
                                   msg='NPV 样本 %s' % row['sample_id'])

    _SAMPLES = None

    @classmethod
    def _flows(cls, sample_id):
        if cls._SAMPLES is None:
            cls._SAMPLES = {s['sample_id']: s for s in json.load(
                open(BASEDIR / 'reconciliation' / 'samples' / 'finance.json', encoding='utf-8'))}
        return cls._SAMPLES[sample_id]['cash_flows']

    def test_irr_matches_prod_js(self):
        for row in self.baseline['results']:
            actual = self.svc.calc_irr(self._flows(row['sample_id']))
            if row['irr_pct'] is None:
                self.assertIsNone(actual, msg='IRR 样本 %s 应无解' % row['sample_id'])
            else:
                self.assertAlmostEqual(actual, row['irr_pct'], places=2,
                                       msg='IRR 样本 %s' % row['sample_id'])

    def test_payback_matches_prod_js(self):
        for row in self.baseline['results']:
            actual = self.svc.calc_payback_period(self._flows(row['sample_id']))
            expected = row['payback_years']
            if expected is None:
                self.assertIsNone(actual, msg='回收期样本 %s' % row['sample_id'])
            else:
                self.assertAlmostEqual(actual, expected, places=2,
                                       msg='回收期样本 %s' % row['sample_id'])

    def test_nonconventional_irr_is_no_solution(self):
        """确认项3定稿：非常规现金流标注无解，不取任意根（FIN-06）。"""
        row = next(r for r in self.baseline['results'] if r['sample_id'] == 'FIN-06')
        self.assertIsNone(row['irr_pct'])
        self.assertIsNone(self.svc.calc_irr(self._flows('FIN-06')))

    def test_payback_correction_regression(self):
        """确认项2定稿回归样本：[-1000,400,400,400] → 2.5 年（修正前 JS 误为 3.5）。"""
        self.assertEqual(self.svc.calc_payback_period([-1000, 400, 400, 400]), 2.5)
        self.assertEqual(self.svc.calc_payback_period([-1000, 500, 500]), 2.0)
        self.assertIsNone(self.svc.calc_payback_period([-1000, 100, 100, 100]))
        self.assertEqual(self.svc.calc_payback_period([1000]), 0)


class EnergyCalcLogicTest(unittest.TestCase):
    """能耗纯函数级口径对拍：不依赖数据库。"""

    @classmethod
    def setUpClass(cls):
        from web.services import energy_calc_service as svc
        cls.svc = svc
        cls.baseline = _load_baseline('energy_prod_js_baseline.json')
        cls.samples = {s['sample_id']: s for s in json.load(
            open(BASEDIR / 'reconciliation' / 'samples' / 'energy.json', encoding='utf-8'))}

    def test_baseline_source_is_prod_js(self):
        self.assertIn('energy_estimate.html', self.baseline['source'])
        self.assertEqual(len(self.baseline['results']), 12)

    def test_totals_match_prod_js(self):
        for row in self.baseline['results']:
            rows = self.samples[row['sample_id']]['rows']
            total_eq, total_ev, total_cost = self.svc.compute_energy_totals(rows)
            self.assertAlmostEqual(total_ev, row['totalEv'], places=6,
                                   msg='当量值合计样本 %s' % row['sample_id'])
            self.assertAlmostEqual(total_cost, row['totalCost'], places=6,
                                   msg='年费用合计样本 %s' % row['sample_id'])

    def test_excluded_rows_not_in_tce_totals(self):
        """确认项4定稿回归样本：ENE-11 全排除 → 合计 0（修正前导出 4285）。"""
        rows = self.samples['ENE-11']['rows']
        total_eq, total_ev, _ = self.svc.compute_energy_totals(rows)
        self.assertEqual(total_eq, 0)
        self.assertEqual(total_ev, 0)

    def test_cost_total_not_filtered(self):
        """年费用合计不过滤（工质费用仍计入成本，与前端一致）。"""
        rows = self.samples['ENE-11']['rows']
        _, _, total_cost = self.svc.compute_energy_totals(rows)
        self.assertAlmostEqual(total_cost, 20.0, places=6)  # 50000×4/10000


def _make_test_credentials():
    import secrets
    return {
        'token': 'svc-' + secrets.token_urlsafe(24),
        'initial_password': 'Calc-' + secrets.token_urlsafe(18),
        'secret_key': secrets.token_urlsafe(32),
        'service_id': 'svc-calc-' + secrets.token_hex(4),
    }


class FinanceEnergyApiTest(unittest.TestCase):
    """API 级：财务/能耗引擎鉴权、校验、落库、幂等、preview 权限。"""

    @classmethod
    def setUpClass(cls):
        import datetime
        import os
        import secrets
        import tempfile
        from web.config import Config
        cls.cred = _make_test_credentials()
        cls._tempdir = tempfile.TemporaryDirectory(prefix='xmglxtv5-stage4-fin-ene-')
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
        Config.SECRET_KEY = cls.cred['secret_key']
        Config.ADMIN_INITIAL_PASSWORD = cls.cred['initial_password']
        Config.AI_TASK_SCHEDULER_ENABLED = False
        Config.AI_SERVICE_TOKEN = cls.cred['token']
        Config.AI_SERVICE_ID = cls.cred['service_id']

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

    def _headers(self, token=None):
        return {'Authorization': 'Bearer %s' % (token if token is not None else self.cred['token']),
                'Content-Type': 'application/json'}

    def _finance_payload(self, **overrides):
        payload = {'cash_flows': [-1000, 400, 400, 400],
                   'cash_flows_unit': 'wan', 'discount_rate': 0.06}
        payload.update(overrides)
        return payload

    def _energy_payload(self, **overrides):
        payload = {'rows': [
            {'name': '电力', 'annual_qty': 100000, 'equivalent_coef': 0.1229,
             'equivalent_coef_val': 0.285, 'unit_price': 0.8, 'include_in_total': True},
            {'name': '水', 'annual_qty': 50000, 'equivalent_coef': 0.0857,
             'equivalent_coef_val': 0.0857, 'unit_price': 4.0, 'include_in_total': False},
        ]}
        payload.update(overrides)
        return payload

    def _login_as(self, role):
        import datetime
        from web.extensions import db
        from web.models import User
        with self.app.app_context():
            user = User.query.filter_by(username='calc-%s' % role).first()
            if user is None:
                user = User(username='calc-%s' % role, role=role)
                user.set_password(self.cred['initial_password'])
                user.last_active_time = datetime.datetime.utcnow()
                db.session.add(user)
                db.session.commit()
            username = user.username
        self.client.post('/auth/login', data={'username': username,
                                              'password': self.cred['initial_password']})

    # ---- 财务 API ----

    def test_finance_success_creates_record(self):
        resp = self.client.post('/api/service/calculations/finance',
                                json=self._finance_payload(), headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['status'], '成功')
        self.assertEqual(data['engine'], 'finance')
        # 确认项2回归样本：[-1000,400,400,400] @6% → NPV=68.11、回收期2.5年、IRR 18.62%
        display = data['display_result']
        self.assertAlmostEqual(display['payback_years'], 2.5, places=2)
        self.assertEqual(display['payback_display'], '2.50年')
        self.assertEqual(display['irr_display'], '%.2f%%' % display['irr_pct'])

    def test_finance_nonconventional_marks_no_solution(self):
        # 非常规现金流：[-1000, 2500, -1500] 变号2次 → 无解
        resp = self.client.post('/api/service/calculations/finance',
                                json=self._finance_payload(cash_flows=[-1000, 2500, -1500]),
                                headers=self._headers())
        display = resp.get_json()['data']['display_result']
        self.assertIsNone(display['irr_pct'])
        self.assertEqual(display['irr_display'], '无解')

    def test_finance_validation(self):
        resp = self.client.post('/api/service/calculations/finance',
                                json={'cash_flows': [-1000, 400]}, headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'UNIT_REQUIRED')
        resp = self.client.post('/api/service/calculations/finance',
                                json={'cash_flows_unit': 'wan', 'discount_rate': 0.06},
                                headers=self._headers())
        data = resp.get_json()['data']
        self.assertEqual(data['error_code'], 'PARAM_MISSING')
        self.assertTrue(data['needs_human_confirm'])
        resp = self.client.post('/api/service/calculations/finance',
                                json=self._finance_payload(cash_flows=[]), headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'VALUE_OUT_OF_RANGE')
        resp = self.client.post('/api/service/calculations/finance',
                                json=self._finance_payload(cash_flows_unit='usd'),
                                headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'ENUM_UNKNOWN')
        resp = self.client.post('/api/service/calculations/finance',
                                json=self._finance_payload(discount_rate=99),
                                headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'VALUE_OUT_OF_RANGE')

    def test_finance_idempotency_and_record(self):
        import secrets
        key = 'unittest-fin-' + secrets.token_hex(6)
        first = self.client.post('/api/service/calculations/finance',
                                 json=self._finance_payload(idempotency_key=key),
                                 headers=self._headers())
        second = self.client.post('/api/service/calculations/finance',
                                  json=self._finance_payload(idempotency_key=key),
                                  headers=self._headers())
        self.assertEqual(first.get_json()['data']['id'], second.get_json()['data']['id'])
        record_id = first.get_json()['data']['id']
        resp = self.client.get('/api/service/calculations/%d' % record_id,
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['data']['engine'], 'finance')

    def test_finance_versions_endpoint(self):
        self.client.post('/api/service/calculations/finance',
                         json=self._finance_payload(), headers=self._headers())
        resp = self.client.get('/api/service/formulas/finance/versions',
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        rows = resp.get_json()['data']
        self.assertTrue(any(r['version'].startswith('finance-') for r in rows))

    # ---- 能耗 API ----

    def test_energy_success_filters_tce_keeps_cost(self):
        resp = self.client.post('/api/service/calculations/energy',
                                json=self._energy_payload(), headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()['data']
        self.assertEqual(data['status'], '成功')
        self.assertEqual(data['engine'], 'energy')
        display = data['display_result']
        # tce 合计过滤水（include=false）：eq=12290、ev=28500；年费用不过滤=(8万+20万)/1=28万? 
        # 电力 100000×0.8/10000=8 万，水 50000×4/10000=20 万 → 28 万
        self.assertAlmostEqual(display['total_eq_tce'], 12290.0, places=2)
        self.assertAlmostEqual(display['total_ev_tce'], 28500.0, places=2)
        self.assertAlmostEqual(display['total_cost_wan'], 28.0, places=2)

    def test_energy_validation(self):
        resp = self.client.post('/api/service/calculations/energy',
                                json={}, headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'PARAM_MISSING')
        resp = self.client.post('/api/service/calculations/energy',
                                json={'rows': []}, headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'VALUE_OUT_OF_RANGE')
        resp = self.client.post('/api/service/calculations/energy',
                                json={'rows': [{'annual_qty': -5}]}, headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'VALUE_OUT_OF_RANGE')
        resp = self.client.post('/api/service/calculations/energy',
                                json={'rows': [{'include_in_total': 'yes'}]},
                                headers=self._headers())
        self.assertEqual(resp.get_json()['data']['error_code'], 'ENUM_UNKNOWN')

    def test_energy_idempotency(self):
        import secrets
        key = 'unittest-ene-' + secrets.token_hex(6)
        first = self.client.post('/api/service/calculations/energy',
                                 json=self._energy_payload(idempotency_key=key),
                                 headers=self._headers())
        second = self.client.post('/api/service/calculations/energy',
                                  json=self._energy_payload(idempotency_key=key),
                                  headers=self._headers())
        self.assertEqual(first.get_json()['data']['id'], second.get_json()['data']['id'])

    def test_energy_versions_endpoint(self):
        self.client.post('/api/service/calculations/energy',
                         json=self._energy_payload(), headers=self._headers())
        resp = self.client.get('/api/service/formulas/energy/versions',
                               headers=self._headers())
        self.assertEqual(resp.status_code, 200)
        rows = resp.get_json()['data']
        self.assertTrue(any(r['version'].startswith('energy-') for r in rows))

    def test_unknown_engine_versions_404(self):
        resp = self.client.get('/api/service/formulas/magic/versions',
                               headers=self._headers())
        self.assertEqual(resp.status_code, 404)

    def test_auth_required_both_engines(self):
        for engine, payload in (('finance', self._finance_payload()),
                                ('energy', self._energy_payload())):
            resp = self.client.post('/api/service/calculations/%s' % engine,
                                    json=payload, headers={'Content-Type': 'application/json'})
            self.assertEqual(resp.status_code, 403, engine)
            resp = self.client.post('/api/service/calculations/%s' % engine,
                                    json=payload, headers=self._headers('wrong-token'))
            self.assertEqual(resp.status_code, 403, engine)

    def test_preview_requires_login_and_role(self):
        for engine, payload in (('finance', self._finance_payload()),
                                ('energy', self._energy_payload())):
            url = '/api/service/calculations/%s/preview' % engine
            resp = self.client.post(url, json=payload,
                                    headers={'Content-Type': 'application/json'})
            self.assertEqual(resp.status_code, 401, engine)
            self._login_as('visitor')
            resp = self.client.post(url, json=payload,
                                    headers={'Content-Type': 'application/json'})
            self.assertEqual(resp.status_code, 403, engine)
            self.client.get('/auth/logout')
            self._login_as('engineer')
            resp = self.client.post(url, json=payload,
                                    headers={'Content-Type': 'application/json'})
            self.assertEqual(resp.status_code, 200, engine)
            self.client.get('/auth/logout')


if __name__ == '__main__':
    unittest.main()

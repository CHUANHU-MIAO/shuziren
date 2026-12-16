"""阶段 4：投资估算服务端口径纯逻辑对拍（不含 API/鉴权场景）。

口径基线来自 reconciliation/extract_prod_js.js 对生产页面
investment_estimate.html 的 12 组合成样本真实执行结果（Node v22），
不使用 core/ 结果——core 口径已知不一致（见 R4 对拍报告）。

API/鉴权/落库场景测试见 test_stage4_investment_calc.py.pending，
待安全审查通过后并回。
"""

import json
import unittest
from pathlib import Path

BASEDIR = Path(__file__).resolve().parents[1]


class InvestmentCalcPureLogicTest(unittest.TestCase):
    """纯函数级口径对拍：不依赖数据库、不启动应用。"""

    @classmethod
    def setUpClass(cls):
        from web.services import investment_calc_service as svc
        cls.svc = svc
        fixture_path = BASEDIR / 'tests' / 'fixtures' / 'investment_prod_js_baseline.json'
        with open(fixture_path, encoding='utf-8') as handle:
            fixture = json.load(handle)
        cls.baseline = fixture['results']
        cls.fixture_source = fixture['source']

    def _result_for(self, eng_total_wan):
        result, error_code, message = self.svc.compute_investment({
            'engineering_total': eng_total_wan,
            'engineering_total_unit': 'wan',
        })
        self.assertIsNone(error_code, message)
        return result

    def test_baseline_source_is_prod_js(self):
        self.assertIn('investment_estimate.html', self.fixture_source)
        self.assertEqual(len(self.baseline), 12)

    def test_management_fee_matches_prod_js(self):
        for row in self.baseline:
            expected = row['project_management_fee_wan']
            fee, rate = self.svc.calculate_management_fee(row['engineering_total_wan'])
            self.assertAlmostEqual(fee, expected, places=6,
                                   msg='管理费样本 %s' % row['sample_id'])
            self.assertAlmostEqual(rate, row['project_management_rate_pct'], places=6)

    def test_design_fee_matches_prod_js(self):
        for row in self.baseline:
            actual = self.svc.calculate_design_fee(row['engineering_total_wan'])
            self.assertAlmostEqual(actual, row['design_fee_wan'], places=6,
                                   msg='设计费样本 %s' % row['sample_id'])

    def test_supervision_fee_matches_prod_js(self):
        for row in self.baseline:
            actual = self.svc.calculate_supervision_fee(row['engineering_total_wan'])
            self.assertAlmostEqual(actual, row['supervision_fee_wan'], places=6,
                                   msg='监理费样本 %s' % row['sample_id'])

    def test_consultation_fee_matches_prod_js(self):
        for row in self.baseline:
            actual = self.svc.calculate_consultation_fee(row['engineering_total_wan'])
            self.assertAlmostEqual(actual, row['consultation_fee_wan'], places=6,
                                   msg='咨询费样本 %s' % row['sample_id'])

    def test_tender_agent_fee_matches_prod_js(self):
        for row in self.baseline:
            actual = self.svc.calculate_tender_agent_fee(row['engineering_total_wan'])
            self.assertAlmostEqual(actual, row['bidding_agent_fee_wan'], places=6,
                                   msg='招标代理样本 %s' % row['sample_id'])

    def test_zero_and_negative_semantics(self):
        """与生产 JS 逐行一致：x=0 命中首档返回 (0, 2.0)；负值同样按首档线性计算。"""
        self.assertEqual(self.svc.calculate_design_fee(0), 0.0)
        fee, rate = self.svc.calculate_management_fee(0)
        self.assertEqual((fee, rate), (0.0, 2.0))
        fee, rate = self.svc.calculate_management_fee(-5)
        self.assertAlmostEqual(fee, -0.1, places=6)
        self.assertEqual(rate, 2.0)
        self.assertEqual(self.svc.calculate_tender_agent_fee(0), 0.0)

    def test_beyond_table_extrapolation(self):
        """超表策略（确认项1定稿）：延续最后一档直线外推。"""
        fee, rate = self.svc.calculate_management_fee(200000)
        self.assertAlmostEqual(fee, 940 + 100000 * 0.4 / 100, places=6)
        self.assertAlmostEqual(rate, 0.4)
        fee = self.svc.calculate_design_fee(120000)
        expected = 2393.4 + (120000 - 100000) / 20000 * (2393.4 - 1960.1)
        self.assertAlmostEqual(fee, expected, places=6)

    def test_rounding_targets(self):
        cases = [
            (1234.56, 'none', 1234.56, 0.0),
            (1234.56, 'ceil1', 1235.0, 0.44),
            (1234.56, 'floor1', 1234.0, -0.56),
            (1234.56, 'ceil10', 1240.0, 5.44),
            (1234.56, 'floor10', 1230.0, -4.56),
            (1234.56, 'ceil100', 1300.0, 65.44),
            (1234.56, 'floor100', 1200.0, -34.56),
            (1200.00, 'ceil100', 1200.0, 0.0),
            (1200.01, 'ceil100', 1300.0, 99.99),
        ]
        for total, mode, target, delta in cases:
            got_target, got_delta = self.svc.calc_rounding_target(total, mode)
            self.assertAlmostEqual(got_target, target, places=6,
                                   msg='取整 %s %s' % (total, mode))
            self.assertAlmostEqual(got_delta, delta, places=6)

    def test_validation_rejects_missing_unit(self):
        result, error_code, _ = self.svc.compute_investment({'engineering_total': 5000})
        self.assertIsNone(result)
        self.assertEqual(error_code, self.svc.ERROR_UNIT_REQUIRED)

    def test_validation_rejects_missing_param(self):
        result, error_code, _ = self.svc.compute_investment(
            {'engineering_total_unit': 'wan'})
        self.assertIsNone(result)
        self.assertEqual(error_code, self.svc.ERROR_PARAM_MISSING)

    def test_validation_rejects_negative_and_bad_enum(self):
        _, code_neg, _ = self.svc.compute_investment({
            'engineering_total': -1, 'engineering_total_unit': 'wan'})
        self.assertEqual(code_neg, self.svc.ERROR_VALUE_OUT_OF_RANGE)
        _, code_unit, _ = self.svc.compute_investment({
            'engineering_total': 1, 'engineering_total_unit': 'kw'})
        self.assertEqual(code_unit, self.svc.ERROR_ENUM_UNKNOWN)
        _, code_mode, _ = self.svc.compute_investment({
            'engineering_total': 1, 'engineering_total_unit': 'wan',
            'rounding_mode': 'magic'})
        self.assertEqual(code_mode, self.svc.ERROR_ENUM_UNKNOWN)

    def test_yuan_to_wan_conversion(self):
        result, _, _ = self.svc.compute_investment({
            'engineering_total': 50000000, 'engineering_total_unit': 'yuan'})
        # 5000 万：生产 JS 管理费 = 20 + 4000*1.5% = 80（core 的 60 是旧口径错值）
        self.assertAlmostEqual(
            result['display_result']['management_fee_wan'], 80.0, places=2)

    def test_compute_includes_rounding(self):
        result, _, _ = self.svc.compute_investment({
            'engineering_total': 1234.56, 'engineering_total_unit': 'wan',
            'rounding_mode': 'ceil100'})
        raw_total = result['raw_result']['other_fees_subtotal_wan'] \
            + result['raw_result']['management_fee_wan']
        target, _ = self.svc.calc_rounding_target(raw_total, 'ceil100')
        self.assertAlmostEqual(
            result['display_result']['fees_total_wan'], target, places=2)
        self.assertAlmostEqual(
            result['display_result']['rounding_delta_wan'],
            self.svc.round2(target - self.svc.round2(raw_total)), places=2)


if __name__ == '__main__':
    unittest.main()

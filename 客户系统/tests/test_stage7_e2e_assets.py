"""阶段 7 / F4 C11：仓库内离线 E2E 冒烟测试资产静态检查。

覆盖：
1. 资产文件齐全（README、package.json、.gitignore、seed/serve/run_e2e、run_smoke）；
2. package.json 为 private、仅 devDependencies 固定精确版本 playwright-core，不引入生产依赖/浏览器下载；
3. 种子、服务、编排脚本使用 Path(__file__).resolve()（无本机绝对盘符路径、无生产 IP/远程 URL），
   服务只绑定 127.0.0.1，种子隔离 .runtime 并屏蔽 .env、清空 Dify、关闭后台调度；
4. run_e2e.py 默认清空 .runtime、编排 seed/serve/smoke、finally 中只终止本次服务子进程、透传退出码；
5. run_smoke.cjs 含离线 route abort、各类页面选择器/断言、pageerror/console/本地失败/坏响应收集与 process.exitCode；
6. 本目录资产不包含 .workbuddy 临时目录、旧 qa.db、盘符路径、非回环 URL 或 0.0.0.0；
7. seed/serve/run_e2e 可通过 py_compile 编译；若本机有 node 则对 run_smoke.cjs 执行 node --check（不存在则跳过）。
8. F4 E2E 扩展：种子为项目 1 追加 105 条合成操作日志（含既有 1 条共 106 条，超过 100 上限），
   run_smoke.cjs 第 11 组覆盖操作日志上限/总数/截断提示/390，README 与脚本常量保持一致。

只做静态检查/语法编译，不启动浏览器、不拉起服务、不访问远程/生产。
运行方式（在 客户系统/ 目录）：
    python -m unittest tests.test_stage7_e2e_assets -v
"""

import json
import os
import py_compile
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse

TESTS_DIR = Path(__file__).resolve().parent
E2E_DIR = TESTS_DIR / 'e2e'
EXPECTED_PLAYWRIGHT_VERSION = '1.66.1'

REQUIRED_FILES = (
    'README.md',
    'package.json',
    '.gitignore',
    'seed_demo.py',
    'serve_demo.py',
    'run_e2e.py',
    'run_smoke.cjs',
)

PYTHON_SCRIPTS = ('seed_demo.py', 'serve_demo.py', 'run_e2e.py')

DRIVE_PATH_RE = re.compile(r'(?<![A-Za-z0-9_])[A-Za-z]:[\\/]')
URL_RE = re.compile(r'''https?://[^\s'"`<>)\]}]+''')
IPV4_RE = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')


def read_asset(name):
    return (E2E_DIR / name).read_text(encoding='utf-8')


class E2EAssetsStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.package = json.loads(read_asset('package.json'))
        cls.seed = read_asset('seed_demo.py')
        cls.serve = read_asset('serve_demo.py')
        cls.orchestrator = read_asset('run_e2e.py')
        cls.smoke = read_asset('run_smoke.cjs')
        cls.readme = read_asset('README.md')
        cls.gitignore = read_asset('.gitignore')

    # ---------- 文件与依赖策略 ----------

    def test_required_assets_exist(self):
        for name in REQUIRED_FILES:
            path = E2E_DIR / name
            self.assertTrue(path.is_file(), '缺少 E2E 资产文件：%s' % name)
            self.assertGreater(path.stat().st_size, 0, 'E2E 资产文件为空：%s' % name)
        self.assertTrue((TESTS_DIR / 'test_stage7_e2e_assets.py').is_file())
        # 不在 e2e 目录内新增会被 unittest discover 误当 Python 测试的文件
        self.assertEqual(list(E2E_DIR.glob('test_*.py')), [])

    def test_package_json_is_dev_only_and_pins_exact_version(self):
        self.assertIs(self.package.get('private'), True, 'package.json 必须 private: true')
        self.assertEqual(
            self.package.get('scripts', {}).get('e2e'),
            'node run_smoke.cjs',
            'scripts.e2e 应为 node run_smoke.cjs',
        )
        self.assertNotIn('postinstall', self.package.get('scripts', {}))
        dependencies = self.package.get('dependencies') or {}
        self.assertNotIn('playwright-core', dependencies, '不得进入生产 dependencies')
        dev_dependencies = self.package.get('devDependencies') or {}
        version = dev_dependencies.get('playwright-core')
        self.assertEqual(version, EXPECTED_PLAYWRIGHT_VERSION)
        self.assertRegex(version, r'^\d+\.\d+\.\d+$', '必须固定精确版本，不得 ^/~ 浮动')
        self.assertNotIn('playwright', dev_dependencies, '不得引入会下载浏览器的 playwright 包')

    def test_gitignore_ignores_local_dependencies_and_runtime(self):
        lines = [line.strip() for line in self.gitignore.splitlines()]
        self.assertIn('node_modules/', lines)
        self.assertIn('.runtime/', lines)
        self.assertIn('__pycache__/', lines)

    # ---------- Python 资产：隔离、合成凭据与安全路径 ----------

    def test_python_scripts_derive_paths_from_file_location(self):
        for name, source in (
            ('seed_demo.py', self.seed),
            ('serve_demo.py', self.serve),
            ('run_e2e.py', self.orchestrator),
        ):
            self.assertIn('Path(__file__).resolve()', source, '%s 应使用 Path(__file__).resolve()' % name)
        self.assertIn('parents[2]', self.seed, 'seed_demo.py 应通过 parents[2] 定位应用目录')
        self.assertIn('E2E_DATA_DIR', self.seed)
        self.assertIn('.runtime', self.seed)
        self.assertIn("DB_FILENAME = 'e2e.db'", self.seed)
        self.assertIn('E2E_PORT', self.serve)
        self.assertIn('E2E_PORT', self.orchestrator)

    def test_seed_isolated_config_and_synthetic_credentials(self):
        # 屏蔽 env_loader：导入 web.config 时不读取 .env
        self.assertIn("sys.modules['env_loader']", self.seed)
        self.assertIn('load_env_file', self.seed)
        for assignment in (
            'Config.BASEDIR',
            'Config.SQLALCHEMY_DATABASE_URI',
            'Config.UPLOAD_FOLDER',
            'Config.STANDARD_FILES_FOLDER',
            'Config.SECRET_KEY',
            'Config.ADMIN_INITIAL_PASSWORD',
            'Config.AI_SERVICE_TOKEN',
            'Config.AI_TASK_SCHEDULER_ENABLED = False',
            'Config.FOLLOWUP_SCHEDULER_ENABLED = False',
            'Config.DIFY_API_KEY = None',
            "Config.DIFY_BASE_URL = None",
        ):
            self.assertIn(assignment, self.seed, assignment)
        # 合成账号/口令/数据契约
        for literal in (
            'QaDemo-20261223!', 'qa_admin', 'qa_owner', 'qa_other', 'qa_visitor',
            '邯郸市某区养老服务能力提升项目', '待人工审核', '已审核', '编制中',
            'is_valid=0', 'StandardFile',
        ):
            self.assertIn(literal, self.seed, literal)
        self.assertIn('合成回收站项目', self.seed)
        self.assertIn('deleted_by', self.seed)
        self.assertIn("report_id != 1", self.seed, '种子应确保 project_id/report_id 幂等为 1')
        self.assertIn("'--reset'", self.seed, '种子应兼容 --reset 参数')
        # 自定义数据目录保护：.runtime 之外的非空目录必须拒绝
        self.assertIn('拒绝自动清理', self.seed)
        self.assertIn('for_write', self.seed)
        self.assertIn('shutil.rmtree', self.seed)

    def test_serve_binds_loopback_only_without_reloader_or_debug(self):
        self.assertIn("HOST = '127.0.0.1'", self.serve)
        self.assertIn('DEFAULT_PORT = 8899', self.serve)
        self.assertIn(
            'app.run(host=HOST, port=port, debug=False, use_reloader=False, threaded=True)',
            self.serve,
        )
        self.assertNotIn('0.0.0.0', self.serve)
        self.assertNotIn('debug=True', self.serve)
        self.assertNotIn('use_reloader=True', self.serve)
        # 启动时不自动 seed 到非隔离目录：只校验已有隔离库后启动
        self.assertIn('DB_FILENAME', self.serve)
        self.assertIn('resolve_data_dir(for_write=False)', self.serve)
        self.assertNotIn('seed_database', self.serve)

    def test_orchestrator_contract_seed_server_smoke_cleanup_and_exit_code(self):
        for token in (
            'seed_demo.py', 'serve_demo.py', 'run_smoke.cjs',
            'E2E_BASE_URL', 'E2E_SHOTS_DIR', 'E2E_DATA_DIR',
            'os.environ.copy()', 'sys.executable',
            "shutil.which('node')", "require.resolve('playwright-core')",
            'subprocess.run', 'subprocess.Popen',
            'urllib.request', 'ProxyHandler({})', '127.0.0.1',
            'terminate()', 'kill()', 'taskkill', "'/PID'",
            'finally:', 'return smoke_rc', 'smoke_rc = smoke_proc.wait()',
        ):
            self.assertIn(token, self.orchestrator, token)
        self.assertNotIn('shell=True', self.orchestrator)
        self.assertNotIn('0.0.0.0', self.orchestrator)
        self.assertIn('E2E_PORT', self.orchestrator)
        self.assertIn('reset_runtime_dir', self.orchestrator)
        self.assertIn('--no-reset', self.orchestrator)

    def test_python_scripts_are_syntactically_compilable(self):
        with tempfile.TemporaryDirectory(prefix='e2e-pycompile-') as tempdir:
            for name in PYTHON_SCRIPTS:
                cfile = os.path.join(tempdir, name + 'c')
                py_compile.compile(str(E2E_DIR / name), cfile=cfile, doraise=True)
                self.assertTrue(os.path.isfile(cfile), name)

    # ---------- run_smoke.cjs 离线与覆盖契约 ----------

    def test_run_smoke_offline_route_and_error_collection(self):
        for token in (
            "require('playwright-core')",
            'E2E_BROWSER_PATH',
            'E2E_BASE_URL',
            'E2E_SHOTS_DIR',
            'http://127.0.0.1:8899',
            'http://',
            '127.0.0.1', 'localhost', '::1',
            "context.route('**/*'", 'route.abort()', "startsWith('data:')", "startsWith('blob:')",
            'externalAttempts',
            "page.on('pageerror'", "page.on('console'", "msg.type() === 'error'",
            "page.on('requestfailed'", "page.on('response'", 'status() >= 400',
            'failedLocal', 'badResponses', 'consoleErrors', 'pageErrors',
            'process.exitCode',
            'function check(name, cond, detail)',
            'headless: true',
            '拒绝', '只允许本机回环',
        ):
            self.assertIn(token, self.smoke, token)

    def test_run_smoke_covers_required_pages_selectors_and_scenarios(self):
        for token in (
            # 页面入口
            '/auth/login', '/home', '/admin/projects', '/admin/users',
            '/admin/projects/trash', '/admin/operations', '/my_projects', '/seal/',
            '/project/1/report/1#deliverables', '/project/add', '/auth/change_password',
            '/project/1/investment', '/project/1/finance/normal', '/project/1/energy',
            # 经营总览
            'hd-stat', 'monthChart', 'areaChart', 'engChart', 'homeEmptySearch',
            '#searchKeyword', '#searchBtn', '#resetBtn', '/api/projects/search',
            # 项目管理 / 人员 / 回收站 / 运营
            'tr[data-project-row]', 'admEmptyState', '#adminKeyword', '#adminSearchBtn',
            '#adminResetBtn', '#role', '#visitorProjectSection',
            '[data-user-id]', '#editUserModal', '#editUsername', 'dialog.ui-dialog',
            'ui-btn--secondary', 'form[data-confirm="true"]', '#petty-tab', '#tab-petty',
            '#expense-tab', '#addExpenseModal', '#expenseType', '#projectSelectGroup',
            # 签章 / 工作区深链
            '#drop', '#file', '#errBox', '仅支持 .pdf 或 .docx',
            'rwTabOutput', 'rwPanelOutput', 'rwSectionTitle', '1.1 项目概况',
            "location.hash = '#sec-2'", '#deliverables',
            # 项目新增 / 修改密码
            '#name', '#invoice_status', '#invoiced_amount_group', '#payment_status',
            '#settled_amount_group', '部分开票', '部分结清', '-5', '.pf-error',
            '#old_password', '#new_password', '#confirm_password', '#confirmPasswordError',
            # 计算器皮肤
            '.calc-page', 'calculator_skin.css', 'pieChart', 'barChart',
            # 项目详情操作日志上限（种子：项目 1 共 106 条，仅渲染最近 100 条）
            '/project/detail/1', '#tab-logs', '.wb-tab-count', '#panel-logs', '#wbLogCapNote',
            '.wb-log-item', '共 106 条操作记录，仅显示最近 100 条。',
            'E2E-Log-105', 'E2E-Log-006', 'E2E-Log-001',
        ):
            self.assertIn(token, self.smoke, token)
        for invariant in (
            'externalAttempts.length === 0',
            'pageErrors.length === 0',
            'consoleErrors.length === 0',
            'failedLocal.length === 0',
            'badResponses.length === 0',
        ):
            self.assertIn(invariant, self.smoke, invariant)

    def test_log_cap_seed_fixture_and_smoke_scenario_are_consistent(self):
        # 种子：项目 1 在既有 1 条日志之外追加 105 条时间递增的合成日志，共 106 条；
        # 末尾自检总数与最近 100 条顺序（E2E-Log-105..006 倒序），并输出日志统计。
        for token in (
            'SYNTHETIC_LOG_COUNT = 105',
            "SYNTHETIC_LOG_PREFIX = 'E2E-Log-'",
            'EXPECTED_PROJECT1_LOG_TOTAL = 106',
            'RECENT_LOG_WINDOW = 100',
            "content='%s%03d' % (SYNTHETIC_LOG_PREFIX, index)",
            'log_base = now + datetime.timedelta(minutes=1)',
            'order_by(Log.time.desc(), Log.id.desc())',
            '.limit(RECENT_LOG_WINDOW)',
            'if logs_total != EXPECTED_PROJECT1_LOG_TOTAL:',
            'if [row.content for row in recent_logs] != expected_recent:',
            'logs_total=%d logs_recent=%d newest_log=%s oldest_recent_log=%s',
        ):
            self.assertIn(token, self.seed, token)
        # 冒烟：第 11 组在 engineer 已登录的 /project/detail/1 上只读切换日志页签，
        # 断言总数/提示/100 条/最新与截断边界/1440 与 390 无溢出/无新增 pageerror。
        for token in (
            'PROJECT1_LOG_TOTAL = 106',
            'PROJECT1_LOG_RENDER_LIMIT = 100',
            "PROJECT1_LOG_CAP_NOTE = '共 106 条操作记录，仅显示最近 100 条。'",
            "PROJECT1_LOG_NEWEST = 'E2E-Log-105'",
            "PROJECT1_LOG_OLDEST_RECENT = 'E2E-Log-006'",
            "PROJECT1_LOG_FIRST_TRUNCATED = 'E2E-Log-005'",
            "PROJECT1_LOG_EARLIEST = 'E2E-Log-001'",
            "await runSafe('11 项目详情操作日志上限'",
            "gotoPage(page, '/project/detail/1')",
            "page.click('#tab-logs')",
            "document.querySelectorAll('#panel-logs .wb-log-item')",
            "const panel = document.getElementById('panel-logs')",
            "const note = document.getElementById('wbLogCapNote')",
            "tab.querySelector('.wb-tab-count')",
            'desktop.noteVisible && desktop.noteText === PROJECT1_LOG_CAP_NOTE',
            'desktop.itemCount === PROJECT1_LOG_RENDER_LIMIT',
            'desktop.firstItemText.includes(PROJECT1_LOG_NEWEST)',
            '!desktop.panelText.includes(PROJECT1_LOG_EARLIEST)',
            'desktop.overflowX <= 0',
            "await page.setViewportSize({ width: 390, height: 844 })",
            "await page.reload({ waitUntil: 'load', timeout: 30000 })",
            'mobile.noteText === PROJECT1_LOG_CAP_NOTE',
            'mobile.itemCount === PROJECT1_LOG_RENDER_LIMIT',
            'mobile.overflowX <= 0',
            'pageErrors.length === errBefore',
            "await shot(page, 'project-detail-logs-1440')",
            "await shot(page, 'project-detail-logs-390')",
        ):
            self.assertIn(token, self.smoke, token)
        # 场景顺序：第 11 组位于第 10 组之后、全局不变量之前。
        self.assertLess(
            self.smoke.index("await runSafe('10 计算器皮肤'"),
            self.smoke.index("await runSafe('11 项目详情操作日志上限'"),
        )
        self.assertLess(
            self.smoke.index("await runSafe('11 项目详情操作日志上限'"),
            self.smoke.index("await runSafe('全局不变量'"),
        )
        # README 同步记录 11 组页面场景、种子日志总数 106/上限 100 与实测 102 项。
        for token in (
            '11 组页面场景', '日志上限', '106', '100', '102',
            'E2E-Log-105', 'E2E-Log-006', 'E2E-Log-001', '#wbLogCapNote',
            '共 106 条操作记录，仅显示最近 100 条。',
        ):
            self.assertIn(token, self.readme, token)

    # ---------- README 与全目录清洁性 ----------

    def test_readme_documents_usage_isolation_and_uncovered_scope(self):
        for token in (
            'dev-only', 'playwright-core', 'npm install', 'Node.js 20+',
            'python tests/e2e/run_e2e.py', 'E2E_PORT', 'E2E_BASE_URL',
            'E2E_DATA_DIR', 'E2E_BROWSER_PATH', 'E2E_SHOTS_DIR', 'NODE_PATH',
            '.runtime', '.gitignore', '.env', '生产', '合成', '未覆盖', '清理',
            'node_modules/', 'externalAttempts', '102', '11 组页面场景', '日志上限', '106',
        ):
            self.assertIn(token, self.readme, token)

    def test_no_machine_paths_temp_qa_db_or_non_loopback_network_targets(self):
        # 只检查本目录直接文件（不含 .runtime/ 与 node_modules/）。
        files = [path for path in sorted(E2E_DIR.iterdir()) if path.is_file()]
        self.assertTrue(files)
        for path in files:
            text = path.read_text(encoding='utf-8')
            self.assertNotIn('.workbuddy', text, path.name)
            self.assertNotIn('qa.db', text, path.name)
            self.assertNotIn('0.0.0.0', text, path.name)
            self.assertIsNone(DRIVE_PATH_RE.search(text), '%s 含本机盘符路径' % path.name)
            for match in URL_RE.findall(text):
                # 允许 run_e2e.py 中由回环常量拼接的格式化模板（如 http://%s:%d）。
                if any(marker in match for marker in ('%s', '%d', '{', '}')):
                    continue
                parsed = urlparse(match)
                self.assertEqual(parsed.scheme, 'http', '%s 不应含 https/远程地址：%s' % (path.name, match))
                self.assertIn(
                    parsed.hostname,
                    ('127.0.0.1', 'localhost', '::1'),
                    '%s 含非回环 URL：%s' % (path.name, match),
                )
            for ip in IPV4_RE.findall(text):
                self.assertEqual(ip, '127.0.0.1', '%s 含非回环 IP 字面量：%s' % (path.name, ip))

    def test_node_syntax_check_run_smoke_if_node_available(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('本机未找到 node，跳过 node --check（不联网安装）')
        result = subprocess.run(
            [node, '--check', str(E2E_DIR / 'run_smoke.cjs')],
            cwd=str(E2E_DIR),
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=60,
        )
        self.assertEqual(
            result.returncode,
            0,
            'node --check run_smoke.cjs 失败：\n%s\n%s' % (result.stdout, result.stderr),
        )


if __name__ == '__main__':
    unittest.main()

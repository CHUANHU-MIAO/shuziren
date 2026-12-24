# 仓库内离线 E2E 冒烟测试（dev-only）

本目录把原先散落在本机临时 QA 目录里的浏览器关键路径走查，沉淀为 **仓库内可复跑、可审查、与生产隔离** 的离线 E2E 冒烟资产（对应 F4 评估 C11）。

## 1. 定位与边界

- **仅开发/测试使用（dev-only）**：不进入生产依赖、不改运行时代码/模板/配置/`requirements`。
- **完全离线**：只访问脚本自己拉起的 `http://127.0.0.1:<端口>`；浏览器上下文对每个请求做 `route('**/*')` 拦截，仅放行本机 origin 与 `data:`/`blob:`，其余请求记录到 `externalAttempts` 并 `abort`。
- **隔离数据**：只使用 `tests/e2e/.runtime/data/e2e.db` 合成 SQLite 与 `.runtime/data/uploads` 临时上传目录；种子脚本不读取 `.env`、不加载生产密钥/令牌（导入 `web.config` 前屏蔽 `env_loader`，并清空 Dify 配置、关闭后台调度）。
- **禁止**：把 `E2E_BASE_URL` 指向生产/远程/真实业务实例；把 `E2E_DATA_DIR` 指向真实数据库或包含业务数据的目录；复制真实客户资料、真实凭据或 `.env` 内容到本目录。
- **合成凭据**：`qa_admin`、`qa_owner`、`qa_other`、`qa_visitor`（口令 `QaDemo-20261223!`）及脚本内的 secret/token 均为本地合成测试值，仅用于隔离实例；**不是**生产账号或密钥，禁止复用。

## 2. 目录

| 文件 | 作用 |
|---|---|
| `seed_demo.py` | 自包含合成种子：在隔离目录重建 SQLite、合成用户/项目/报告（38 个叶子章节，`1.1 项目概况` 为 section id 2 待人工审核、id 3 已审核、id 4 编制中）、2 个已删除项目、2 个解析任务/事实/待执行任务、3 个合成标准文件；并为项目 1 追加 105 条合成操作日志（`qa_owner`，`E2E-Log-001`…`E2E-Log-105`，时间递增），加上既有 1 条种子日志后项目 1 共 **106** 条（页面仅显示最近 100 条：`E2E-Log-105`…`E2E-Log-006`；更早的 `E2E-Log-001`…`E2E-Log-005` 与既有种子日志保留在库中但不渲染）。种子末尾自检总数与最近 100 条顺序，并在 `SEED_OK` 输出 `logs_total=106 logs_recent=100`。仅清理 `.runtime` 下的数据目录；`.runtime` 之外的非空 `E2E_DATA_DIR` 一律拒绝。 |
| `serve_demo.py` | 使用同一隔离 Config 启动本地 Flask 服务：仅绑定 `127.0.0.1`，默认端口 `8899`，`debug=False`、`use_reloader=False`、`threaded=True`；启动前要求隔离库已由种子生成，不自动 seed 其它目录。 |
| `run_e2e.py` | 一键编排：默认清空 `.runtime` → 生成种子 → 启动服务并等待就绪 → 运行 `run_smoke.cjs`（`cwd=tests/e2e`）→ `finally` 中仅终止本次服务子进程（`terminate`/`kill`，Windows 兜底 `taskkill /PID`）。退出码：0 通过；1 冒烟失败；2 环境/依赖/启动失败。 |
| `run_smoke.cjs` | Playwright（`playwright-core`）+ 系统 Edge/Chrome 离线冒烟脚本：11 组页面场景 + 全局不变量（无外部请求、无 `pageerror`/`console.error`、无本地请求失败、无 `>=400` 响应），输出逐项 PASS/FAIL、汇总与失败明细，失败时 `process.exitCode=1`。第 11 组覆盖项目详情操作日志总数/最近 100 条/截断提示与 390 复查。 |
| `package.json` | `private: true`；仅 `devDependencies` 固定精确版本 `playwright-core`（不下载浏览器、不使用 `^`/`~`）；`npm run e2e` 等价于 `node run_smoke.cjs`。 |
| `.gitignore` | 忽略 `node_modules/`、`.runtime/`、`__pycache__/` 及本地日志/截图。 |
| `../test_stage7_e2e_assets.py` | 静态回归测试（unittest）：校验上述资产存在、依赖固定、脚本无本机绝对路径/远程 URL、离线与隔离契约、关键选择器覆盖、Python 可编译、`node --check` 通过；**不启动浏览器或服务**，不拖慢全量 unittest。 |

## 3. 前置条件

1. Python 环境与现有 Web 测试一致（Flask、SQLAlchemy 等既有运行依赖已安装即可）。
2. Node.js 20+（本机实测 Node v26.14.0）。
3. 本机已安装 **Microsoft Edge 或 Google Chrome**（脚本按平台常见路径查找，可用 `E2E_BROWSER_PATH` 显式指定浏览器可执行文件）。不下载 Playwright 浏览器。
4. 安装 dev-only 的 `playwright-core@1.66.1`（版本在 `package.json` 固定）：

   ```powershell
   cd 客户系统\tests\e2e
   npm install
   ```

   安装后 `node_modules/` 只留在本地且已被 `.gitignore` 忽略，**不要提交**。
   若本机已有 `playwright-core` 安装，可通过 `NODE_PATH` 复用，无需联网安装：

   ```powershell
   $env:NODE_PATH = '<已有 node_modules 目录>'
   ```

## 4. 运行步骤（一条命令）

在 `客户系统/` 目录（或任意目录，脚本会自动定位）执行：

```powershell
python tests/e2e/run_e2e.py
```

脚本会自动完成种子、本地服务、浏览器冒烟与子进程清理，并在结束时打印通过/失败统计。也可分步运行：

```powershell
python tests/e2e/seed_demo.py
python tests/e2e/serve_demo.py          # 另开终端；仅监听 127.0.0.1:8899
$env:E2E_BASE_URL = 'http://127.0.0.1:8899'
node tests/e2e/run_smoke.cjs
```

仅重跑冒烟（复用当前隔离服务）时可使用 `node tests/e2e/run_smoke.cjs`；默认基址 `http://127.0.0.1:8899`。`run_smoke.cjs` 会拒绝非回环的 `E2E_BASE_URL`。

## 5. 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `E2E_PORT` | `8899` | 本地服务端口（`run_e2e.py`、`serve_demo.py` 使用）。 |
| `E2E_BASE_URL` | `http://127.0.0.1:8899` | 冒烟脚本目标地址，仅允许 `127.0.0.1`/`localhost`/`::1`；`run_e2e.py` 自动传入本机地址。 |
| `E2E_DATA_DIR` | `tests/e2e/.runtime/data` | 隔离数据目录。`.runtime` 之外的路径仅当不存在或为空目录时才允许；非空将拒绝并要求手工清理。 |
| `E2E_BROWSER_PATH` | 自动查找系统 Edge/Chrome | 指定浏览器可执行文件。 |
| `E2E_SHOTS_DIR` | `tests/e2e/.runtime/shots` | 截图输出目录（`.runtime` 已忽略）。 |
| `NODE_PATH` | 无 | 透传给 Node 以复用已有 `playwright-core` 安装；不设置时由 `tests/e2e/node_modules` 解析。 |

## 6. 隔离数据、清理与安全

- 每次 `run_e2e.py` 默认清空并重建 `tests/e2e/.runtime`（`--no-reset` 可保留日志/截图；种子仍会重建隔离数据目录）。所有数据都在 `.runtime`，不触碰 `客户系统/instance/`、`上传的文件/`、生产数据库或任何远程服务。
- 种子写入的 105 条 `E2E-Log-*` 操作日志全部为合成文本（用户 `qa_owner`），仅写入隔离 `e2e.db`；不引用真实客户资料，不读写任何生产/主工作区数据库。
- `seed_demo.py` 始终只清空隔离数据目录：默认 `.runtime/data`；自定义 `E2E_DATA_DIR` 若位于 `.runtime` 内允许自动清理；位于 `.runtime` 之外时必须不存在或为空目录，否则直接拒绝执行（不会递归删除未知目录）。同时拒绝磁盘根目录、应用目录及其上级目录。
- 清理（可选；`.runtime` 与 `node_modules` 本身已被忽略，不入库）：

  ```powershell
  Remove-Item -Recurse -Force tests\e2e\.runtime, tests\e2e\node_modules
  ```

  ```bash
  rm -rf tests/e2e/.runtime tests/e2e/node_modules
  ```

- 本目录资产不读取 `.env`、不打印任何环境密钥；服务日志、种子日志、冒烟输出与截图均写入 `.runtime/`，属于本地失败排查产物，不入库。

## 7. 覆盖场景

种子数据下逐项断言（详见 `run_smoke.cjs`）：

1. **admin 登录 → `/home` 经营总览**：h1「经营总览」、4 个统计卡、`#monthChart/#areaChart/#engChart` 的 canvas 像素尺寸；搜索不存在词 → `/api/projects/search` 后 0 行且 `#homeEmptySearch` 可见；重置恢复 1 行；1440 无整页横溢出；390 重载后 `overflowX<=0` 且三图 canvas 仍有尺寸。
2. **admin `/admin/projects`**：h1「项目管理」、至少 1 行 `tr[data-project-row]`；搜索不存在词 → 0 行且 `#admEmptyState` 可见；点击 `#adminResetBtn` 后清空筛选回到 `/admin/projects` 且 1 行；390 无整页横溢出。
3. **admin `/admin/users`**：h1「人员管理」；角色选 `visitor` → `#visitorProjectSection` 可见、切回 `engineer` 隐藏；打开首位用户编辑模态（`#editUserModal.show`、`#editUsername` 有值）并关闭；点击删除表单 submit → `dialog.ui-dialog` 打开、默认焦点为取消、取消后仍在 `/admin/users` 且账号行数不变；390 无整页横溢出。
4. **admin `/admin/projects/trash`**：h1「回收站」、至少 2 个 `form[data-confirm="true"]`；点击恢复 submit → 确认 dialog 打开；取消后仍在 `/admin/projects/trash` 且表单数量不变（不执行真实恢复/彻底删除）。
5. **admin `/admin/operations`**：h1「运营管理」、三张 canvas 有尺寸；切到 `#petty-tab` → `#tab-petty` 可见；切回支出页签打开 `#addExpenseModal`，`#expenseType` 选「项目支出」→ `#projectSelectGroup` 显示，切回空值 → 隐藏；关闭模态；390 无整页横溢出。
6. **engineer 登录 → `/my_projects`**：落在 `/my_projects`，页面加载无 `pageerror`/`console.error`；`/seal/` h1「签章」且 `#drop` 为 `BUTTON`；用临时 `.txt` 设置 `#file` → `#errBox` 可见且含「仅支持 .pdf 或 .docx」；390 无整页横溢出。
7. **engineer 报告工作区深链**：`/project/1/report/1#deliverables` 加载后 `#rwTabOutput aria-selected=true`、`#rwPanelOutput` 可见、`#rwSectionTitle` 为「1.1 项目概况」、hash 保留 `#deliverables`；`location.hash='#sec-2'` 后章节仍为「1.1 项目概况」；再设 `#deliverables` 后成果 tab 重新选中且面板可见；无新增 `pageerror`。
8. **engineer `/project/add`**：`#name/#invoice_status/#invoiced_amount_group/#payment_status/#settled_amount_group` 存在；初始两组隐藏；选「部分开票」→ `invoiced_amount_group` 可见，选「部分结清」→ `settled_amount_group` 可见；名称 + 总投资 `-5` 提交后仍停留在 `/project/add` 且 `.pf-error` 可见（不写入项目）；390 无整页横溢出。
9. **engineer `/auth/change_password`**：三字段与 action `/auth/change_password` 存在；填旧密码、新密码、不一致确认后提交 → `#confirmPasswordError` 可见且仍在 `/auth/change_password`（不真实改密）；390 无整页横溢出。
10. **engineer 计算器页面皮肤**：`/project/1/investment`、`/project/1/finance/normal`、`/project/1/energy` 的 `.calc-page` 与皮肤类、`calculator_skin.css` 实际加载、保存/导出关键按钮可见、1440 与 390 `overflowX<=0`、无新增 `pageerror`；能耗页 `#pieChart/#barChart` 两个 canvas 存在（不校验有数据时的图表绘制/数值）。
11. **engineer 项目详情操作日志上限/截断**（`/project/detail/1`，种子项目 1 共 106 条日志）：点击 `#tab-logs` 后页签选中、`#panel-logs` 可见；`#tab-logs .wb-tab-count` 显示总数 `106`；`#wbLogCapNote` 可见且文案为“共 106 条操作记录，仅显示最近 100 条。”；`#panel-logs .wb-log-item` 恰好 `100` 条，首条为 `qa_owner` 的 `E2E-Log-105`，末条为 `E2E-Log-006`；更早的 `E2E-Log-005` 与最早被截断的 `E2E-Log-001` 不在 `#panel-logs` 及整页可见文本中；1440 无整页横向溢出；390 重载并点开日志页签后提示、计数、100 条日志与截断边界仍成立且无整页横向溢出；场景全程无新增 `pageerror`。只读打开页面与切换页签，不提交写操作。
12. **全局不变量**：`externalAttempts`、`pageErrors`、`consoleErrors`、`failedLocal`、`badResponses` 均为空。

## 8. 失败产物与排查

- `.runtime/seed.log`：种子输出；`.runtime/server.log`：本地 Flask 服务日志；`.runtime/smoke.log`：冒烟逐项输出与失败明细。
- `.runtime/shots/*.png`：关键页面 1440/390 截图；场景抛异常时另存 `error-N.png`。
- 服务子进程在 `run_e2e.py` 的 `finally` 中按本次 PID 终止；如端口被占用会直接报错并提示改 `E2E_PORT`，不会连接或杀掉非本次启动的进程。

## 9. 未覆盖 / 已知限制

- 不执行会改变业务数据的真实提交：人员新增/编辑/删除、回收站恢复/彻底删除、项目新增/编辑合法保存、修改密码提交、运营支出/备用金/删除提交、签章真实文件解析/生成与下载、报告生成/归档/废止、成果下载、导出 Excel、计算器保存/导出/加行/恢复默认系数等均只验证前端校验/交互/展示，不写库、不下载、不调用外部服务。
- 不覆盖真实 Dify/大模型任务轮询与回写、定时跟进调度、通知投递/点击（通知 `link_ref` 由单元测试覆盖）。
- 操作日志上限场景只覆盖 `qa_owner`（项目负责人）访问项目 1 的只读页面表现（1440/390）与合成日志 `E2E-Log-*`；恰好 100 条/3 条、0 条空态、同时间戳 id 倒序、跨项目隔离与访客/管理员可见性仍由 `tests/test_stage7_log_cap.py` 单元测试覆盖；不验证真实生产日志量下的性能，也不覆盖分页/查看全部历史/日志导出。
- 图表只验证 canvas 存在与尺寸；能耗页无合成能耗数据时图表内容可能为空，不做有值绘制/tooltip/保存图片断言。
- 只验证 1440×1000 与 390×844 两个视口；不覆盖其它移动端宽度、横屏、缩放、屏幕阅读器逐键走查；不覆盖分页（种子仅 1 个有效项目；操作日志列表有 106 条但页面只显示最近 100 条，没有分页/加载更多/查看全部历史/导出）。
- 当前仅在 Windows + 系统 Edge（headless）+ `playwright-core 1.66.1` 上实际运行验证；Linux/macOS 候选路径与 Chrome 未在本机逐项实测。
- 尚未接入 CI；本资产为 dev-only 测试资产，不改变生产代码、不随生产部署生效。
- **实现备注（按当前真实 DOM 适配）**：
  - `/admin/projects` 的 `#adminResetBtn` 在模板中是真实 `<a href="/admin/projects">`，但页面 JS 拦截点击后调用 `/api/projects/search` 并用 `pushState` 回到同一 URL；因此脚本既校验其 `A[href="/admin/projects"]` 回退属性，也校验 API 完成后的 URL 与行数结果，不强行断言整页 `navigation` 事件。
  - `/admin/operations` 的「新增支出」按钮位于「支出记录」面板内；脚本在验证 `#petty-tab` 切换后会切回 `#expense-tab` 再打开 `#addExpenseModal`，以符合真实可见性。

## 10. 本机实测记录（2026-12-24）

- 环境：Windows，Python 3.15.2，Node v26.14.0，系统 Microsoft Edge（headless，自动查找），`playwright-core@1.66.1`（通过 `NODE_PATH` 复用已有安装验证，未写入仓库）。
- 命令（在 `客户系统/` 目录）：

  ```powershell
  $env:NODE_PATH = '<已有 node_modules 目录>'
  python -W ignore tests/e2e/run_e2e.py
  ```

- 结果：**102 项检查全部通过（102 PASS / 0 FAIL）**，其中新增第 11 组（`11.1`–`11.12`）12 项全部通过；两次完整实测的冒烟脚本耗时分别为 18.00 秒、18.66 秒，首次含种子与本地服务的整轮编排 22.25 秒；端口 8899；`externalAttempts`、`pageErrors`、`consoleErrors`、`failedLocal`、`badResponses` 均为空。
- 种子输出：`SEED_OK ... logs_total=106 logs_recent=100 newest_log=E2E-Log-105 oldest_recent_log=E2E-Log-006`；截图 `project-detail-logs-1440.png`、`project-detail-logs-390.png` 写入 `.runtime/shots/`（已忽略，不入库）。
- 另：`python -W ignore -m unittest tests.test_stage7_e2e_assets`（14 项，含新增日志种子/场景一致性检查）、`node --check tests/e2e/run_smoke.cjs`、`python -m py_compile tests/e2e/seed_demo.py` 均通过。耗时随机器与浏览器启动速度波动。
- 上一轮（2026-12-23，10 组场景 + 全局不变量）为 90 项通过；本轮新增日志上限场景后为 102 项，原 90 项全部保留且通过。

## 11. 维护约定

- 页面模板/JS 改动导致选择器或真实交互变化时，同步更新 `run_smoke.cjs` 与本目录文档；新增长期关键路径优先补入本冒烟脚本而不是仅留临时脚本。
- 操作日志种子的固定约定（项目 1 共 106 条、仅显示最近 100 条、首条 `E2E-Log-105`、最早被截断的 `E2E-Log-001`）由 `seed_demo.py` 末尾自检；调整日志上限或种子数量时，须同步更新 `seed_demo.py`、`run_smoke.cjs`、本 README 与 `tests/test_stage7_e2e_assets.py`。
- 升级 `playwright-core` 时必须先在目标开发环境实测，再同时更新 `package.json` 的精确版本与静态测试中的版本断言；不得改为浮动版本，不引入浏览器下载或生产依赖。
- 保持静态测试 `tests/test_stage7_e2e_assets.py` 只做读文件/`py_compile`/`node --check`，不得在其中启动浏览器或服务。

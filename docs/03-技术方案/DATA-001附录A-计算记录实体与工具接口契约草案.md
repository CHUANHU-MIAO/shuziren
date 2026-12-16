# DATA-001 附录 A：计算记录实体与工具接口契约（草案，待评审）

**编号：** DATA-001 附录 A（草案）  
**日期：** 2026-12-16  
**状态：** 评审草案。不建表、不写接口代码；口径确认项（见 DEC-001 附录 B）未定稿前不进入实现。  
**前置：** R4 对拍报告（20261216）已产出；首引擎按用户确认=投资估算。  
**依据：** DEV-001 §5 阶段4（计算接口、参数校验、结果记录、AI 调用工作流、追溯）、§9.1/9.4/9.5；ARCH-001 A07；AUTH-001 §3.6；DATA-001 §5/§6；DEC-001 附录 B。

## 1. 目标与边界

- 建立一个**服务端受控计算工具**，让 AI 只能解释/引用计算结果，不能自行编造专业数值。
- 每次计算保存输入快照、公式/口径版本、因子/费率来源、原始结果与展示结果、调用者与时间，可追溯到项目/任务/后续章节。
- 首引擎=**投资估算**；财务、能耗在口径确认后按同契约扩展。
- 本附录只定义契约；实体建表须按 §6 迁移脚本 + 备份回滚，接口实现须口径确认 + 评审通过后另起任务。

## 2. 新增实体（草案，尚未建表）

### 2.1 计算公式版本（calc_formula_version）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | |
| engine | VARCHAR(40) | investment / finance / energy |
| formula_code | VARCHAR(80) | 如 project_management_fee / design_fee |
| version | VARCHAR(40) | 口径版本号（如 investment-2026.1） |
| rule_json | TEXT | 分档/费率/边界/外推规则的快照（JSON） |
| source_type | VARCHAR(40) | 专家复核报告 / 生产导出确认 / 生产页面现状 / core |
| source_ref | VARCHAR(300) | 依据文件/记录标识（不含真实客户原文） |
| effective_from / effective_to | DATETIME | 版本生效区间 |
| confirmed_by / confirmed_at | INTEGER / DATETIME | 业务确认人（users.id）与时间 |
| created_at | DATETIME | |

> `source_type`、`rule_json` 的具体取值待 DEC-001 附录 B 口径确认后定稿（待定项 B-1）。

### 2.2 计算结果记录（calculation_record）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | |
| project_id | INTEGER FK projects.id | 关联项目（可为空：试算场景） |
| task_id | INTEGER FK ai_task.id | 关联 AI 任务 |
| step_id | INTEGER FK ai_task_step.id | 关联步骤（可选） |
| engine | VARCHAR(40) | investment / finance / energy |
| formula_code | VARCHAR(80) | 费用/指标代码 |
| formula_version_id | INTEGER FK calc_formula_version.id | 使用的口径版本 |
| input_snapshot | TEXT | 归一化输入 JSON（含单位声明、缺省值处理、手工覆盖标志） |
| unit_system | VARCHAR(40) | 如 wan-yuan / yuan / percent-decimal |
| factor_source_version | VARCHAR(80) | 因子/费率来源版本（能耗因子表版本等） |
| raw_result | TEXT | 未舍入原始结果 JSON |
| display_result | TEXT | 展示舍入结果 JSON（按业务规则） |
| status | VARCHAR(20) | 成功 / 参数待确认 / 失败 |
| error_code / error_message | VARCHAR(80) / TEXT | 失败或待确认原因 |
| called_by | VARCHAR(40) | service / user；服务身份 id 或用户 id |
| caller_ref | VARCHAR(100) | 服务身份或用户标识 |
| needs_human_confirm | BOOLEAN | 缺失/异常参数需人工确认 |
| confirmed_by / confirmed_at | INTEGER / DATETIME | 人工确认（可选） |
| created_at | DATETIME | |

### 2.3 关联关系

- `calculation_record.project_id/task_id` → 现有 `projects` / `ai_task`（不新增正式业务字段）；
- 后续报告章节（阶段5/6）引用 `calculation_record.id` 作为数值来源（REPORT-001 来源追溯）；
- 计算记录只读留存，不覆盖 `projects` 的投资/合同等正式业务字段。

## 3. 工具接口契约（草案）

### 3.1 服务级鉴权

- 路径前缀：`/api/service/calculations/...`（复用阶段1已实现的 `service_auth` Bearer 服务身份，凭据仅环境变量、无默认回落）。
- 每次调用携带任务上下文：`task_id / project_id / 发起人 / 任务类型 / 授权范围 / 文件清单 / 允许操作 / 是否需人工确认`（DATA-001 §6.2）。
- 鉴权失败返回 401/403/503，不泄露令牌；所有调用写审计。

### 3.2 计算接口

| 方法 | 接口 | 用途 |
|---|---|---|
| POST | `/api/service/calculations/investment` | 投资估算计算（首引擎） |
| GET | `/api/service/calculations/{record_id}` | 查询计算记录 |
| GET | `/api/service/formulas/{engine}/versions` | 查询公式版本 |

> 财务 `/finance`、能耗 `/energy` 接口在口径确认后按同契约开放，当前不实现。

### 3.3 输入 Schema（投资估算，草案）

| 字段 | 类型 | 必填 | 单位/范围 | 校验 | 口径状态 |
|---|---|---|---|---|---|
| engineering_total | number | 是 | 显式声明 yuan 或 wan（字段 engineering_total_unit） | >0 或=0 语义明确；负值拒绝 | 单位口径待 B-1 确认 |
| engineering_total_unit | enum | 是 | yuan / wan | 必填，禁止隐式推断 | 新增，防 D01 |
| building_area | number | 否 | 平方米 | >=0 | 已定 |
| survey_area / survey_unit_price | number | 否 | ㎡ / 元每㎡ | >=0 | 已定 |
| location / build_category / address_category | string | 否 | 地区枚举 | 未知地区转人工 | 已定 |
| discount_rate | number | 否 | 0–100（百分数） | 越界拒绝 | 待 B-6（百分数vs小数） |
| builder/consult/supervision 等 calc_rate | number | 否 | 百分数 | 越界拒绝/缺省用公式版本默认值 | 待 B-1 |
| items[] | array | 否 | 行项目 | 序号/类别/金额校验 | 已定 |

### 3.4 参数校验与缺失处理

- 必填缺失：返回 `PARAM_MISSING` + `needs_human_confirm=true`，不静默补零（区别于生产 `parseFloat()||0`）。
- 单位缺失：返回 `UNIT_REQUIRED`，禁止推断。
- 未知地区/类别：返回 `ENUM_UNKNOWN`，转人工。
- 除零/负值/超范围：返回对应错误码，不产生结果。
- 幂等：请求带 `idempotency_key`，同 key 返回既有 `calculation_record`。

### 3.5 错误码（草案）

| 码 | 含义 |
|---|---|
| PARAM_MISSING | 必填参数缺失（转人工） |
| UNIT_REQUIRED | 单位未声明 |
| ENUM_UNKNOWN | 枚举值未知（转人工） |
| VALUE_OUT_OF_RANGE | 数值越界 |
| FORMULA_VERSION_MISSING | 无生效口径版本 |
| SERVICE_AUTH_FAILED / NOT_CONFIGURED | 服务鉴权失败/未配置 |
| CALC_INTERNAL_ERROR | 计算内部错误 |

## 4. 迁移、备份与回滚

- 新增 2 张表（`calc_formula_version`、`calculation_record`），**不改任何现有业务表**。
- 迁移脚本置于 `客户系统/scripts/`，执行前自动备份 SQLite，打印回滚命令；预览模式默认，加 `--apply` 才执行。
- 先在临时库验证建表与外键，再在生产库（备份后）执行；保留回滚脚本。

## 5. 待评审/待确认（阻塞实现）

| 编号 | 事项 | 来源 |
|---|---|---|
| B-1 | 投资权威分档表/费率/超表策略 | DEC-001 附录 B 确认项1 |
| B-2 | 财务回收期 1 年偏差是否缺陷及修正 | 确认项2 |
| B-3 | IRR 算法/量纲/无解口径 | 确认项3 |
| B-4 | 能耗导出 include 过滤缺陷 | 确认项4 |
| B-5 | 能耗因子权威来源与版本 | 确认项5 |
| B-6 | 容差与舍入时机、百分数vs小数单位 | 确认项6 |
| R-1 | 本附录实体/接口结构评审通过 | 本轮评审 |
| R-2 | 迁移脚本备份回滚验证 | 实现前置 |

**结论：** 上述确认与评审完成前，不建表、不写接口、不开放 AI 引用 core 数值。本附录仅作为阶段4设计评审输入。

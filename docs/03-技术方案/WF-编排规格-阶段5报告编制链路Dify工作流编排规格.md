# WF-04~12 Dify 工作流编排规格（阶段5 报告编制链路联调用）

**版本：** V0.2
**日期：** 2026-12-16
**状态：** 已实施——8 个工作流已由脚本自动建成并发布（V0.2 变更：记录 workflow_code 命名、自动化构建方式与 SSRF 配置；联调结果见测试与验收记录）
**依据：** AGENT-001 §5（各工作流定义）；TASK-001（任务状态机与回调）；DATA-001 附录A（工具接口契约）；DEC-001 附录B/C（计算与报告口径）；`web/blueprints/ai_service_api.py`、`ai_calc.py` 已实现的服务级 API。
**边界：** 业务系统侧接口已全部就绪（2026-12-16）；Dify 不承担正式业务状态唯一存储职责（ARCH-001 冻结决策）。

---

## 一、环境配置（建工作流前）

| 配置项 | 值 | 说明 |
|---|---|---|
| 业务系统基址 | `https://<业务系统域名>`（cloudflared 隧道地址） | 服务级 API 调用目标 |
| 服务级令牌 | `Authorization: Bearer <AI_SERVICE_TOKEN>` | 值取自业务系统 `.env` 的 `AI_SERVICE_TOKEN`，**写入 Dify 工作流的"HTTP 请求"节点凭据/环境变量，不得写进提示词或代码节点明文** |
| 工作流 API Key | `DIFY_WORKFLOW_API_KEYS`（业务系统 `.env`，格式 `WF-xx=app-xxx;...`） | 每个工作流发布后在 Dify「API 访问」页生成 |

调用方向：**Dify 工作流 → 业务系统**（读上下文、写章节草稿、算计算）；**业务系统调度器 → Dify**（POST `/workflows/run` 启动，已有 `dify_client.py`）。

## 二、服务级 API 契约（业务系统已实现，全部需 Bearer 头）

| 端点 | 方法 | 用途 | 关键约束 |
|---|---|---|---|
| `/api/service/tasks/<task_id>/context` | GET | 任务授权上下文（八项：任务信息/授权范围/允许动作等） | 只返回本任务范围 |
| `/api/service/reports/<report_id>/context?task_id=<n>` | GET | 报告章节树+各章节草稿内容 | task_id 必须与报告同项目，跨项目 403 |
| `/api/service/sections/<section_id>/content` | POST | 回写章节草稿：落版本+状态流转"AI初稿完成" | body: `{task_id, content, source_reference[], change_summary}`；非草稿态 400 |
| `/api/service/calculations/investment` | POST | 投资估算受控计算 | body 见 DATA-001 附录A；错误码 PARAM_MISSING/UNIT_REQUIRED/ENUM_UNKNOWN/VALUE_OUT_OF_RANGE |
| `/api/service/calculations/finance` | POST | 财务计算（NPV/IRR/回收期） | 同上 |
| `/api/service/calculations/energy` | POST | 能耗计算（tce 合计/年费用） | 同上 |
| `/api/service/calculations` | GET | 计算记录列表（`?project_id=&engine=&needs_confirm=`） | AI 引用计算数值必须来自记录且注明来源 |
| `/api/service/calculations/<id>` | GET | 单条计算记录 | 同上 |
| `/api/service/calculations/<id>/explanation` | GET | AI 解释（模板拼装+来源声明） | 不得修改数值 |
| `/api/service/formulas/<engine>/versions` | GET | 公式口径版本 | — |

通用响应：`{"success": bool, "data": ...}`；错误 4xx 附 `error`（计算另有 `error_code`）。

## 三、通用编排模板（9 个工作流共用骨架）

```
开始(接收 inputs: task_id, project_id, report_id?, section_id?, 用户参数)
  → HTTP节点: GET /tasks/{task_id}/context            [读取授权上下文，校验通过才继续]
  → (条件分支: 上下文获取失败 → 结束节点输出错误，不回写)
  → 知识检索节点: 304号可研大纲知识库 / 政策标准库      [按各工作流差异表选库]
  → LLM节点: 按 §四 差异表的角色提示词生成/整理         [输出 JSON 结构化]
  → (计算型 WF-07/08/09) HTTP节点: POST /calculations/<engine>   [计算只走工具，禁止 LLM 生成数字]
  → HTTP节点: POST /sections/{section_id}/content      [内容型：回写章节草稿]
  → 结束节点: 输出 {status, summary, unconfirmed_items[]}
```

统一要求：
1. **任务上下文先行**：所有 HTTP 节点前必须先取 task context；401/403/404 时工作流直接失败输出（不重试、不回写）；
2. **AI 不造数字**：一切金额/费率/能耗/IRR/回收期数值必须来自 `/calculations/*` 响应或项目事实，LLM 只做组织与解释；无来源的数据在输出中列 `unconfirmed_items`；
3. **引用不造假**：source_reference 只填真实存在的来源（fact ref_id / 文件 id / 计算记录 id / 知识库文档名），取不到就留空数组，不编造；
4. **幂等**：同一 task_id 重复触发时，先 GET 报告上下文检查章节是否已是"AI初稿完成"（本任务产出），是则直接结束输出"已完成"，避免重复落版本；
5. **失败语义**：HTTP 回写非 2xx → 工作流失败输出 error 信息（业务系统调度器按 TASK-001 重试策略处理）。

## 四、各工作流差异表

| 编号 | 名称 | 知识库 | 主要输入(inputs) | LLM 职责 | 工具/回写 |
|---|---|---|---|---|---|
| WF-04 | 项目背景分析 | 304大纲+304号政策库 | task_id, project_id, section_id | 依项目事实与资料整理背景/必要性分析，区分【已有事实】【外部资料】【AI分析】三类标记 | 回写 section_id 草稿 |
| WF-05 | 建设条件分析 | 304大纲 | task_id, project_id, section_id | 建设地点/自然/交通/基础设施/施工/配套/约束条件整理；数据优先用项目正式资料 | 回写 section_id 草稿 |
| WF-06 | 市场分析 | 304大纲（外部市场数据仅 LLM 常识+标注待确认） | task_id, project_id, section_id | 市场需求/供给/竞争/趋势整理；**市场规模、增长率等统计数据禁止编造**，缺数据列入 unconfirmed_items | 回写 section_id 草稿 |
| WF-07 | 投资估算辅助 | 304大纲+河北2018定额库+GB/T2589 | task_id, project_id, section_id?, engineering_total 等参数 | 组织参数→调计算→解释费用构成与取整调节 | POST calculations/investment；结果以 calculation_record_id 落 source_reference；需要落章节时回写 |
| WF-08 | 财务分析辅助 | 304大纲 | task_id, project_id, section_id?, cash_flows 等参数 | 组织现金流→调计算→解释 NPV/IRR（无解时如实转述）/回收期 | POST calculations/finance；未经确认参数标"待确认"，不自动作正式测算依据 |
| WF-09 | 能耗分析辅助 | 304大纲+GB/T2589 | task_id, project_id, section_id?, rows 能耗行数据 | 识别用能设备/能源种类→组织 rows→调计算→解释 tce 构成；**单位校验**（折标系数口径以记录返回为准） | POST calculations/energy |
| WF-11 | 报告章节编制 | 304大纲+304号政策库 | task_id, project_id, report_id, section_id | 按 AGENT-001 §5.11 九步：读报告上下文该章节要求→检索资料/政策/事实/专业结果→建结构→生成初稿→检查引用与章节关联 | GET reports/{id}/context + 回写 section_id 草稿 |
| WF-12 | 报告质量审查 | 304大纲 | task_id, project_id, report_id | 按 AGENT-001 §5.12 十项检查：读全部章节草稿→问题清单（等级/所在章节/修改建议/待人工确认） | 只读 GET reports/{id}/context + GET consistency；**问题清单输出到任务结果，不直接改章节** |

（WF-13 内容见 AGENT-001 §5；若首期联调排期在报告链路后，按同模板扩展。）

## 五、inputs 与任务创建对应关系

业务系统创建 AI 任务时（`POST /api/ai/tasks`，阶段1 已有）：
- `task_type` = WF-04/05/06/07/08/09/11/12（与 workflow_code 一致）；
- `input_payload` JSON 携带 `project_id`、`report_id`、`section_id` 及各工作流参数——调度器原样传给 Dify inputs；
- 章节-任务绑定：WF-11 类任务由创建者在报告页发起（后续 UI 迭代），服务端把 `section_id` 写入任务 input_payload；AI 回写成功后章节 `assigned_task_id` 自动绑定。

## 六、联调验收清单（每个工作流建完后逐项核对）

1. GET task context 返回 200 且授权范围含本项目（403 场景：跨项目 task_id 拒绝）；
2. WF-11：创建任务→调度触发→章节状态变"AI初稿完成"→版本 +1→source_reference 非编造；
3. 非"AI初稿完成"重复触发不落重复版本（幂等第 4 条）；
4. WF-07/08/09：计算值与业务系统页面对拍一致（12 组基线样本任选 3 组）；
5. 人工审核退回后重新触发：章节先人工转"编制中"再触发（或按两步流转语义）；
6. 令牌不落日志：Dify 运行日志/LLM 提示词中不出现 Bearer 值（红线 §5.3）；
7. 失败注入：业务系统 5xx 时工作流失败输出且任务进入重试（TASK-001）。

## 七、实施记录（V0.2）

- **自动构建**：8 个工作流由 `客户系统/scripts/build_stage5_dify_workflows.py` 经控制台 API 创建、写草稿、发布、创建 API Key 并合并写入本地 `.env` 的 `DIFY_WORKFLOW_API_KEYS`；未手工建图。可重跑更新（幂等复用同名应用）。
- **workflow_code 命名**：`wf-04-project-background`、`wf-05-construction-conditions`、`wf-06-market-analysis`、`wf-07-investment-assist`、`wf-08-finance-assist`、`wf-09-energy-assist`、`wf-11-report-section-drafting`、`wf-12-report-quality-review`。任务创建时 `workflow_code`/`task_type` 须与之一致（调度器按 `DIFY_WORKFLOW_API_KEYS` 路由）。
- **应用环境变量**：每应用两个——`biz_base_url`（string，业务系统基址）与 `ai_service_token`（secret）。biz_base_url 当前为开发机 `http://192.168.1.140:5005`，生产部署后须改为业务系统实际地址。
- **服务器 SSRF**：Dify 服务器 `docker/.env` 已加 `SSRF_PROXY_ALLOW_PRIVATE_IPS=192.168.1.0/24`（工作流访问局域网业务系统必需），2026-12-16 已重启生效。
- **Mock 联调**：`客户系统/scripts/mock_service_api.py` 复刻服务级 API 契约（含 Bearer 校验、幂等与非草稿态拒绝），用于无授权文件环境下的端到端验证。
- **联调结果**：见 `docs/05-测试与验收/20261216-阶段5-Dify工作流自动构建与Mock联调记录.md`；8/8 工作流端到端 succeeded，幂等跳过、非草稿态拒绝、失败语义均已实测；计算数值对拍（§6 第4条）待真实业务系统部署后执行。

## 八、登记

- 本规格已实施并按 AGENTS.md 规则 5 记录到 `docs/05-测试与验收/`；
- 真实数据正式验收通过后回填 `docs/README.md` 阶段5状态并把各 WF 标记"真实数据已验收"。

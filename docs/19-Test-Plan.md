# 19. 测试计划（Test Plan）

## 1. 测试金字塔

```
        ┌────────────┐
        │  E2E (3 场景) │  ~5 用例
        ├──────────────┤
        │ 集成/API/契约  │  ~60 用例
        ├────────────────┤
        │   单元测试       │ 引擎层为主，覆盖率 ≥80%
        └────────────────┘
```

## 2. 单元测试

| 范围 | 重点用例 |
|---|---|
| engines/validation | 13 规则正反例（目录见 05 章 §3）；编码嗅探（UTF-8/GBK/GB18030/BOM）；阻塞/警告分级 |
| engines/preprocessing | 每步骤边界（全缺失列/单值列/未知类别/无穷值）；derive 沙箱拒绝 `__import__`；泄漏断言（scaler 均值仅来自 train fold）；同 config 双跑逐位相等 |
| engines/task_detection | 4 任务类型 × 词典内列名；歧义列（time 无 event）；失败回退 |
| engines/modeling | 适配器协议符合性（hypothesis 契约）；统一 metrics 与官方库对拍（C-index vs sksurv、AUC vs sklearn，±1e-6） |
| engines/comparison | 排名规则（构造指标断言顺序）；推荐理由快照测试（不虚构数值） |
| engines/ground_truth（updateplan §87，P1-15） | Dataset I 已知真实效应量模拟：OR/HR/β 收敛到真值且 95%CI 覆盖；与参考实现 statsmodels/lifelines 对拍相对误差 <1%；AUC 手算对拍（0.75/1.0/0.5）、校准斜率收敛到已知真值 0.5；§86 Dataset A–J 骨架性质冒烟（不平衡率/重复数/泄漏列/EPV） |
| engines/reporting/statistical_reviewer（updateplan §51，P2-02） | 七维度规则正反例：EPV<10→Major、RV401 重复→Major、筛选未校正→Major、红旗→Major；小样本/高缺失/单模型/少折→Minor；外部验证恒问、缺失机制/时序 CV/诊断缺失→条件问题；空 payload 不崩；双跑逐位相等 |
| engines/reporting/ml_reviewer（updateplan §52，P2-03） | 六维度规则正反例：泄漏 blocker→Major/warning→Minor、折间变异系数>0.10→Minor、验证配置缺失→Major、HL p<0.05/校准斜率偏离→Minor、不均衡→Minor/极端→Major、单特征主导→Minor+代理问题；空 payload 不崩；双跑逐位相等 |
| engines/manifest（updateplan §78，P3-05） | §78 契约字段齐全（dataset_hash/seed/validation/target/excluded_variables/model_parameters）；excluded_variables=drop_columns∪quickfix drop_column 排序去重；未传参模型 parameters={} 不编造；无 comparison/validation → None 缺省；双跑逐位相等 |
| engines/hypotheses（updateplan §81，P2-06） | 五类清单契约齐全 + Hypothesis-generating 横幅；禁用措辞（Novel Finding/首次发现等）不出现；条目 text/basis 非空且 basis 引用真实 r 值；亚组候选 2-6 水平分类列且排除结局语义列；无连续列时相关类清单为空不崩；最小 df 不崩；双跑逐位相等 |
| engines/evidence_binding（updateplan §55，P2-07） | 注册表条目值与 payload 完全一致（不编造）；None 值跳过；筛选行优先校正后 p；双跑逐位相等；bind_claim 精确值/容差内通过、值不符→value_mismatch、未知证据→evidence_not_found、图表证据引数值→no_numeric_value；validate_claims 正确分流 supported/blocked |
| engines/reporting | 模板渲染（缺章节「不适用」）；免责声明强制存在 |
| services | RBAC 过滤、存储抽象双实现一致性 |

工具：pytest + pytest-asyncio + hypothesis（属性测试用于解析器/DSL）。

## 3. 集成测试（testcontainers：PG + Redis + MinIO）

| ID | 场景 | 断言 |
|---|---|---|
| IT-01 | 上传→校验（好数据） | status=VALIDATED，报告无 blocker |
| IT-02 | 上传→校验（坏数据，缺结局列） | FAILED + RV101 阻塞 + 建议文本 |
| IT-03 | Quick Fix → 新版本 | 新版本存在，原文件 hash 未变 |
| IT-04 | 全链路生存分析 | chain+chord 完成，5 模型 SUCCESS，comparison 生成，状态 COMPLETED |
| IT-05 | 单模型故障注入（mock 抛异常/超时） | 该模型 FAILED 含 error，其余 SUCCESS，run 仍 COMPLETED |
| IT-06 | 取消运行 | revoke 生效，状态 CANCELED |
| IT-07 | worker kill -9 后 | janitor 标记 FAILED，可重试 |
| IT-08 | 报告生成 | PDF 存在且 >100KB，HTML 含全部章节锚点 |
| IT-09 | 越权访问 | 他人项目 run/dataset 全部 404/403 |
| IT-10 | 幂等 | 重复提交同 config 返回 409；重复 model_task 不产生重复行（UNIQUE） |

## 4. 契约与 API 测试

- **schemathesis**：基于 `/openapi.json` 模糊测试全部端点（CI 每夜跑）。
- 前端契约：comparison 响应字段同时被前端表格与报告模板消费——共享 JSON Schema 断言。

## 5. 金标准回归（Golden Dataset）

- 固定 3 份数据（合成生存/分类/回归 + 真实长表样本脱敏版）+ 固定 config。
- 真实数据来源：`D:\diseaseDB\mysql\{训练,测试,验证}集\样本集*\`（化验.csv 长表 + 诊断.csv，已预切分）。取训练集·样本集1 子集（≤1 万患者）经脱敏（患者ID 重哈希 + 日期统一偏移）后放入 `tests/fixtures/`，同时覆盖 reshape 长转宽路径；原始 6.2GB 数据**永不入库**，仅本地使用。
- CI 记录基线指标 JSON；科学栈依赖升级 PR 必须重跑并在阈值内（主指标差 < 1e-3）才允许合并。

## 6. 性能测试（locust + 计时脚本）

| 场景 | 指标 | 目标 |
|---|---|---|
| 10w 行 × 50 列全链路 | 端到端时长 | ≤ 10 min（4C8G） |
| 校验 | 时长 | ≤ 30s（**仅 `validate_dataset` 本身**；校验成功后异步派发的数据体检另计，见 `scripts/perf_benchmark.py`） |
| 数据体检 | 时长 | 参考值，不设门槛（异步任务，不阻塞用户） |
| PDF 生成 | 时长 | ≤ 60s |
| 上传 100MB | API 不阻塞 | p95 首响应 < 2s（异步） |
| 并发 10 用户各跑 1 分析 | 队列正常消化，无 OOM | worker RSS < 2GB |

> 2026-12-31 复核：压测脚本在 eager 模式下把数据体检同步计入了"校验"，使指标虚高（本机 27.8s 中约 22s 为数据体检）。已修正为分开计时。正式压测需在 Linux 容器内重跑（脚本依赖 `resource` 模块）。

## 7. 安全测试

- 上传：伪装扩展名/magic bytes、zip slip（不适用但检查路径穿越）、超大文件。
- 注入：derive 表达式沙箱、SQLAlchemy 参数化（审计 raw SQL 为零）。
- 越权：自动化 403/404 矩阵（用户×角色×资源）。
- 依赖：CI `pip-audit`；许可证 `pip-licenses`。

## 8. 前端测试

- 组件：Testing Library（QualityReportPanel 分级渲染、向导步骤流转、ReportsPage 列表/创建/失败原因 Tooltip、AnalysisWizardPage 单页确认模式的 payload 组装/回退/校验）。
- 国际化资源：中英文 key 层级一致、无空翻译、插值变量一致；图表标签覆盖两种语言；**静态键检查**——扫描源码所有字面量 `t("ns.key")` 断言存在于资源（回归：图包对话框曾显示原始键名 `figpkg.title`）。
- 语言偏好：`zh-TW → zh-CN`、`en-US → en`、未知语言回退中文；显式选择持久化，localStorage 不可用不崩溃；AntD/dayjs/HTML 元数据同步。
- 业务兼容：中英文界面提交的数据准备 value 完全一致；RV802 正则不变；旧门禁/泄漏中文控制流在 T9.4 前保持兼容。
- E2E（已落地，`frontend/e2e/`，`npm run test:e2e`，Chromium headless，6 用例 ≈2.5 min）：扁平 CSV 一键分析、真实布局 Excel 组间比较、预测报告（摘要四要素 + 性能表 + 内嵌图 ≥3 张且 ≥500px）、组间比较报告（Table 1/SMD/结局/亚组 + 内嵌图 ≥4 张）、图包下载（zip 文件名解析，PNG ≥1000px）、PDF 无 Pango 返回 400。**每条测试 `apiLogin` 注入 cookie**（后端 refresh 走 rotation，storageState 复用会失效）。CI 暂无后端，提交前本地必跑；双语路由 smoke 仍为手动项。

## 9. 覆盖率门槛

| 层 | 门槛 |
|---|---|
| engines/* | ≥ 85% |
| services/* | ≥ 80% |
| api/* | ≥ 70% |
| 整体后端 | ≥ 80%（CI 强制，低于则失败） |

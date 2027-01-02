# CDAP 发布验证清单（Release Checklist）

> 任何合并到 `main` 的改动必须走完本清单。每一项有**可执行的命令**和**通过标准**，
> 不是"看一眼觉得没问题"。本清单源自 2026-12 开发周期中反复出现的教训：
> 锁文件在 worker 崩溃后才加、中文字体乱码是用户看到截图才发现、Linux CI 的
> Arial 断言是推送后才红——**每一项都是验证环节缺失，不是运气**。

## 0. 核心原则

1. **本地能复现 CI**：任何 CI 会检查的东西，本地提交前必须能跑同一命令。
2. **测试断言真实行为**，不是实现细节（例：不断言"Arial 在字体链里"，断言"链里每个字体都存在 + 西文在先 + CJK 在链"）。
3. **每个 bug 修复必须附带会在修复前失败的测试**。
4. **平台差异是真实风险**：开发机 Windows，CI/生产 Linux。字体、路径分隔符、事件循环、locale 编码都要在两边验证。
5. **不手动验证的东西不算验证过**：截图要真的看，浏览器流程要真的点。

## 1. 开发阶段（写代码时）

| # | 检查 | 命令 | 通过标准 |
|---|---|---|---|
| D1 | 依赖变更后重新生成锁 | `cd backend && uv pip compile pyproject.toml --universal --generate-hashes --extra dev --output-file requirements.lock.txt`（prod/deepsurv 同理） | 锁文件 diff 只含预期包 |
| D2 | 新增引擎函数先写失败测试 | — | 测试在实现前红、实现后绿 |
| D3 | 新增 Celery 任务名显式指定 | `name="app.workers.xxx.task"` | 不依赖模块路径 |
| D4 | 新增 API 端点更新 schema + 契约文档 | — | `docs/14` 与 Pydantic 一致 |
| D5 | 任何用户可见文案双语 | `frontend/src/i18n/locales/{zh-CN,en}/*.json` | 两个文件键集合相同（`i18n/resources.test.ts` 守护） |

## 2. 本地验证阶段（提交前，全部必须通过）

### 2.1 静态检查
```bash
cd backend
ruff check app tests alembic          # All checks passed
ruff format --check app tests         # N files already formatted
mypy app                              # Success: no issues found
lint-imports                          # Contracts: 2 kept, 0 broken
# 锁文件同步（CI 会查）——注意必须输出到"新文件"，uv 对已存在的目标会复用旧 pin
uv pip compile pyproject.toml --universal --generate-hashes --extra dev --output-file /tmp/lock.txt
diff <(grep -v '^\s*#' requirements.lock.txt | sed 's/\r$//') <(grep -v '^\s*#' /tmp/lock.txt | sed 's/\r$//')
# 红了 = 某个传递依赖在 PyPI 发了新版（与你的改动无关，但 prod 镜像会装到不同版本，必须修）。
# 修复：先找出是哪个包，只升它——不要用 --upgrade（会带出无关升级，且 CI 的镜像可能还没同步新版本，反而再红）。
uv pip compile pyproject.toml --universal --generate-hashes --extra dev --output-file /tmp/lock.txt   # 先看 diff 里是哪个包
uv pip compile pyproject.toml --universal --generate-hashes --extra dev --upgrade-package <包名> --output-file requirements.lock.txt
uv pip compile pyproject.toml --universal --generate-hashes --upgrade-package <包名> --output-file requirements-prod.lock.txt
uv pip compile pyproject.toml --universal --generate-hashes --extra dev --extra deepsurv --upgrade-package <包名> --output-file requirements-deepsurv.lock.txt
git diff requirements*.lock.txt     # 应只有那一个包；然后本地 pip/uv 装新版跑一遍 §2.2
# 2026-12-31 wcwidth、01-01 attrs/pycparser、01-02 pillow/pydantic-settings：四天四次，都是传递依赖发版。
# 这是常态不是事故——每次推送前先跑一遍上面的 CI 式 diff，红了先修再推，省一轮 CI。
```

### 2.2 后端测试（含 DB）
```powershell
$env:TEST_DATABASE_URL='postgresql+psycopg://cdap:<pw>@localhost:5432/cdap_test'
$env:DATABASE_URL=$env:TEST_DATABASE_URL; $env:ENVIRONMENT='test'; $env:PYTHONUTF8='1'
# Windows 需要 SelectorEventLoop 插件（见 tests/README 或 pytest_win_loop）
coverage run -m pytest -p pytest_win_loop --ignore=tests/test_e2e_full_pipeline.py
coverage report                       # TOTAL ≥ 82%
```
**通过标准**：0 failed，覆盖率 ≥ 82%（含 workers/plugins）。

### 2.3 前端
```bash
cd frontend
npx tsc -b --noEmit                   # exit 0
npx vitest run                        # 0 failed（含 i18n 静态键检查、ReportsPage/Wizard 组件测试）
npm run build                         # ✓ built，无 error
```
`vite.config.ts` 的 vitest `exclude` 已排除 `e2e/**`——E2E 由 Playwright 跑，vitest 不收集。
新增页面时 `t("...")` 的键必须存在于 `src/i18n/locales/*/*.json`，否则 `resources.test.ts` 直接红。

### 2.4 浏览器端到端（Playwright）
启动全栈（API + worker + Vite + Postgres + Redis），在 `frontend/` 执行 `npm run test:e2e`（Playwright，
Chromium headless，约 2.5 min；6 条用例见 `frontend/e2e/`）。CI 无后端暂不跑，本地提交前必跑：
1. 登录 → 上传扁平 CSV → 一键分析（确认模式）→ 分类结果 → 图包下载
2. 上传真实布局 Excel（两级表头）→ 自动识别组间比较 → 确认 → 结果面板
3. 预测任务报告生成（HTML）→ 图表中文可读
4. 组间比较报告生成 → Table 1 / SMD / 结局表 / 亚组表齐全
5. PDF 格式请求在无 Pango 环境下返回 400 而非 500

**通过标准**：6/6 passed；每条链路到达预期页面/文件，报告内嵌图 ≥ 阈值（预测 ≥3 张、组间比较 ≥4 张，
图包 PNG ≥1000px），zip 内文件名可解析。

注意事项（都是踩过的坑）：
- **不要用 storageState 复用登录**：后端 refresh 走 token rotation，保存的 token 第一条测试用过后即失效。
  每条测试 `apiLogin(context)` 用 API 登录并注入 cookie；两个账号分摊 5 次/5 分钟的登录限流，`global-setup` 预清 `cdap:login:*`。
- Chromium 默认 locale 是 en-US，选择器按 zh-CN 写的 → 配置里固定 `locale: "zh-CN"`。
- antd Checkbox 原生 input 是 visually-hidden，`check()` 会超时 → 点 label 文本。
- 报告内嵌图由 `chart_png` 以 dpi=110 渲染（~660px），期刊级 300 dpi 由图包提供，断言阈值别混用。

### 2.5 平台差异专项（改了字体/路径/循环/编码时必查）
| 项 | Windows | Linux |
|---|---|---|
| 字体链 | Arial + Microsoft YaHei | Liberation Sans / DejaVu + Noto Sans CJK SC |
| 事件循环 | `WindowsSelectorEventLoopPolicy` | 默认 |
| 路径分隔符 | `key_from_uri` 规范化 | 原生 `/` |
| alembic.ini | ASCII 注释 | 同 |

## 3. 发布阶段

| # | 检查 | 通过标准 |
|---|---|---|
| R1 | 提交信息说明 **为什么** 和 **怎么验证的** | Conventional Commits |
| R2 | 推送后 CI 5/5 jobs 绿（lint/test/build/frontend/audit） | `gh run view <id>` |
| R3 | CI 红了**先修再推**，不 Force、不跳过 | — |
| R4 | 更新 `docs/` 相关章节（如新增端点/格式） | 文档与代码一致 |
| R5 | **M4 交付物复核**：对照 `deploy/`、`pyproject.toml`、`config.py` 逐项核实 `deployment-guide` / `user-manual` / `security-review` / `perf-report` 四份文档的每个具体断言（密钥名、端口、容器数、token 有效期、越权矩阵、计时口径） | 文档里的每个数字和键名都能在代码/配置里找到；**不得沿用上次结论** |
| R6 | 项目级 DoD（docs/00 §3）逐条给出证据或明确标注"无法验证" | 见 §3.1 |

### 3.1 v1.0 出口标准（docs/00 §3 项目级 DoD）——2027-01-01 核实

| # | DoD | 结论 | 证据 |
|---|---|---|---|
| 1 | 用 2 份真实测试数据走通全流程，产出合格报告 | **通过（2027-01-02）** | 真实数据 `Shanghai_0504_part1/2.xlsx`（97 万行 × 26 列，上海气温-高尿酸血症队列，2013–2021）：上传 87MB → 校验 305 s → 诊断 → 预测 → 6 张期刊图包全链路跑通。**首轮即暴露 6 个合成数据永远发现不了的缺陷**（见事故表 2027-01-02 各条），全部修复后在同一数据上复验。排除泄漏变量后 AUC 0.57–0.63 为真实水平，平台诚实报告并正确拒绝推荐"全预测阴性"的模型。注：原始 docs/00 提及的肿瘤 Excel 与 `D:\diseaseDB` 数据未使用；本次用的是用户另行提供的真实队列 |
| 2 | 核心模块覆盖率 ≥ 80%，集成测试覆盖主链路 | **通过** | 后端 1504 测试，TOTAL 85%（`fail_under = 82`，CI 强制）；E2E 6 条主链路 |
| 3 | 10 万行 × 50 列全链路 ≤ 10 分钟 | **通过（有保留）** | 2026-12-31 本机（Win/12 核）456.6s，门槛 600s；原 Linux/22 核 384s。**正式数字需在 Linux 容器重跑**（本机无 Docker，脚本依赖 `resource`）。压测脚本计时口径已修正 |
| 4 | 新增模型插件不改核心代码即可注册 | **通过** | 插件经 `[project.entry-points."cdap.models"]` 注册；`test_model_registry.py::test_dummy_plugin_registered_via_entry_points` 真实扫描 entry_points 验证 dummy 插件零改动注册 |

**结论：DoD 1/2/3/4 全部通过（2027-01-02）。技术层面具备 v1.0 条件；是否打标签取决于 §3.1 之外的事项（试点反馈、部署形态——用户已决定院内使用不放公网）。**

**已知待办（不阻塞发布，但下一轮应处理）**：① 自动体检对 UA 这类临床核心变量截尾 16k 行并持久化新版本，未经用户确认；② `AVG(℃)` 与 `Daily_AVG(℃)` 同名却相关 ≈0，无规则可检出；③ 模型排名只看 AUC，不考虑校准质量（测试 C 中 rf 校准斜率 0.065 却排第一）。

## 4. 回顾（每次发布后）

- 本轮有没有"手动才发现"的 bug？→ 它应该变成哪条自动化检查？
- 有没有 CI 红了才知道的差异？→ 加到 §2.5
- 有没有修了又坏的？→ 缺回归测试，补上

## 附：本清单的由来（真实事故记录）

| 事故 | 根因 | 现在的防线 |
|---|---|---|
| celery 5.7 发布后 worker 启动即崩 | 无锁文件 | §1 D1 + CI 锁同步检查 |
| 第一份真实 Excel 全链路失败 | 测试数据形状太理想 | `test_real_layout_smoke.py` |
| 中文标签乱码 | 硬编码 Linux 字体名 | `test_cjk_font_configured` 断言真实不变量 |
| Linux CI 断言 Arial 失败 | 测试断言实现细节 | 同上，改为断言"存在 + 西文在先" |
| 分组列被当结局得 AUC 0.945 | 无研究设计方向性检查 | `inspect_design_direction` + `test_design_direction.py` |
| GEE 从未参与公平排名 | 无插件契约测试 | `test_all_plugins_contract.py` |
| 报告 PDF 失败但 error 为空 | 无字段 | 迁移 0012 + `test_failed_report_persists_reason` |
| 图包对话框显示原始键名 `figpkg.title` | 键定义在 `comparison.figpkg.*`，代码用 `t("figpkg.*")` | `resources.test.ts` 静态扫描所有字面量 `t()` 键（又抓到 2 个缺失键） |
| 组间比较报告一张图都没有，文本照常 | `chart_png.chart_to_png` 不认识 4 种组间比较 kind，静默返回 None | 回退到 `chart_publication` 渲染器 + `TestGroupComparisonKindsFallback`；E2E 断言 `img.chart` 计数 |
| love_plot 永远不嵌入报告 | `_embed_images` 只处理 `data.charts` 列表，该图在独立键 `data.love_plot` | 同时处理单图键；E2E 阈值 ≥4 张 |
| 前端 `ReportItem` 缺 `error` 字段 | 后端加了字段前端类型没同步（契约漂移） | `tsc` 在组件测试构造 FAILED 记录时报错；FAILED 报告现在 Tooltip 显示原因 |
| 组间比较边界给出误导数值（单组 p=1.0、有序分类 OR=1.00、零方差 r=0.00） | scipy 对退化输入返回"合理"数值，引擎未识别无信息情形 | `TestEdgeCases` 10 个用例；`<2 组`/`无变异`/`非二分类` 三类守卫返回 n/a 或明确报错 |
| 推送后 CI lint 红，改动与依赖无关 | `wcwidth` 0.9.6→0.9.7 在 PyPI 发布，锁文件同步检查按设计拦截；本地重新生成到已有文件时 uv 复用旧 pin，看起来"没差异" | §2.1 写明用 `--upgrade` 重新生成三个锁文件并本地回归；锁文件头部记录各自的生成命令 |
| 部署手册照做会在 prod 启动失败 | 手册写于 Caddy/域名改造前：漏 `SETTINGS_ENCRYPTION_KEY`（prod 必填）、`REDIS_PASSWORD`、`PUBLIC_DOMAIN`/`STORAGE_DOMAIN`，入口 8080→80/443，容器 7→8+2 | 手册按 `deploy/` 真实文件重写；R5 要求每个键名/端口/容器数对配置核实 |
| 用户手册与产品矛盾 | 手册未随一键分析、组间比较、图包、期刊格式更新；仍写"默认全选模型""任务类型 3 种" | R4/R5：新增用户可见功能时同步 `user-manual.md`；按钮名以 `i18n/locales` 为准 |
| 安全审查结论未覆盖新端点 | T-FEAT 新增的图包/组间比较端点不在越权矩阵；token 有效期文档 2h、代码 15min | R5 复审逐端点核对；补 `test_cross_owner_403` / `test_viewer_cannot_bypass_owner_check` |
| 压测"校验 ≤30s"指标虚高 | eager 模式下 `validate_dataset` 末尾的 `auto_dataset_insight.delay()` 同步执行了整个数据体检 | 脚本 patch 掉异步派发，数据体检单独计时；docs/19 §6 注明口径 |
| **Excel 上传后所有数值列 dtype 为 object** | `parse_excel` 以 `header=None` 读入，表头是字符串、数据是数字，pandas 对混合列统一给 object；切掉表头后未重新推断 | 切表头后按列安全恢复 dtype（整列可解析才转）；`test_parser_restores_integer_dtype_for_excel` |
| **7 级温度编码被当连续变量，78388 行被截尾成 4.5/7.5** | Excel 里以文本存的整数编码（`'4'`）走 `infer_dtype` 字符串路径，该路径无整数分类检查 | 文本型、全整数、≤10 唯一值 → categorical；`test_text_stored_integer_codes_are_categorical` |
| **自动体检未经确认即修改 19.5% 的数据** | `_safe_auto_fixes` 对任何 RV501 warning 一律 winsorize，不区分列类型 | 截尾类动作要求 `column_profile` 判定为 continuous；拿不到类型时跳过（宁漏修不错修）。**仍待办**：对 UA 等连续核心变量也会截尾，应改为需确认 |
| **开尔文列与摄氏度列并存，平台无提示** | 无单位一致性规则 | RV805：同名仅差括号单位标注、min/max 均差 ≈273.15 → 温标混用警告；不预设哪边是开尔文 |
| **用 UA 预测高尿酸血症得 AUC 0.99，门禁零发现** | 所有泄漏规则依赖列名关键词（术后/出院/post…），UA 不命中；TARGET_PROXY 要求相关 ≥0.999999 | `SINGLE_FEATURE_DOMINANCE`：任一数值变量单变量 AUC ≥0.95 即 blocker，不依赖列名；尊重用户 `drop_columns` |
| **英文图包 6 个标题全是中文** | 引擎 `charts.py` 的标题与 `_KIND_TITLES` 不同，走了"自定义标题保留翻译"分支，而翻译表里没有"曲线对比" | 英文模式一律用权威表标题 |
| **混淆矩阵宽度不受期刊预设控制** | 硬编码 2.2 in/模型，中华系列下仍 112 mm | figsize 与 width_in 同按预设：0.5×单栏/模型，上限双栏 |

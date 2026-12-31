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
# 修复：三个锁文件都要 --upgrade 重新生成（命令见各文件第 2 行），然后本地装新锁跑一遍 §2.2。
uv pip compile pyproject.toml --universal --generate-hashes --extra dev --upgrade --output-file requirements.lock.txt
uv pip compile pyproject.toml --universal --generate-hashes --upgrade --output-file requirements-prod.lock.txt
uv pip compile pyproject.toml --universal --generate-hashes --extra dev --extra deepsurv --upgrade --output-file requirements-deepsurv.lock.txt
git diff requirements*.lock.txt     # 应只有变化的那个包，多出一堆就是 pyproject 被动过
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

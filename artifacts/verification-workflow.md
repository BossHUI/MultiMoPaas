# 开发与验收复现命令

使用仓库根目录的 Windows 环境运行下列命令。

### 开发错例归因与单变量实验

使用阶段 P0 保留的开发图、本地 OCR 快照和反馈记录。脚本对同一批快照比较金额规则，再单独对两张低可读性的开发票据做 CPU 缩放对照，记录原图哈希、模型版本、逐样本差异以及上传延迟和内存。

```powershell
$run = Join-Path .service-data/replays (Get-Date -Format 'yyyyMMdd-HHmmss')
& .\.conda-stage5\python.exe scripts/receipt_failure_experiments.py --output (Join-Path $run 'metrics') --local-output (Join-Path $run 'raw')
```

可用 `--only rules` 单独回放快照，或用 `--only scale` 单独测量缩放。 [归因、对照与性能结果](../artifacts/dev-failure-experiments/report.md)

## 阶段 3 · 质量与性能评测

在项目根目录运行。脚本会自行启动隔离的本地服务和临时数据库，导出逐样本结果、评测汇总及版本指纹。开发集用于调试，候选就绪后再做冻结对照。 [样例清单与标注](../samples/receipt-eval/README.md) · [基线与数据审计报告](../artifacts/phase3/report.md)

```powershell
$prefix = '.\.conda-stage5'
$runs = '.service-data/replays'
New-Item -ItemType Directory -Force $runs | Out-Null
conda run -p $prefix python -m unittest discover -s tests -v
conda run -p $prefix --no-capture-output python scripts/check_receipt_http.py --output "$runs/http"
conda run -p $prefix python scripts/evaluate_receipts.py --audit-only --output "$runs/audit"

Expand-Archive artifacts/phase3/baseline/service-source.zip "$runs/baseline-source"
conda run -p $prefix --no-capture-output python scripts/evaluate_receipts.py --split all --service-root "$runs/baseline-source" --rules-version receipt-rules-v1 --output "$runs/baseline"
```

### 金额错配专项验收

独立清单包含 10 张合成图，覆盖标签拆分、相邻税额、同值小计、跨行跨列金额和冲突总额。专项默认使用 `fragments-v2`，在同一份 OCR 响应上并排记录旧评分 `exact-v1` 和支持同一行多个片段的新评分。原有开发集、冻结集及阶段 4 门槛沿用旧评分。 [专项清单](../samples/receipt-eval/amount.json) · [审计与实测](../artifacts/amount-acceptance/report.md)

```powershell
$python = '.\.conda-stage5\python.exe'
$runs = '.service-data/replays'
& $python scripts/evaluate_receipts.py --split amount --audit-only --output "$runs/amount-audit"
& $python scripts/evaluate_receipts.py --split amount --rules-version receipt-rules-v1 --output "$runs/amount-v1"
& $python scripts/evaluate_receipts.py --split amount --rules-version receipt-rules-v2 --output "$runs/amount-v2"
```

### P0 · 真实票据冻结评测

真实票据评测集 `receipt-real-cord-splits-v2` 有 40 张开发图和 20 张冻结图，分别有 17 张、12 张具备含税合计金标。清单在运行基线前锁定。运行前先恢复本地原图和阶段 0 模型。

```powershell
& .\.conda-stage5\python.exe scripts/evaluate_receipts.py --dataset real-cord --cord-version v2 --split all --audit-only --output .service-data/real-receipt-expansion/audit
& .\.conda-stage5\python.exe scripts/evaluate_receipts.py --dataset real-cord --cord-version v2 --split all --rules-version receipt-rules-v1 --dual-score --output .service-data/real-receipt-expansion/baseline
```

双评分使用同一次 HTTP 运行的响应，分别输出字段和问答的值、证据、联合正确、各类拒答与税额错配。已有运行可用 `--rescore` 离线复算。在开发集调试候选规则，候选就绪后再用 `--split frozen` 验证。 [原图恢复与离线复算](../samples/receipt-eval/real-cord.md) · [40/20 扩容与结果](../artifacts/real-receipt-expansion/report.md)

### P0 · 实图规则发布演练

演练从固定的真实 OCR 基线和历史合成归档读取旧文档，先用开发集确认候选，再以冻结集完成双口径门禁和 HTTP 切换。需要本机保留第 3 步采集的原始 `.service-data/real-receipt-expansion/baseline/` 归档。策略核对归档哈希，重新识别产生的文档和请求记录需登记为新的归档版本。

```powershell
$run = Join-Path '.service-data/real-receipt-release' (Get-Date -Format 'yyyyMMdd-HHmmss')
$evidence = Join-Path $run 'evidence'
& .\.conda-stage5\python.exe scripts/release_real_receipts.py dev --output (Join-Path $run 'dev') --artifacts $evidence
if ($LASTEXITCODE -ne 0) { throw 'Development replay failed' }
& .\.conda-stage5\python.exe scripts/release_real_receipts.py rehearse --output (Join-Path $run 'rehearsal') --artifacts $evidence
```

演练在独立 SQLite 和发布指针中验证拦截、晋级与回滚。`decision.json` 保存判定和性能，`pairs.json` 保存逐样本对照，`http-rehearsal.json` 记录旧文档在不同服务版本下的 HTTP 响应。 [预登记门槛](../artifacts/real-receipt-release/preflight.md) · [实测结果](../artifacts/real-receipt-release/report.md)

## 阶段 4 · 规则门禁与回滚

基线版本为 `receipt-rules-v1`。候选 `receipt-rules-v2` 增加了对 `TOTAL AMOUNT` 整行及同一行相邻片段的处理。先在开发集验证，再用与基线相同的完整清单和负载检查质量与性能。 [晋级门槛](../artifacts/phase3/phase4-gates.md) · [门禁及成对结果](../artifacts/phase4/release/decision.json)

```powershell
$prefix = '.\.conda-stage5'
$runs = '.service-data/replays'
conda run -p $prefix --no-capture-output python scripts/evaluate_receipts.py --split dev --rules-version receipt-rules-v2 --output "$runs/candidate-dev"
# 候选就绪后，使用与上节基线相同的全量负载。
conda run -p $prefix --no-capture-output python scripts/evaluate_receipts.py --split all --rules-version receipt-rules-v2 --output "$runs/candidate"
conda run -p $prefix python scripts/release_receipts.py check --baseline "$runs/baseline" --candidate "$runs/candidate" --output "$runs/decision.json"
```

将 `check` 改为 `promote` 可在通过门禁后更新活动规则。回滚命令恢复 `receipt-rules-v1`。切换后重启服务，通过字段或问答响应中的 `version` 验证，文档和 OCR 快照继续复用。可使用合成反馈数据库的副本重演失败拦截、晋级和回滚。 [HTTP 回滚证据](../artifacts/phase4/release/after-rollback.json)

```powershell
$prefix = '.\.conda-stage5'
$runs = '.service-data/replays'
New-Item -ItemType Directory -Force $runs | Out-Null
Copy-Item artifacts/phase4/feedback.sqlite3 "$runs/feedback.sqlite3"
conda run -p $prefix --no-capture-output python scripts/check_receipt_release.py --database "$runs/feedback.sqlite3" --state "$runs/release-state.json" --output "$runs/release"
conda run -p $prefix python scripts/release_receipts.py rollback --output "$runs/rollback.json"
```


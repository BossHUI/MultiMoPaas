# 三分钟演示手册

## 计时前准备

在 Windows 完成环境和模型安装。用两个 PowerShell 7 窗口进入项目根目录，准备浏览器。演示使用真实的阶段 2 API 和独立的演示数据库。 [安装命令](../../README.md#windows-安装与启动)

在窗口 A 设置数据库并根据阶段 4 的正式评测晋级候选。命令返回 0 后启动服务，在浏览器打开 [单据工作台](http://127.0.0.1:8000/demo/)。首次页面加载只读取健康状态、合成图与历史评测，首次点击上传才会加载 OCR 模型。

```powershell
$demoPrefix = '.\.conda-stage5'
$env:MULTIMOPAAS_DB = Join-Path $PWD '.service-data/stage5-demo.sqlite3'
conda run -p $demoPrefix python scripts/release_receipts.py promote --baseline artifacts/phase4/baseline --candidate artifacts/phase4/candidate --output artifacts/phase5/live-promote.json
.\scripts\serve_receipts.ps1 -Prefix $demoPrefix
```

在窗口 B 准备回滚命令。计时到回滚环节时再执行。

```powershell
conda run -p .\.conda-stage5 python scripts/release_receipts.py rollback --output artifacts/phase5/live-rollback.json
```

## 现场步骤

| 计时 | 操作与观察 |
| --- | --- |
| 0:00–0:40 | 保留预选的 `receipt-001.png`，点「上传并识别」。指给观众看 OCR 计数从 0 到 1，字段显示 `2026-12-10`、`DEMO-001` 和 `128.50`。 |
| 0:40–1:10 | 点击含税合计旁的证据，再点「提问」。页面返回 `128.50`，原图框选 `TOTAL: 128.50`，并显示置信度、坐标和请求 ID。OCR 计数仍为 1。 |
| 1:10–1:35 | 在「纠正对象」中选择「本次问答」，输入已核对的 `128.50` 并提交。指给观众看反馈 ID 和规则版本。现场使用正确值展示反馈关联，真实错例的更正见阶段 4 档案。 |
| 1:35–2:05 | 点击「查看评测结果」。展示整单 `17/22 → 19/22`、有答案问答 `33/38 → 35/38`，打开「门禁与逐样本结果」可核对这组历史结果。 |
| 2:05–3:00 | 窗口 A 用 Ctrl+C 停服务，窗口 B 执行回滚，再在窗口 A 执行相同的启动命令。保留原浏览器页，点击「重读字段」。核对文档 ID 相同、版本从 `receipt-rules-v2` 变为 `receipt-rules-v1`，新进程 OCR 计数为 0。 |

电脑性能影响首次加载时间。若初次上传耗时较长，可在等待时介绍预览及历史评测，然后继续同一页的提问与反馈。浏览器自动走查从打开页面到回滚后重读耗时约 38 秒，现场三分钟包含讲解时间。 [真实浏览器响应](browser/browser-results.json)

## 演示样例与证据

| 文件 | 用途 |
| --- | --- |
| [receipt-001.png](../../samples/ocr/receipt-001.png) | 页面默认样例。项目合成收据，所有值均虚构。可直接复现上传、字段、问答和反馈 |
| [dev-register-a.png](../../samples/receipt-eval/images/dev-register-a.png) | 阶段 4 开发错例。金额标签被拆成两段。基线返回缺失，候选返回 `172.40` |
| [阶段 4 反馈](../phase4/target-feedback.json) | 开发错例的实际 API 更正记录，包含目标请求 ID、版本和反馈 ID |
| [阶段 4 对照报告](../phase4/report.md) | 22 张合成样例的同轮结果、限制与版本 |
| [桌面演示截图](browser/demo-desktop.png) | 候选在线时的字段、问答证据、反馈和档案界面 |
| [移动布局截图](browser/demo-mobile.png) | 390 px 视口的初始布局 |

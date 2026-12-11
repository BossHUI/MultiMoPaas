# 真实票据独立验收与字段金标补充

2026-12-11 锁定并运行 9 张独立真实票据。含税合计字段和问答各从 **0/9 提升到 2/9**。采用逐角色定位的新版证据评分，两处改进均实现值和证据联合正确。两种历史评分仍为 **0/9**。本轮通过预登记的独立收益门槛，活动服务使用 `receipt-rules-v1`。 [预登记](preflight.md) · [成对结果](paired.json) · [冻结锁](../../samples/receipt-eval/real-independent-lock-v1.json)

## 独立验收

从固定版本的 CORD v2 验证分片选择 9 张照片，票面小计、税额及适用的服务费均与印刷合计一致。选图和标注基于票面及发布的文字坐标，先冻结原图、金标、规则参数和评分代码，再运行 CPU OCR。与原 60 张票据进行 540 对比较。原图组、已记录版式组、文件哈希及像素哈希均无重叠，dHash 最短距离为 8，复查阈值为 5。版式目视筛查和 dHash 是近重复筛查，版式相似性仍受这两种方法的覆盖范围限制。 [CORD v2](https://huggingface.co/datasets/naver-clova-ix/cord-v2) · [冻结清单](../../samples/receipt-eval/real-independent-v1.json) · [重叠审计](overlap-audit.json)

| 指标 | 字段提取 v3 → 候选 | 证据问答 v3 → 候选 |
| --- | --- | --- |
| 含税合计值正确 | 0/9 → 2/9 | 0/9 → 2/9 |
| 值和证据均正确 · `exact-v1` | 0/9 → 0/9 | 0/9 → 0/9 |
| 值和证据均正确 · `fragments-v2` | 0/9 → 0/9 | 0/9 → 0/9 |
| 值和证据均正确 · `receipt-amount-evidence-roles-v1` | 0/9 → 2/9 | 0/9 → 2/9 |
| 税额当作合计 | 0/9 → 0/9 | 0/9 → 0/9 |
| 超范围问题正确拒答 | — | 9/9 → 9/9 |

规则候选沿用 P1 开发时确定的逗号千位分组与最大横向间距 20 倍标签高度。综合候选同时应用两个已选参数。它从原位读出 `011` 的 `Total / 89.100` 和 `022` 的 `TOTAL / 308,000`。两个场景剩余 7 张正例均返回缺失。开发快照按新版评分回放时，字段和问答的联合计数为 2/17 → 5/17。这个数值来自开发快照，独立验收计数见上表。 [P1 开发对照](../dev-failure-experiments/report.md) · [逐图文本与坐标](paired.json)

新版评分将印刷标签和数字各自绑定到金标区域，规整标签和 IDR 千位符后对照原文。拆分证据必须包含两个不同 OCR 行引用，各自的区域 IoU 至少为 0.30。完整行同时检查金标文字角色、数值和整行位置。该协议适用于本轮同一印刷行中的标签与金额，另有真实跨行证据的设计项。 [评分实现](../../scripts/receipt_amount_evidence.py) · [错列错行用例](../../tests/test_receipt_amount_evidence.py)

真实运行使用 Windows x64、PaddlePaddle CPU 3.2.0、PaddleOCR 3.3.2 和 PP-OCRv5 mobile 固定权重，单并发、4 个 CPU 线程，图像尺寸范围为 576×864 至 1356×2315。首张图片含模型初始化，运行没有额外预热。9 次上传、9 次字段读取、18 次问答均成功，OCR 调用为 9 次。线上形态的基线通过 HTTP 运行，候选从相同 SQLite 快照回放业务规则。各图模型签名见成对结果，原始 HTTP 响应和快照保存在本机 `.service-data/real-independent/cord-validation-v1/`。本轮门槛用于小规模收益确认，活动版本指针、发布门槛仍由既有发布流程管理。 [模型签名和门槛](paired.json)

## 日期、编号与金额边界金标

| 任务 | 覆盖 | 标注原则 |
| --- | --- | --- |
| 真实日期 | 8 张 SROIE 原图 | 票面包含斜杠、短横线、点分隔和两位年份。按票面与上游日期标注核对，规范为 `YYYY-MM-DD` |
| 真实单据编号 | 同一组 8 张 SROIE 原图 | 有明确的收据或发票编号标签。编号作为字符串保存，包括前导零、短横线和斜杠 |
| 真实金额缺失 | 1 张 CORD 原图 | 印刷小计 74,000、税额 7,400 和现金支付 81,400。由于无明确印刷合计，字段与问答金标为 `missing` |
| 金额冲突 | 1 张受控衍生图 | 来自两张真实 CORD 原图，保留两份可由各自小计及税费核实的印刷合计 287,760 与 76,000。单张输入中无法确定所问票据，金标为 `conflict` |

共 10 张带金标图，涉及 11 张原图。冲突通过两个真实像素片段组合构造，保留原图 ID、裁切范围、贴图偏移及映射后的坐标。筛查中遇到的同名合计能按票面舍入行区分，原生冲突尚无可确认样本。补充金标与独立收益验收分开保存，审计比较了 759 对原图，原图标识、文件哈希、像素哈希及 dHash 阈值检查均无跨集合重叠。补充清单包含字段、问题、状态、原文与证据框。 [金标与衍生血缘](../../samples/receipt-eval/real-field-coverage-v1.json) · [SROIE 来源和许可](https://github.com/jsdnrs/ICDAR2019-SROIE/blob/main/DATASET.md)

## 复现

从已固定的 [CORD v2 验证分片](https://huggingface.co/datasets/naver-clova-ix/cord-v2/resolve/7f0115a4b758a71d6473b8d085751692da2fef98/data/validation-00000-of-00001-cc3c5779fe22e8ca.parquet) 和 [SROIE 测试分片](https://huggingface.co/datasets/jsdnrs/ICDAR2019-SROIE/resolve/bffe40c26759f3376ec2b3ae9031dbba54cd587c/data/test-00000-of-00001.parquet) 获取原始文件。生成脚本核验分片 SHA-256，并将原图保存至已忽略的本地目录。已有原图和已提交的冻结锁时直接从审计开始。

```powershell
$python = '.\.conda-stage5\python.exe'
$toolsDir = "$PWD\.service-data\real-receipts\cord-tools"
& $python -m pip install --target $toolsDir pyarrow==23.0.1
$env:PYTHONPATH = "$PWD\scripts;$toolsDir"
$cord = '.service-data/real-receipts/cord-v2/cord-v2-validation.parquet'
$sroie = '.service-data/real-receipts/sroie/test.parquet'
& $python scripts/prepare_real_independent.py $cord
& $python scripts/prepare_real_field_coverage.py $sroie $cord

$run = ".service-data/real-independent/replay-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
& $python scripts/receipt_real_independent.py --audit-only --output "$run/results"
& $python scripts/receipt_real_independent.py --output "$run/results" --local-output "$run/raw"
```

# 真实票据来源与复现

`receipt-real-cord-pool-v1` 和 `receipt-real-cord-pool-v2` 从 NAVER CLOVA 与 CORD 作者发布的 CORD v2 取样。原数据是印度尼西亚真实小票照片，项目复用其中的票面金额文字、类别、行组和词级四边形，并补充人工复核的版式、难度、金额干扰项与含税依据。源图和上游标注按 CC BY 4.0 归属原作者，这些清单用于标注、本地 OCR 和评测。 [CORD 数据集说明](https://github.com/clovaai/cord) · [CORD v2 数据卡](https://huggingface.co/datasets/naver-clova-ix/cord-v2) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

| 项目 | 记录 |
| --- | --- |
| 上游版本 | `7f0115a4b758a71d6473b8d085751692da2fef98`，上游 `test` 分片 |
| 分片 SHA-256 | `51c65f1788faff392abe2a0b55b023eb23e9be551c509138eaa3a832514224e7` |
| 本项目分组 | 原始样本池保持 `unassigned`。扩容评测归属记录在 [开发清单](real-cord-dev-v2.json) 和 [冻结清单](real-cord-frozen-v2.json) |
| 原图引用 | `.service-data/real-receipts/cord-v2/images/` 下的项目相对路径，目录已被 Git 忽略 |
| 清单与复核 | [版本清单](real-cord-pool.json) · [人工复核记录](real-cord-selection.json) · [实测报告](../../artifacts/real-receipt-intake/report.md) |

`source_row` 是固定分片中的从零起算行号，`upstream_image_id` 用于回查原图。`template_group` 来自人工版式对照，上游商家信息无法稳定确认时 `merchant_group` 为 `null`。本版仅纳入原图，记录文件 SHA-256、RGB 像素 SHA-256、64 位差异哈希和衍生字段 `parent_id`、`variant`。后续如使用低清或裁剪图，沿用父图的原图组和模板组，并为衍生图重算哈希与坐标。

`receipt_total` 是可从票面确认的合计行。`fields.total_including_tax` 另需票面的小计、税额和适用的服务费核对，`basis_evidence_ids` 指向这些依据。`unlabeled` 表示人工标签暂缺。`amount_candidates` 保留金额原文、类别、原图像素框和词级四边形，涵盖税额、小计、折扣、同值支付等干扰项。`bbox` 为 `[左, 上, 右, 下]`，候选行正文从保留的词拼接得到，卡支付行只保留金额。可解析金额以两位小数的 IDR 字符串保存，格式无法确认的候选仍保留原文与坐标。

## 本地核验

在项目根目录使用 [Windows 快速开始](../../README.md#windows-安装与启动) 创建的环境。已有原图时可离线核验，本命令使用现有 Pillow 依赖。

```powershell
& .\.conda-stage5\python.exe scripts/prepare_cord_receipts.py --audit artifacts/real-receipt-intake/verification.json
```

## 冻结清单和基线

`receipt-real-cord-splits-v1` 在运行基线前锁定成员和标注来源。第 8、16 行的同版式原图一起归入开发集，每组保留 3 张已核实含税合计的票据。版本锁按统一为 LF 的 UTF-8 文本计算 SHA-256，图像仍按原始字节和解码后的 RGB 像素核验。 [版本锁](real-cord-lock-v1.json) · [跨集审计](../../artifacts/real-receipt-freeze/overlap-audit.json)

在已恢复原图和现有 PaddleOCR 模型的项目根目录运行。

```powershell
& .\.conda-stage5\python.exe scripts/evaluate_receipts.py --dataset real-cord --split all --audit-only --output .service-data/real-receipt-freeze/audit
& .\.conda-stage5\python.exe scripts/evaluate_receipts.py --dataset real-cord --split all --rules-version receipt-rules-v1 --evidence-scoring exact-v1 --output .service-data/real-receipt-freeze/baseline
```

开发候选时用 `--split dev`，候选就绪后才用 `--split frozen`，分别指定新的输出目录。如果根据冻结错例改动候选，下一次独立验收应使用新的冻结样本。

实图运行目录置于 `.service-data`。`samples.jsonl` 包含 HTTP 响应及原始 OCR 快照，`summary.json` 含质量与耗时，`versions.json` 记录代码、模型、运行时、清单和评分版本。含税合计缺少人工确认的票据只计超范围拒答，日期和编号均无金标。 [基线报告](../../artifacts/real-receipt-freeze/report.md)

## 40/20 扩容和双口径复算

使用 `--cord-version v2` 选择 `receipt-real-cord-splits-v2`。运行前恢复全部 60 张原图。按本页底部的固定分片恢复命令执行，将最后一条导入命令加上 `--version v2`，并使用扩容目录保存审计。 [扩容池](real-cord-pool-v2.json) · [版本锁](real-cord-lock-v2.json) · [覆盖和实测](../../artifacts/real-receipt-expansion/report.md)

```powershell
$run = '.service-data/real-receipt-expansion/baseline'
& .\.conda-stage5\python.exe scripts/evaluate_receipts.py --dataset real-cord --cord-version v2 --split all --rules-version receipt-rules-v1 --dual-score --output $run
& .\.conda-stage5\python.exe scripts/evaluate_receipts.py --dataset real-cord --cord-version v2 --split all --rescore $run --output .service-data/real-receipt-expansion/rescored
& .\.conda-stage5\python.exe scripts/evaluate_receipts.py --split amount --rescore artifacts/amount-acceptance/rule-v2 --output .service-data/real-receipt-expansion/amount-rescored
```

`--dual-score` 在 HTTP 运行后生成 `dual-summary.json` 和 `dual-samples.jsonl`。`--rescore` 核对清单、样本与图像哈希后直接评分已有响应。逐样本双评分只含 ID、状态和判断结果，原始 OCR、票面全文和文档 UUID 留在本地运行目录。

## 从固定分片恢复原图和清单

初次复现需要联网下载约 234 MB 的 [固定分片](https://huggingface.co/datasets/naver-clova-ix/cord-v2/resolve/7f0115a4b758a71d6473b8d085751692da2fef98/data/test-00000-of-00001-9c204eb3f4e11791.parquet)。脚本校验分片 SHA-256，再按人工复核记录提取原图和金额证据。Parquet 读取工具只安装在本地缓存目录。

```powershell
$cache = '.service-data/real-receipts/cord-v2'
$shard = "$cache/cord-v2-test.parquet"
$reader = '.service-data/real-receipts/cord-tools'
New-Item -ItemType Directory -Force $cache | Out-Null
curl.exe --fail --location --retry 3 --output $shard 'https://huggingface.co/datasets/naver-clova-ix/cord-v2/resolve/7f0115a4b758a71d6473b8d085751692da2fef98/data/test-00000-of-00001-9c204eb3f4e11791.parquet'
& .\.conda-stage5\python.exe -m pip install --only-binary=:all: --no-deps --target $reader pyarrow==23.0.1
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = (Resolve-Path $reader).Path
    & .\.conda-stage5\python.exe scripts/prepare_cord_receipts.py --parquet $shard --audit artifacts/real-receipt-intake/verification.json
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
```

# 单据评测标注

`receipt-synthetic-v1` 的开发清单是 [dev.json](dev.json)，冻结验收清单是 [frozen.json](frozen.json)。标注取自合成图的渲染源和文字框。原始文档编号、日期与金额均为虚构。清单中的 `schema_version` 为 1，图像路径相对于项目根目录。

| 键 | 格式与含义 |
| --- | --- |
| `id`、`image`、`size`、`sha256` | 唯一编号、图像路径、`[宽, 高]` 及文件 SHA-256 |
| `source`、`difficulty`、`tags` | 来源、难度及场景标签 |
| `template_group`、`original_group` | 分别标记共同的渲染版式和共同的底稿。同一组全部进入同一集合 |
| `parent_id`、`variant` | 引用已保存的原图条目，记录原图、旋转或降分辨率 |
| `legacy_virtual_original` | 标明阶段 0 在内存中使用的底稿。阶段 0 的旋转或低清文件保留在开发集，底稿按生成器追溯 |
| `fields` | 三个固定字段，各有 `status` 与 `value` |
| `questions` | 原问题、预期 `status`、`answer` 和证据数组 |
| `evidence[]` | 渲染原文 `text` 与原图像素框 `bbox = [左, 上, 右, 下]`。冲突问题标出所有冲突候选 |

字段名为 `date`、`document_id`、`total_including_tax`。字段状态为 `ok`、`missing` 或 `conflict`，问答另外支持 `unsupported`。成功的值或答案是字符串。日期为 ISO 日期，编号保留前导零，金额保留两位小数。其他状态的值或答案为 `null`。无证据的问题用空数组。

审计核验所有清单文件哈希和尺寸，并检查跨集合的原图组、模板组、文件 SHA-256、RGB 解码像素 SHA-256 与 64 位差异哈希。差异哈希以 9 × 8 灰度图的相邻像素亮度差生成，跨集合汉明距离 ≤ 5 的图对触发人工复核。已记录父图的衍生图必须和父图在同一原图组、模板组及集合。感知哈希是一项辅助检查，合成图的原图和模板关系以渲染出处为准。

清单和已生成 PNG 随项目保存。需要复核合成过程时，在具备 Windows Arial、Consolas、Times New Roman 和 Calibri 字体的阶段 0 环境运行 [make_receipt_eval_samples.py](../../scripts/make_receipt_eval_samples.py)。重新生成冻结图片会覆盖清单和图像。阶段 4 复评使用这里已有的冻结文件及其 SHA-256。

## 金额错配独立验收集

`receipt-amount-holdout-v1` 使用 4 种新增模板、9 个原图组、10 张项目合成 PNG。场景包括金额标签拆分、相邻税额、同值小计、跨行跨列、只有税额、冲突总额和低分辨率。拆分标签的金标仍是一条完整原文和一个原图区域，衍生图的区域与像素一起缩放。使用 `--split amount` 时，脚本将它与原开发集、冻结集分别审计。 [清单](amount.json) · [生成脚本](../../scripts/make_amount_acceptance.py) · [验收报告](../../artifacts/amount-acceptance/report.md)

历史评测默认用 `exact-v1`，要求字面归一后相同的引用逐一匹配。金额验收默认用 `fragments-v2`。该口径接受同一金标区域内相邻且同一行的 1–3 个原始 OCR 片段。组合文本必须与完整金标一致，每个拆分片段至少一半的框面积位于金标内，片段矩形的并集与金标的 IoU 至少为 0.30。每个返回片段只能使用一次，未使用的多余引用会使该问题的证据得分失败。使用新口径时还会对同一响应保留旧分，并汇总有答案题中答案和证据同时正确的数量。

## 授权真实票据样本池

`receipt-real-cord-pool-v1` 收录 10 张 CORD v2 真实票据，其中 6 张已确认含税合计。样本池采用本地原图引用，记录金额干扰项、词级证据和复核依据。 [来源、授权与复现](real-cord.md) · [样本池](real-cord-pool.json) · [完整性核验](../../artifacts/real-receipt-intake/verification.json)

`receipt-real-cord-splits-v1` 固定开发集 6 张、冻结集 4 张。评测时核验成员、来源清单和原图，再检查跨集重叠。 [开发清单](real-cord-dev-v1.json) · [冻结清单](real-cord-frozen-v1.json) · [版本锁](real-cord-lock-v1.json) · [报告](../../artifacts/real-receipt-freeze/report.md)

`receipt-real-cord-splits-v2` 扩容至开发集 40 张、冻结集 20 张。原试点的 10 张图都纳入开发集，20 张冻结图均为本次新增。 [选图与标注](real-cord-selection-v2.json) · [开发清单](real-cord-dev-v2.json) · [冻结清单](real-cord-frozen-v2.json) · [版本锁](real-cord-lock-v2.json) · [报告](../../artifacts/real-receipt-expansion/report.md)

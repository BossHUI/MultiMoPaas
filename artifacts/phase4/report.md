# 阶段 4 坏例修复与发布演练

2026-12-10 在 Windows 本机完成一项规则修复。候选 `receipt-rules-v2` 通过阶段 3 的质量与性能门槛。发布演练先拦截无改善版本，再晋级候选，最终将活动规则切回 `receipt-rules-v1`。HTTP 回放确认了切换和回滚。 [门禁与逐样本成对差异](release/decision.json) · [回放响应](release/rehearsal.json)

## 反馈与单项改动

- 开发样例 `dev-register-a` 的字段接口原本返回 `missing`。OCR 识别到了同一行的 `TOTAL` 与 `AMOUNT:172.40` 两片段。实际通过 `POST /v1/feedback` 提交更正 `172.40`，反馈 ID 为 `638944be-1528-46b8-aa34-22bbc3c5476a`，目标字段请求为 `17ccecec-fa80-4af3-ba44-31f3deb24e8d`。 [反馈关联与原响应](target-feedback.json) · [SQLite 反馈记录](feedback.sqlite3)
- 候选为含税合计增加 `TOTAL AMOUNT` 规则。整行识别时使用现有金额解析器。标签拆分时只检查 `TOTAL` 同行相邻的右侧片段，要求它以 `AMOUNT` 开头，再保留两条原始 OCR 证据。开发测试验证了远列、异行和相邻 `TAX` 的排除，以及同名不同金额仍返回冲突。日期、编号和问答意图沿用原规则。两版的 22 份 OCR 行快照完全一致。 [规则实现](../../multimopaas/receipt.py) · [开发验证](candidate-ready.json)
- 先用 14 张开发图确认目标值和问答，再运行全量成对对照。冻结图 `frozen-invoice-a` 的独立版式提供了整行 `TOTAL AMOUNT: 327.15`，字段与问答均由缺失变为 `327.15`，证据命中。拆分型改善只在上述开发图得到验证。阶段 3 的证据评分要求预测片段与标注一一对应，因此该开发图的两段原始证据仍记为未命中，评分口径保持一致。 [候选开发结果](candidate-dev/summary.md) · [冻结对照](release/decision.json)

## 成对质量与问答回归

同一版清单 `receipt-synthetic-v1`，开发 14 张，冻结 8 张。按样例 ID 与图片哈希配对。整单和问答各改善 2 张，其中开发与冻结各 1 张。应有证据改善 1 张冻结图。字段、整单、答案及拒答、应有证据均为 **0 个新增失败样本**。

| 指标 | 基线全量 | 候选全量 | 基线冻结 | 候选冻结 |
| --- | ---: | ---: | ---: | ---: |
| 字段精确匹配 | 60/66 | 62/66 | 20/24 | 21/24 |
| 含税合计 | 17/22 | 19/22 | 5/8 | 6/8 |
| 整单通过 | 17/22 | 19/22 | 5/8 | 6/8 |
| 有答案正确 | 33/38 | 35/38 | 11/14 | 12/14 |
| 无唯一答案拒答 | 18/18 | 18/18 | 10/10 | 10/10 |
| 应有证据正确 | 34/40 | 35/40 | 12/15 | 13/15 |

结果来自 4 种合成模板。冻结集支持一次独立版式的改善确认，实际票据和更多拆分标签样式仍待验证。 [基线逐样本结果](baseline/samples.jsonl) · [候选逐样本结果](candidate/samples.jsonl)

## 同轮性能与版本

两版分别新启服务并按阶段 3 的 `receipt-http-single-v1` 运行全部 22 张图。Windows 11 x64，Intel Core i7-14700HX，PaddlePaddle CPU 3.2.0、PaddleOCR 3.3.2、PaddleX 3.3.10，4 个 CPU 线程、并发 1、MKL-DNN 关闭。输入 180 × 90 至 820 × 460 PNG，首轮上传与额外预热按阶段 3 固定图执行。比较值取自本轮重跑的基线。

| 测量项 | 基线 | 候选 | 本轮门槛 |
| --- | ---: | ---: | ---: |
| 预热后上传 P95 | 8,016.81 ms | 7,861.10 ms | ≤ 9,620.17 ms |
| 字段读取 P95 | 24.98 ms | 28.26 ms | ≤ 74.98 ms |
| 问答读取 P95 | 26.89 ms | 25.16 ms | ≤ 76.89 ms |
| 服务峰值 RSS | 496.75 MiB | 503.11 MiB | ≤ 624.75 MiB |
| HTTP 错误与跳过 | 0 | 0 | 0 |

单次冷启动、含初始化的首次上传、P50 和串行吞吐见两版汇总。测量适用于本机串行负载。两版的 OCR 指纹、权重、预处理、Python 与依赖版本一致，源码及规则版本分别归档。 [基线汇总](baseline/summary.md) · [候选汇总](candidate/summary.md) · [基线版本](baseline/versions.json) · [候选版本](candidate/versions.json) · [阶段 3 门槛](../phase3/phase4-gates.md)

## 晋级、拦截与回滚

| 演练 | 结果 |
| --- | --- |
| 失败拦截 | 用同轮真实基线作为无改善的对照晋级请求。目标错例没有修复，版本和候选源码也不满足条件。命令返回 1，活动版本保持 `receipt-rules-v1` |
| 候选晋级 | 12 项门禁通过。重启后，用同一文档 ID 在字段和问答接口收到 HTTP 200，两接口均返回 `receipt-rules-v2` 与 `172.40` |
| 切回基线 | 回滚写入 `receipt-rules-v1`，重启后同一文档两接口均收到 HTTP 200，版本恢复为 `receipt-rules-v1`，该错例返回原来的 `missing` |

两个版本都读取已保存的同一 OCR 快照，回放进程的预测计数均为 0。当前默认活动规则为 `receipt-rules-v1`。 [拦截记录](release/negative-control.json) · [晋级 HTTP 响应](release/active-candidate.json) · [回滚 HTTP 响应](release/after-rollback.json) · [复现命令](../verification-workflow.md#阶段-4--规则门禁与回滚)

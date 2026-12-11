# MultiMoPaaS 从零实施计划

## 项目目标与边界

用一台普通 Windows 电脑，从零实现一个可复现的文档多模态中台。输入是一张中文单据图片，两个业务场景共享同一份 OCR 结果。

- **字段提取**。返回单据日期、单据编号和含税合计，附识别原文及其位置。缺失或冲突时返回空值和原因。
- **单据图片问答**。回答与单据字段有关的自然语言问题，返回答案和证据。单据上没有答案、问题超出支持范围或证据冲突时，明确表示无法回答。
- **中台能力**。共享 OCR、文档 ID、请求追踪、反馈、版本和评测。完成一次从错误反馈到改进、评测、发布和回滚的闭环。

本计划按无 GPU 的首期执行。AGENTS.md 中的云侧九周计划、RK3588 和多卡实验保留为后续方向。首期使用 PaddleOCR CPU 版、FastAPI、SQLite、`unittest` 和本地演示页。文档中的“提示词”用于指导 Codex 等编码助手。运行时问答使用意图匹配和证据检索，识别在本地 CPU 上执行。

**排期估算**。已有 Python 基础时，按 4–6 周课余时间安排。先按验收条件推进，再调整日期。

| 阶段 | 建议安排 | 状态 | 关键产出 |
| --- | --- | --- | --- |
| 0. 环境与真机验证 | 第 1 周前半 | 已完成 | [一次真实 CPU OCR、依赖版本、冒烟样例](README.md) |
| 1. 本地端到端原型 | 第 1 周后半至第 2 周 | 已验收 | [一张图同时完成提取与问答](README.md#命令行使用) |
| 2. 共用 API 与存储 | 第 2–3 周 | 已验收 | [可运行服务、请求追踪、SQLite 持久化](README.md#http-api) |
| 3. 独立评测与基线 | 第 3–4 周 | 已验收（合成小样本） | [清单、重叠审计、真实基线和门槛](artifacts/phase3/report.md) |
| 4. 错例闭环与回滚 | 第 4–5 周 | 已验收（合成小样本） | [反馈、成对验证、晋级与回滚演练](artifacts/phase4/report.md) |
| 5. 演示与交付 | 第 5–6 周 | 已验收（Windows 本机） | [演示页、三分钟手册、干净环境验证](artifacts/phase5/report.md) |

## 使用方法

每次把一个阶段的提示词发给同一项目下的 Codex。上一阶段有产物时，附上文件路径和实际验收结果。每完成一阶段，把上表状态改为已验收或阻塞，并记录验证命令、输出文件和失败原因。测试替身可用于单元测试，真实 OCR 验收必须用实际 CPU 后端。

将下面这段放在阶段提示词前面，可与每阶段提示词一起粘贴。

    阅读当前目录的 AGENTS.md 和 PLAN.md。以 PLAN.md 的无 GPU 首期范围为准。
    只实施我指定的阶段。先检查现有目录、代码和上阶段证据，再直接实现并运行可用的验证。
    所有新增交付物保存在当前项目目录。复用已有结构，保留现有方案文档。
    使用真实运行输出来判断验收。若依赖、网络或数据阻塞，记录执行命令、错误和影响，
    继续完成独立工作。最后列出改动、验证命令、实际结果和未完成项。

## 阶段 0｜环境与真实 CPU OCR

**目标**。验证本机能跑真实 OCR，固定一套依赖环境与样例格式。

**任务**

1. [x] 检查 Windows 架构、内存和已安装 Python。编写计划时当前终端为 Python 3.14.7。建立独立虚拟环境，优先验证 Python 3.12 64 位与所选 PaddlePaddle CPU、PaddleOCR 版本的兼容组合。 [主机记录](artifacts/phase0/host.txt)
2. [x] 按官方 CPU 安装说明配置环境。记录 Python、依赖、OCR 模型、CPU 架构和启动命令。权重首次下载所需网络单独记录。 [依赖配置](artifacts/phase0/requirements-win64.txt) · [模型校验](artifacts/phase0/model-verify.log)
3. [x] 准备 10 张合成单据，覆盖清晰、旋转或低清、缺字段几类，并记录来源和预期字段。 [样例清单](samples/ocr/manifest.json)
4. [x] 写最小冒烟脚本，输出文字、坐标和置信度，并记录首次与预热后的执行时间。 [冒烟脚本](scripts/ocr_smoke.py) · [CPU 实测](artifacts/phase0/receipt-001.json)

**给大模型的提示词**

    执行阶段 0。检查当前 Windows 和已安装的 Python。根据官方文档验证兼容的
    Python、PaddlePaddle CPU 与 PaddleOCR 版本，使用项目虚拟环境。
    创建最小依赖配置和 OCR 冒烟脚本，选择一张公开、合成或已授权的图片，
    实际用 CPU 跑出文本、坐标和耗时。将可复现命令、依赖与模型版本写入 README。
    若安装受阻，保留真实错误并注明需要的环境条件，不用模拟输出来通过验收。

**验收**

- [x] 干净虚拟环境能按文档安装依赖。
- [x] 至少一张图片有真实识别 JSON，含文本及坐标。
- [x] README 记录实际使用的 Python 和模型版本，样例来源可查。
- [x] 证据保存在 [阶段 0 产物目录](artifacts/phase0/)。

## 阶段 1｜做出最小端到端原型

**目标**。一张单据只识别一次，两个场景都能使用同一份 OCR 结果。

**任务**

1. [x] 定义内部 OCR 结果结构，保留文字、位置、置信度、模型标识。实现真实 OCR 适配器，用固定 OCR 样例测试业务逻辑。 [OCR 快照](multimopaas/ocr.py)
2. [x] 实现日期、编号和含税合计提取。保留前导零，金额用十进制字符串，日期用 ISO 格式，原始证据保留原样。 [业务实现](multimopaas/receipt.py)
3. [x] 实现少量问题意图与同义表达。对不支持的问题、缺少证据或有冲突的结果返回明确状态。 [业务测试](tests/test_receipt.py)
4. [x] 提供单条本地命令，同时输出字段和一个问答结果。用测试覆盖缺字段、同名金额冲突、无答案。 [命令](README.md#命令行使用) · [实测输出](artifacts/phase1/receipt-001.json)

**给大模型的提示词**

    执行阶段 1。复用阶段 0 已验证的 OCR 方案。从单张图片一次识别开始，
    分别实现字段提取和证据式问答，保持业务逻辑与 OCR 后端分开。
    提供一个能输出两类结果的本地命令。测试金额与税额容易混淆、日期格式、
    编号前导零、缺失和拒答等情况。实际用一张图片验证两个场景共享同一 OCR 结果。

**验收**

- [x] 同一次演示中，实际 OCR 后端只调用一次，提取与问答都有输出。
- [x] 检查已有证据、缺失证据和相互冲突证据三种情况。
- [x] 对三个字段至少各有一个成功样例，输出可直接读取为 JSON。
- [x] 保存调用命令、测试结果和合成单据演示输出。

## 阶段 2｜搭建共用 API 与存储

**目标**。将原型变成可重启、可追踪的本地服务。

| API | 用途 | 最小返回内容 |
| --- | --- | --- |
| `GET /health` | 检查服务是否响应 | 服务状态 |
| `POST /v1/documents` | 上传单张图片并识别 | 文档 ID、请求 ID、OCR 版本 |
| `GET /v1/documents/{id}/fields` | 提取字段 | 字段状态、值、证据、版本 |
| `POST /v1/documents/{id}/questions` | 提交问题 | 回答状态、答案、证据、版本 |
| `POST /v1/feedback` | 提交字段或答案纠正 | 反馈 ID、关联文档和请求 ID |

**任务**

- [x] 用 SQLite 保存 OCR 快照、请求关联和反馈。模型初始化在进程内复用，后续读同一文档时使用已保存的 OCR 快照。验证图片实际格式、文件大小与解码后像素数。明确错误响应，日志保留可追踪元数据。首期服务绑定本机，演示使用脱敏图片。 [HTTP 实测](artifacts/phase2/http-results.json)

**给大模型的提示词**

    执行阶段 2。复用阶段 1 的两个业务模块，实现本计划列出的 FastAPI 接口和
    SQLite 持久化。上传后用文档 ID 复用 OCR 快照，两个业务接口无需重复识别。
    增加请求 ID、输入校验和错误响应。实际通过 HTTP 验证完整链路、非法图片、
    不存在的文档、OCR 失败和服务重启后的可访问性。在 README 写出调用命令。

**验收**

- [x] 通过 HTTP 依次完成上传、提取、问答和反馈。
- [x] 同一文档的两类业务请求均读取 SQLite，上传的 OCR 计数为 1，两次读取均为 0。
- [x] 无效、过大图片及不存在的文档有明确的 4xx 响应；OCR 失败有可追踪的错误响应。
- [x] 重启后能查询已有文档；字段和问答反馈均能关联到原请求与版本。

## 阶段 3｜建立独立评测与性能基线

**目标**。用固定样本、固定口径比较版本，建立可复现的质量和性能基线。

**任务**

1. [x] 建立样本清单，记录来源、文档组、难度、标准字段、问答与证据。阶段 3 先用 22 张合成图建立基线，P0 扩充至 40 张开发实图及 20 张冻结实图。覆盖、分子与分母一并报告。 [合成基线](artifacts/phase3/report.md) · [实图基线](artifacts/real-receipt-expansion/report.md)
2. [x] 按原图、同模板衍生图和近重复组切分。历史合成集覆盖清晰、低清或旋转、金额冲突、无答案。候选在开发组验证后才运行冻结评测。 [合成集隔离](artifacts/phase3/baseline/overlap-audit.json) · [实图隔离](artifacts/real-receipt-expansion/overlap-audit.json)
3. [x] 写独立评测命令，输出逐样本 JSON 或 CSV 和汇总 Markdown。字段准确率按规范化后精确匹配，整单通过率要求全部目标字段判定正确。问答分别统计有答案正确率、无答案拒答率、证据正确率。 [评测入口](scripts/evaluate_receipts.py)
4. [x] 性能按相同机器、输入、版本、线程数和并发比较。分开记录冷启动、首轮识别和预热后上传 P50/P95 延迟。独立记录字段及问答读取延迟、峰值 RSS 和错误数。提前写下阶段 4 的质量与性能门槛。 [性能结果](artifacts/phase3/baseline/summary.md) · [门槛](artifacts/phase3/phase4-gates.md)

**给大模型的提示词**

    执行阶段 3。建立样例标注格式、开发和冻结验收清单、评测脚本及性能测量方式。
    检查原图和衍生图之间的数据重叠。用当前版本跑出一次真实基线，导出逐样本
    结果和汇总指标。如果数据不足，先交付可运行的评测链路和真实结果，
    在报告记清样本覆盖和限制。保留可用于阶段 4 的版本标识与复现命令。

**验收**

- [x] 评测集版本明确，开发和冻结样本通过原图、模板、图像哈希与衍生关系检查。
- [x] 评测脚本能按固定命令运行，汇总可追溯至逐样本结果。
- [x] 基线报告给出分子、分母、代表性失败样例、硬件、负载和样本限制。
- [x] 已记录 [阶段 4 的质量门槛与性能预算](artifacts/phase3/phase4-gates.md)。

## 阶段 4｜完成坏例改进、晋级与回滚

**目标**。交付一次从真实问题到版本发布决策的完整闭环。

**任务**

1. [x] 在开发组或新反馈中选一类明确错误。用反馈 ID 记录输入、输出、证据、修正和版本。 [目标反馈](artifacts/phase4/target-feedback.json)
2. [x] 用可归因的小改动做候选版本，分别保留基线与候选配置，记录 OCR、预处理和规则版本。 [基线版本](artifacts/phase4/baseline/versions.json) · [候选版本](artifacts/phase4/candidate/versions.json)
3. [x] 开发组达到预期后，用冻结验收集对候选和基线按同一批样本评测。留存成对结果及失败记录。 [验证报告](artifacts/phase4/report.md)
4. [x] 在本地实现可重复的门禁与版本切换流程。用通过的结果验证晋级，用失败报告验证拦截。切回基线后，回放代表性样例并核对实际响应版本。 [HTTP 演练](artifacts/phase4/release/rehearsal.json)

**给大模型的提示词**

    执行阶段 4。从有反馈记录的真实或开发组错例中选一个明确错误类型，
    实施单个可归因的改动。在开发组调规则，冻结验收只在候选就绪后运行。
    生成基线和候选的成对差异、另一场景回归结果与性能比较。
    按阶段 3 的门槛演练候选晋级与失败拦截，再切回基线并用 HTTP 响应验证。
    如果候选未通过，保留失败结果并保持基线在用。

**验收**

- [x] 能从反馈记录查到原始请求、错误原因、候选改动和评测记录。
- [x] 报告给出改善与新增失败的样本数，以及两场景指标及性能变化。
- [x] 无改善对照被拦截。候选通过门禁，切换和回滚均通过 HTTP 验证。
- [x] 冻结集中独立版式的 `TOTAL AMOUNT` 整行错例得到修复。 [阶段 4 报告](artifacts/phase4/report.md)
- [x] 拆分型样例已在独立合成金额专项验证，同批候选的含税合计正确数从 5/10 提升至 10/10。 [专项报告](artifacts/amount-acceptance/report.md)

## 阶段 5｜演示与交付

**目标**。让另一位同学按文档在普通电脑上复现。

**任务**

- [x] 做一个本地演示页，支持上传、查看字段、提问、展示证据和提交纠正。在干净虚拟环境复现安装和运行。整理 README、接口示例、样例出处、版本记录、基线和候选报告。演示顺序为识别一次 → 两个业务场景 → 提交纠正 → 展示评测证据 → 演练回滚。 [交付报告](artifacts/phase5/report.md) · [三分钟演示步骤](artifacts/phase5/demo-guide.md)

**给大模型的提示词**

    执行阶段 5。做一个轻量本地演示页，复用阶段 2 的 API，不复制业务逻辑。
    补齐 Windows 从安装到启动、测试、评测、版本回滚的命令。
    在干净虚拟环境尽可能复现这些步骤。整理脱敏样例和已获得的真实结果，
    清晰区分完成、阻塞和可选工作。准备一组 3 分钟可操作的演示步骤。

**验收**

- [x] 新建独立 conda 前缀并完成依赖、模型校验和本地启动，记录缓存与权限条件。
- [x] 用合成样例在浏览器实测上传、提取、问答、证据和反馈。
- [x] 新环境复跑完整基线与发布演练，并准备可操作的三分钟流程。
- [x] 交付报告引用实测结果，注明版本、样本量和限制。

## 可选扩展

按真实需求选择一个即可。收到通用图片问答需求时，再增加获授权的云端视觉模型后端，用同一组样本比较质量、延迟、费用。批量上传成为实际需求时，引入任务队列、重试和状态查询。有可用 GPU 时，把 LoRA 作为独立实验，沿用已有数据切分与评测脚本。

## 环境参考

- [PaddleOCR 官方快速开始](https://www.paddleocr.ai/latest/en/quick_start.html)
- [PaddleX Python 版本和 CPU 安装说明](https://www.paddleocr.ai/main/en/version3.x/paddlex/quick_start.html)


## 阶段 5 之后｜后续改进方案

### 当前起点

本地流程已形成「单图上传 → 一次 PaddleOCR → SQLite OCR 快照 → 字段提取和问答 → 反馈与人工复核 → 评测与发布回滚」。两个业务场景按文档 ID 读取同一快照。默认活动规则为 `receipt-rules-v1`。`receipt-rules-v2` 和 `receipt-rules-v3` 各有隔离的本地晋级和回滚记录。 [系统与接口](README.md) · [阶段 5 交付](artifacts/phase5/report.md) · [实图 HTTP 演练](artifacts/real-receipt-release/http-rehearsal.json)

金额专项另有 10 张合成图，来自 9 个原图组和 4 种新模板。同批实测中，v2 的含税合计从 5/10 提升到 10/10，正确拒答为 4/4。同一批 v2 输出用拆分证据评分 `fragments-v2` 复算，应有证据正确从 16/17 提升到 17/17。授权实图已建立 40 张开发、20 张冻结的基线。P1 单变量实验在开发集中将含税合计提取和问答各从 2/17 提升到 5/17，值和证据联合仍为 0/17。 [合成金额专项](artifacts/amount-acceptance/report.md) · [实图基线](artifacts/real-receipt-expansion/report.md) · [开发实验](artifacts/dev-failure-experiments/report.md)

### 实施顺序

| 优先级 | 工作 | 前置条件 | 验收产物 | 状态 |
| --- | --- | --- | --- | --- |
| P0 | 授权实图与独立验收 | 取得可用于标注、运行和评测的票据 | 来源清单、开发与冻结分组、重叠审计、真实基线 | 已完成 40/20 基线 |
| P0 | 双评分与发布门禁完善 | 可复用现有评测结果先验证工具，实际晋级需对应验收数据 | 双口径成对报告、失败拦截及 HTTP 回滚证据 | 已完成本地演练 |
| P1 | 人工复核与错误归因 | 已有反馈、OCR 快照和版本记录 | 可查询的复核记录，以及能回放的错例 | 已完成 |
| P1 | OCR 与版面解析对照 | 开发集里有可复核的 OCR 或版面错例 | 单变量对照、适配器契约测试、质量与性能结果 | 已完成开发集对照 |
| 按需 | 多页文档、通用问答、批量和端云验证 | 有明确业务需求、授权数据或可用设备 | 独立评测与运行记录，按各自场景验收 | 待启动 |

### P0｜授权实图、独立评测与门禁

1. [x] **建一版真实票据清单。** 在 `samples/receipt-eval/` 新增授权实图版本清单，记录原图组、版式组、衍生关系、文件及解码像素哈希、来源、授权用途、语言和难度。标注含税合计及其证据，并记录税额、小计、折扣、重复金额和跨列金额等干扰项。当前 60 张均为原图，后续低清衍生图继承父图分组。原图使用受控本地引用。 [实图清单](samples/receipt-eval/real-cord-pool-v2.json) · [入库报告](artifacts/real-receipt-intake/report.md) · [CORD 标注格式](https://github.com/clovaai/cord)
2. [x] **先冻结，再验证。** 锁定 40 张开发图和 20 张冻结图，登记清单哈希并按原图、模板和近重复组审计跨集重叠。先用开发集确认候选，再运行冻结对照。若根据冻结错例调规则，下一次独立确认使用新冻结样例。 [版本锁](samples/receipt-eval/real-cord-lock-v2.json) · [扩容报告及重叠审计](artifacts/real-receipt-expansion/report.md)
3. [x] **把值、证据和联合正确分别计分。** 对同一份原始 OCR 响应并排计算 `exact-v1` 和 `fragments-v2`，分别报告字段、答案、拒答、证据与值和证据同时正确。保留拒答分母并统计税额错配。评分用例覆盖整行、拆分、漏片段、额外税额、错行及错列。 [双评分汇总](artifacts/real-receipt-expansion/dual-summary.json) · [评分用例复核](artifacts/real-receipt-expansion/report.md) · [ExtractBench 评分设计](https://github.com/run-llama/ExtractBench#metrics)
4. [x] **把新口径的发布决策与旧口径对照留档。** 阶段 4 归档门禁沿用原始清单和 `exact-v1`。真实票据演练固定数据哈希、评分版本、模型权重、预处理、运行时、业务规则及代码指纹。预登记错误类型和性能预算后回放同批 OCR 快照，保存两个业务场景的逐样本差异。已在隔离环境验证失败拦截、候选晋级与回滚，通过 HTTP 核对活动版本和旧文档。 [旧门槛](artifacts/phase3/phase4-gates.md) · [实图决策及报告](artifacts/real-receipt-release/report.md)

### P1｜让反馈可以复核，让 OCR 变更可以归因

- [x] **把反馈扩展为复核记录。** 已保存待处理及已复核状态、纠正值、确认或驳回理由和原请求关联。演示页支持复核队列、原图定位和受限算术提示。验收覆盖缺失、冲突、确认、驳回、重启读回和旧反馈兼容。 [Invoice AI 的复核与金额校验](https://github.com/JubayerRafin/invoice-ai#engineering-highlights) · [实现与验收](artifacts/review-workflow/report.md)
- [x] **补齐 OCR 适配器契约。** 已验证原图尺寸、EXIF 坐标映射、后端阅读顺序、原文、置信度、空结果、非法输入和后端失败。单图 CPU 上传只调用一次 OCR，字段与问答在重启前后通过同一文档 ID 复用快照。需要比较额外后端时，可用 docTR 的页、块、行、词 API 做输出对照，先测适配成本和实际效果。 [实测与复现](artifacts/ocr-contract/report.md) · [docTR FastAPI 示例](https://github.com/mindee/doctr/blob/main/api/app/routes/ocr.py)
- [x] **按失败原因做单变量实验。** 已将 17 张有金标的开发图按 OCR 错读、版面关联、字段规则和评分问题归因。复用快照验证千位符与横向间距，分别记录两组差异。对两张 OCR 错读图用真实 CPU 测量缩放对照，保留上传 P95、峰值内存、失败数和运行版本。方向校正或 PP-StructureV3 在出现对应开发需求时单独验证。 [本轮报告](artifacts/dev-failure-experiments/report.md) · [预处理对照参考](https://github.com/JubayerRafin/invoice-ai/blob/main/benchmarks.md) · [PP-StructureV3 版面解析](https://www.paddleocr.ai/v3.3.2/en/version3.x/pipeline_usage/PP-StructureV3.html)

### 按需求启动的扩展

- [ ] **多页和通用文档问答。** 出现多页 PDF、表格明细或跨页问答需求时，再扩展快照中的页码、页尺寸、阅读顺序和稳定证据 ID。参考 Docling 的统一文档对象，以及 RAGFlow 从答案或检索片段跳回原页的交互。验收覆盖同名字段跨页、答案对应正确页和框、缺证据时拒答。获准引入云侧视觉模型时，复用文档 ID 与证据接口，在同一批授权样本记录准确率、证据、拒答、延迟、吞吐、错误率和费用。 [Docling 文档结构](https://docling-project.github.io/docling/concepts/docling_document/) · [RAGFlow 引用定位](https://ragflow.io/docs/v1.1.0/chunk_parsing_results_and_knowledge_fragment_management)
- [ ] **批量、云侧与端侧。** 有批量量级时再测队列、并发、幂等重试和数据恢复，使用实际负载制定预算。端云路由按数据权限判断能否回云。RK3588 先做一条真机验证，固定设备、模型、运行时与量化版本，记录首 token 延迟、生成速度、峰值内存和失败环节。如设备或依赖受阻，记录原因并继续云侧主线。手机部署、多卡训练、LoRA 和生产灰度按设备、算力与流量条件单独安排。 [项目范围](AGENTS.md)

### 已验收交付清单

- [x] 授权真实样例清单、金额标注与样本池内的完整性核验。 [来源与复现](samples/receipt-eval/real-cord.md) · [实测报告](artifacts/real-receipt-intake/report.md)
- [x] 开发与冻结分组、跨集合重叠审计及实图基线。扩容至 40 张开发原图和 20 张冻结原图，全部完成基线运行。 [扩容版本锁](samples/receipt-eval/real-cord-lock-v2.json) · [实图基线](artifacts/real-receipt-expansion/report.md)
- [x] 同份字段和问答响应的双口径评分，逐类统计拒答和税额错配，保留逐样本结果。 [评分汇总](artifacts/real-receipt-expansion/dual-summary.json) · [逐样本结果](artifacts/real-receipt-expansion/dual-samples.jsonl)
- [x] 同轮基线和候选逐样本对照，分别列出字段、问答、拒答及两种证据评分。 [成对结果](artifacts/real-receipt-release/pairs.json)
- [x] 已关联反馈的错例回放及原始结果。开发错例的同行金额规则已修复，现有证据评分仍受片段间距限制。 [反馈及证据](artifacts/real-receipt-release/target-evidence.json)
- [x] 晋级或拦截决定、失败时的可追溯记录，以及回滚后的 HTTP 版本和旧文档校验。 [拦截记录](artifacts/real-receipt-release/blocked.json) · [HTTP 演练](artifacts/real-receipt-release/http-rehearsal.json)
- [x] 开发文档中的复现命令、实测环境和未验证边界。 [实图规则发布演练](artifacts/verification-workflow.md#p0--实图规则发布演练) · [结果与限制](artifacts/real-receipt-release/report.md)

### 待验证事项

- [x] 真实冻结集确认含税合计及证据收益。9 张独立原图各只识别一次，两场景含税值和新版证据联合正确均从 0/9 提升至 2/9。历史两种证据评分仍为 0/9。 [独立验收](artifacts/real-independent/report.md#独立验收) · [逐图对照](artifacts/real-independent/paired.json)
- [x] 补充实图金标覆盖。8 张原图补齐日期和单据编号，1 张原图补齐金额缺失，另以两张原图制成 1 张受控冲突衍生图，保留原图血缘和证据坐标。 [金标与局限](artifacts/real-independent/report.md#日期编号与金额边界金标) · [金标清单](samples/receipt-eval/real-field-coverage-v1.json)
- [ ] 有真实跨行证据样例后，单独定义并版本化跨行金标与评分协议。 [双评分的验证范围](artifacts/real-receipt-expansion/report.md)
- [ ] 在另一台机器验证全量冷下载与安装复现。阶段 5 在同一台 Windows 机器使用缓存包与模型归档复现。 [环境与复现边界](artifacts/phase5/report.md)

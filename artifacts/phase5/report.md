# 阶段 5 本地演示交付

2026-12-10 完成原生 HTML、CSS 和 JavaScript 演示页，由同一个 FastAPI 服务提供页面与 API。页面支持单图上传、字段和问答、原图证据框、关联请求的反馈，以及阶段 4 的历史结果。现场操作按三分钟编排。 [启动与复现命令](../../README.md#windows-安装与启动) · [三分钟演示手册](demo-guide.md) · [桌面界面](browser/demo-desktop.png) · [移动界面](browser/demo-mobile.png)

## 已完成与实测

| 验证 | 结果 |
| --- | --- |
| Windows 干净环境 | 新建 `.conda-stage5`，Python 3.12.16 x64。通过本地 conda 包缓存和已校验的 wheel 安装 PaddlePaddle CPU 3.2.0、PaddleOCR 3.3.2、PaddleX 3.3.10、FastAPI 0.166.0 和 Uvicorn 0.56.0。依赖检查通过，两份 PP-OCRv5 mobile 模型归档重新校验并解包。 [环境创建](conda-create.log) · [安装记录](pip-install.log) · [依赖检查](pip-check.log) · [模型校验](models.log) |
| 启动与浏览器 | 用新前缀执行 PowerShell 启动器，健康、演示页、评测 JSON 和报告路由均返回 HTTP 200。Chromium 验证上传、三个字段、证据描框、问答返回 `128.50`、反馈关联原问答、手机布局和非法图错误。 [启动验证](launcher-check.log) · [浏览器结果](browser/browser-results.json) |
| 测试 | 新环境中 17 项单元测试通过。HTTP 套件验证成功链路、非法和超限输入、找不到文档、重启读回、缺权重 503 及已存文档可读。 [单元测试](tests.log) · [HTTP 结果](http/http-results.json) |
| 评测 | 从阶段 3 归档源码在新环境重跑完整基线。22 张合成图的质量汇总、源码与 OCR 指纹、清单哈希和依赖版本与原基线一致。字段 60/66、整单 17/22、问答有答案正确 33/38，无 HTTP 测量错误。 [重跑汇总](evaluation/summary.md) · [逐样本](evaluation/samples.jsonl) · [版本核对](review.log) |
| 发布与回滚 | 浏览器先用通过门禁的 `receipt-rules-v2` 上传合成单据，字段、问答和反馈阶段共执行一次 OCR。回滚重启后，在同一浏览器页重读同一文档，版本为 `receipt-rules-v1`，新进程 OCR 计数为 0。新环境也用副本数据库完整重演失败拦截、晋级和回滚。 [浏览器响应](browser/browser-results.json) · [发布演练](release/rehearsal.json) · [失败拦截](release/negative-control.json) |

浏览器自动走查从打开演示页到回滚后重读耗时 38.25 秒，包含真实首次 OCR，讲解与人工操作时间由演示手册另行分配。页面档案展示阶段 4 的同轮成对结果。合成样本 22 张，整单 17/22 → 19/22，有答案问答 33/38 → 35/38，预热上传 P95 8.02 → 7.86 秒。两版在同一 Windows CPU 上以 4 线程、并发 1 测量。 [阶段 4 结果与版本](../phase4/report.md)

## 阻塞与适用范围

本机核心演示链路无阻塞。干净环境验证在同一台 Windows 机器进行，使用已缓存的 conda 包、wheel 与模型归档。跨机器和全量冷下载的复现仍待验证。安装时 conda 无法登记用户目录中的环境清单，项目内前缀创建成功，命令通过 `conda run -p` 使用该环境。现有 OCR 用户目录写入限制由启动器设置项目内缓存处理。 [环境记录](conda-create.log) · [先前缓存权限错误](../phase0/ocr-smoke-cache-denied.log)

当前评测包含 14 张开发图和 8 张冻结图，覆盖 4 种自建合成版式。真实票据质量、高并发与生产吞吐，以及拆分标签的独立样例仍待验证。眼下可交付范围是 Windows 本地 CPU 演示。授权真实票据、云侧流量与设备上的结果需要相应数据和环境。 [数据出处与限制](../../samples/receipt-eval/README.md)

## 可选工作

按实际需求补充授权实图与更多独立模板。批量上传、通用图像问答、GPU 实验和 RK3588 验证可在设备、算力和数据条件具备后另行开展。浏览器自动走查工具只用于开发验证，使用 Node、Playwright Core 和本机 Chromium。Windows 服务和页面运行所需依赖见 README。

复跑浏览器走查时，设置 `PLAYWRIGHT_CORE_PATH` 指向本机的 Playwright Core，设置 `DEMO_CHROMIUM` 指向兼容的 Chromium 可执行文件。该脚本使用独立 SQLite 与版本指针。

```powershell
conda run -p .\.conda-stage5 --no-capture-output node scripts/check_demo_browser.cjs .conda-stage5/python.exe artifacts/phase5/browser-replay
```

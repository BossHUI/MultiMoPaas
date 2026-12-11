# OCR 适配器契约与验收

字段提取与证据式问答共用 SQLite 中的 `OCRSnapshot`。`ocr-snapshot-v1` 声明 `[宽, 高]`、`original_display_pixels` 坐标系和 `backend` 阅读顺序。坐标以应用 EXIF 方向后的原图左上角为原点，图像右边缘与下边缘分别为 `x = 宽`、`y = 高`。四边形必须在该范围内且面积非零。文字和置信度逐行保留，`line_index` 对应后端输出的稳定顺序。多栏阅读顺序取决于后端。 [契约实现](../../multimopaas/ocr.py)

Paddle 适配器核对实际推理栅格尺寸，并将 `rec_texts`、`rec_scores`、`rec_polys` 逐项对齐。普通图片使用 `original-image-v1`，含 EXIF 翻转或旋转的图片统一为正向显示栅格，并记录 `exif-display-raster-v1`。SQLite 原图保留上传字节。上传、字段、问答和复核详情均可读取 `ocr_snapshot` 元数据。历史快照缺少坐标帧声明时，照常读取已有文字和证据，元数据返回 `null`。 [PaddleOCR 3.3.2 官方输出说明](https://www.paddleocr.ai/v3.3.2/en/version3.x/pipeline_usage/OCR.html) · [图像坐标帧](../../multimopaas/image_frame.py)

## Windows CPU 实测

| 验收项 | 实测 |
| --- | --- |
| EXIF 坐标映射 | 合成票据的 JPEG 编码尺寸为 `360×720`，EXIF 方向值为 6。快照为 `720×360`，四条 OCR 行与已归档的正向 PNG 证据框 IoU 为 `1.000、1.000、0.954、1.000` |
| 阅读顺序、原文和置信度 | 同一张图按标题、编号、日期、含税合计返回，四行与正向样例逐字一致，置信度保留原值并在 `[0, 1]` 内 |
| 单次 OCR 与复用 | 上传后计数为 1。字段和问答返回同一文档 ID、OCR 版本、尺寸及含税证据，计数仍为 1。重启后旧文档继续可读，新进程计数为 0 |
| 空结果 | 实际用 CPU 上传白纸 PNG。上传成功，保存零行快照，字段和问答返回 `missing`，两者使用同一文档 ID |
| 输入异常与后端失败 | 损坏图、超限图及非法问答返回预期状态。缺权重时返回 HTTP 503，已保存的文档仍可读取。自动测试覆盖帧尺寸不符、行数组长度不一致、无效置信度、越界与退化四边形 |
| 既有入口 | 普通 PNG 的端到端 HTTP 回归通过，真实 CPU 上传后的浏览器复核与原图描框、确认、驳回和重启读回通过 |

走查使用阶段 5 环境、相同 PP-OCRv5 mobile 权重与 PaddlePaddle 3.2.0 CPU。通过 41 项自动测试。 [EXIF 原始 HTTP 结果与四边形](http-results.json) · [空白页](blank-results.json) · [普通 PNG](png/http-results.json) · [浏览器复核](browser/browser-results.json)

在项目根目录执行。

```powershell
& .\.conda-stage5\python.exe -m unittest discover -s tests -v
& .\.conda-stage5\python.exe scripts/check_receipt_http.py --exif-test --output .service-data/replays/ocr-contract
& .\.conda-stage5\python.exe scripts/check_receipt_http.py --blank-test --output .service-data/replays/ocr-contract-blank
```

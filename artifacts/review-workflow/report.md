# 人工复核验收

复核记录关联原反馈、原请求、文档、规则与 OCR 版本。确认值和反馈建议值分别保存，确认或驳回均须填写理由。重复提交已结案记录返回 HTTP 409。疑似错列来自总额锚点右侧的竞争金额或部分重叠金额，供人工核查。 [业务判断](../../multimopaas/review.py) · [存储](../../multimopaas/store.py)

| 验收项 | 实测结果 |
| --- | --- |
| 缺失、冲突、疑似错列 | API 用例验证冲突、错列、证据不足的优先顺序及重复读取去重。浏览器用 CPU OCR 实测合成冲突票据进入待处理，返回两处证据 |
| 原文与图上位置 | 浏览器打开复核记录，核对原请求证据、上传原图的字节一致性与画框像素 |
| 确认、驳回及输入校验 | 浏览器实测两种结案；API 用例验证缺理由、确认缺值、驳回夹带值均返回 HTTP 422 |
| 重启读回 | 浏览器实际重启服务，保持相同数据库后查到两种结论；重读原文和原图时新进程 OCR 计数为 0 |
| 旧反馈兼容 | 复制阶段 4 的 SQLite 归档实测迁移，沿用反馈 ID 和原请求；旧记录能查看已存 OCR 与坐标，原始响应按原规则重建，历史库没有保存的原图显示为不可用 |
| 金额差异 | 用例验证 CNY 小计 100.00 加税额 10.00、票面价税合计 112.00 时提示差 2.00；缺少组成项、币种混合、税务口径未知、重复税额或存在服务费和舍入均抑制提示 |

通过 34 项单元测试与 API 用例、既有 HTTP 全链路回归及 Chromium 真机浏览器走查。浏览器用两张项目合成图片走真实 PaddleOCR CPU 上传，复核、绘框和重启读回复用已存快照。 [浏览器结果](browser-results.json) · [复核页面实拍](review-desktop.png) · [既有 HTTP 链路回归](http/http-results.json)

在 Windows 项目根目录使用阶段 5 环境运行。浏览器脚本支持用 `PLAYWRIGHT_CORE_PATH` 指定 Playwright Core、用 `DEMO_CHROMIUM` 指定 Chromium 可执行文件。脚本将旧 SQLite 复制到本地测试目录再启动服务。

```powershell
& .\.conda-stage5\python.exe -m unittest discover -s tests -v
& .\.conda-stage5\python.exe scripts/check_receipt_http.py --output .service-data/replays/review-http
node scripts/check_review_browser.cjs .conda-stage5/python.exe .service-data/replays/review-browser 18831
```

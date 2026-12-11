# MultiMoPaaS

**在 Windows 本机运行的单据 OCR 与人工复核工作台。** 上传一张单据图片，获取开票日期、单据编号和含税合计，通过问答与原图证据核对结果。

[应用场景](#应用场景) · [安装](#windows-安装与启动) · [工作台](#在浏览器中使用) · [HTTP API](#http-api) · [常见问题](#常见问题)

## 应用场景

- **单据录入**。从收据、发票或结算单图片提取开票日期、单据编号和含税合计。
- **票面核对**。询问支持的字段，在原图查看 OCR 原文和证据框。发现识别冲突或缺失时提交复核。
- **本地业务集成**。通过 HTTP 上传单据，将返回的文档 ID 交给字段、问答或复核流程。

当前入口处理单页、单帧图片。支持 PNG、JPEG、BMP 和 WebP，每张图片最多 8 MiB 及 16,000,000 像素。多页文件需先按页导出图片。问答覆盖上述三个字段，单个问题最多 500 个字符。返回的含税合计使用两位小数字符串，日期使用 ISO 格式 `YYYY-MM-DD`，编号为保留前导零的字符串。

## 技术架构

| 组件 | 技术与职责 |
| --- | --- |
| OCR | PaddlePaddle CPU 3.2.0、PaddleOCR 3.3.2、PaddleX 3.3.10，以及 PP-OCRv5 mobile 检测和识别权重 |
| 服务 | Python 3.12、FastAPI、Uvicorn，提供本地 REST API |
| 存储 | SQLite 保存原图、OCR 快照、请求、反馈和复核记录 |
| 工作台 | 原生 HTML、CSS 与 JavaScript，由同一个 FastAPI 服务提供 |

```mermaid
flowchart LR
    U[浏览器或 API 客户端] --> A[FastAPI]
    A -->|上传并识别| O[PaddleOCR CPU]
    O -->|按文档 ID 保存| S[(SQLite)]
    S --> F[字段提取]
    S --> Q[证据式问答]
    F --> R[人工复核]
    Q --> R
    R --> S
```

## Windows 安装与启动

### 环境要求

- Windows x64，支持 AVX 的 CPU。
- PowerShell 7、Miniforge 或其他可用的 conda 发行版，以及支持 JavaScript 的浏览器。
- 首次安装需要访问 conda-forge、PaddlePaddle 官方 CPU 源、Python 包索引及 Paddle 模型主机。

### 1. 创建环境并安装依赖

获取仓库后，在项目根目录的 PowerShell 7 中运行。命令使用 Python `3.12.16` 和固定的包版本。PaddlePaddle CPU wheel 从官方源获取，其余包使用配置的索引下载。

```powershell
$prefix = '.\.conda-stage5'
$wheelhouse = '.pip-cache\paddle-official'
$env:CONDA_PKGS_DIRS = "$PWD\.conda-pkgs"
$env:PIP_CACHE_DIR = "$PWD\.pip-cache"

conda create --prefix $prefix --override-channels -c conda-forge python=3.12.16 pip -y
if ($LASTEXITCODE -ne 0) { throw '创建 conda 环境失败' }
$python = Join-Path $prefix 'python.exe'

& $python -m pip download --index-url https://www.paddlepaddle.org.cn/packages/stable/cpu/ --no-deps -d $wheelhouse paddlepaddle==3.2.0
if ($LASTEXITCODE -ne 0) { throw '下载 PaddlePaddle CPU wheel 失败' }
$cpuWheel = Join-Path $wheelhouse 'paddlepaddle-3.2.0-cp312-cp312-win_amd64.whl'
if ((Get-FileHash -LiteralPath $cpuWheel -Algorithm SHA256).Hash -ne '918e69c98a1310db08610f28a2d0812ea779ec819053c44cc55ce7dc72ab6ee6') {
    throw 'PaddlePaddle CPU wheel SHA-256 校验失败'
}

& $python -m pip download --index-url https://pypi.org/simple/ --only-binary=:all: --find-links $wheelhouse -d $wheelhouse -r requirements-ocr.txt -r requirements-api.txt -c artifacts/phase0/requirements-win64.txt
if ($LASTEXITCODE -ne 0) { throw '下载 Python 依赖失败' }
& $python -m pip install --no-index --find-links $wheelhouse -r requirements-ocr.txt -r requirements-api.txt -c artifacts/phase0/requirements-win64.txt
if ($LASTEXITCODE -ne 0) { throw '安装 Python 依赖失败' }
```

如果已有完整、匹配的 Python 环境，使用实际的 conda 前缀继续安装模型和启动服务。使用本地 wheel 时，保存 `wheelhouse` 目录及其中的已校验 CPU wheel，可直接用于相同架构和 Python 版本的安装。

### 2. 安装模型并启动

```powershell
$prefix = '.\.conda-stage5'
& (Join-Path $prefix 'python.exe') scripts/download_ocr_models.py
if ($LASTEXITCODE -ne 0) { throw '安装 OCR 模型失败' }
.\scripts\serve_receipts.ps1 -Prefix $prefix
```

下载脚本将两份模型归档校验后解包到 `.ocr-models/`。保留完整模型及已装环境，之后可离线启动。启动器在 `.ocr-runtime/` 中配置 Paddle 缓存。服务默认监听 `127.0.0.1:8000`，保持启动窗口打开，按 `Ctrl+C` 停止。

| 地址 | 用途 |
| --- | --- |
| [单据工作台](http://127.0.0.1:8000/demo/) | 上传、问答、证据和人工复核 |
| [交互式 API 文档](http://127.0.0.1:8000/docs) | 查看请求结构和在浏览器中调用 |
| [健康检查](http://127.0.0.1:8000/health) | 查看服务状态与当前进程的 OCR 调用次数 |

使用其他端口时执行 `.\scripts\serve_receipts.ps1 -Prefix '.\.conda-stage5' -Port 8080`，并将访问地址中的端口改为 `8080`。

已有安装完成的环境时，也可用该环境的 Python 直接启动。

```powershell
$cache = (New-Item -ItemType Directory -Force '.\.ocr-runtime').FullName
$originalProfile = $env:USERPROFILE
$originalPaddleCache = $env:PADDLE_PDX_CACHE_HOME
try {
    $env:USERPROFILE = $cache
    $env:PADDLE_PDX_CACHE_HOME = Join-Path $cache 'paddlex'
    & .\.conda-stage5\python.exe -m uvicorn scripts.demo_app:app --host 127.0.0.1 --port 8000
} finally {
    $env:USERPROFILE = $originalProfile
    $env:PADDLE_PDX_CACHE_HOME = $originalPaddleCache
}
```

## 在浏览器中使用

1. 点击「选图」，选择本地单据图片，再点击「上传并识别」。首次识别需要加载 OCR 模型。
2. 在「字段提取」查看日期、编号和含税合计。点按「证据」可查看原图位置及原始识别文字。
3. 在「证据式问答」输入问题，例如「开票日期是什么？」「单据编号是多少？」或「含税合计是多少？」。
4. 发现结果需要人工核对时，在「提交纠正」中选择对象，保存建议值。在「复核记录」选择待处理条目，结合原图与 OCR 行填写理由并确认或驳回。

工作台会将含税合计冲突、疑似错列和证据不足放入待处理队列。币种、税务口径和各组成项明确时，页面可提示票面合计与小计加税额的差异。由复核人确认票面值，原建议值和原响应会随决定一起保留。

## HTTP API

服务默认基址为 `http://127.0.0.1:8000`。上传使用 `multipart/form-data`，问答、反馈和复核决定使用 JSON。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/health` | 读取服务状态 |
| `POST` | `/v1/documents` | 以 `file` 字段上传并识别一张图片 |
| `GET` | `/v1/documents/{document_id}/fields` | 读取已存文档的提取字段 |
| `POST` | `/v1/documents/{document_id}/questions` | 用 `question` 字段询问文档 |
| `POST` | `/v1/feedback` | 提交带原请求 ID 的纠正 |
| `GET` | `/v1/reviews?status=pending` | 查看待处理复核。`status=reviewed` 查看已复核记录 |
| `GET` | `/v1/reviews/{review_id}` | 读取复核详情及证据 |
| `GET` | `/v1/reviews/{review_id}/image` | 获取复核对应的本地原图 |
| `POST` | `/v1/reviews/{review_id}/decision` | 确认或驳回纠正 |

### 上传、提取与问答

```powershell
$api = 'http://127.0.0.1:8000'
$picture = Get-Item 'C:\path\to\receipt.png'
$uploaded = Invoke-RestMethod "$api/v1/documents" -Method Post -Form @{ file = $picture }
$document = "$api/v1/documents/$($uploaded.document_id)"
$fields = Invoke-RestMethod "$document/fields"
$answer = Invoke-RestMethod "$document/questions" -Method Post -ContentType 'application/json; charset=utf-8' -Body (
    @{ question = '含税合计是多少？' } | ConvertTo-Json
)
$fields | ConvertTo-Json -Depth 12
$answer | ConvertTo-Json -Depth 12
```

保存 `document_id` 以便重读。字段和问答使用同一份 OCR 快照。证据包含原文、置信度、OCR 行序号和四边形。新文档的 `ocr_snapshot.image_size` 为 `[宽, 高]`，坐标原点为应用 EXIF 方向后的原图左上角。

### 提交纠正和复核决定

下例承接上一步的变量。将示例金额替换为实际票面值。

```powershell
$feedback = Invoke-RestMethod "$api/v1/feedback" -Method Post -ContentType 'application/json; charset=utf-8' -Body (
    @{ document_id = $uploaded.document_id; target_request_id = $fields.request_id
       field = 'total_including_tax'; correction = '128.50' } | ConvertTo-Json
)
$review = "$api/v1/reviews/$($feedback.review_id)"
Invoke-RestMethod $review
Invoke-RestMethod "$review/decision" -Method Post -ContentType 'application/json; charset=utf-8' -Body (
    @{ decision = 'confirmed'; correction = '128.50'; reason = '已核对票面含税合计' } | ConvertTo-Json
)
```

纠正提取字段时提供 `field`，可用值为 `date`、`document_id` 和 `total_including_tax`。纠正问答时将 `target_request_id` 换成 `$answer.request_id`，并省略 `field`。驳回复核时使用 `decision = 'rejected'` 和 `reason`，省略 `correction`。已复核记录再次提交处理会收到 HTTP 409。

### 结果状态和请求追踪

| 状态 | 含义 |
| --- | --- |
| `ok` | 返回规范化后的值或答案及证据 |
| `missing` | 缺乏可用证据，值为空 |
| `conflict` | 证据冲突，值为空 |
| `unsupported` | 问题不属于目前支持的单据字段 |

响应通过 `X-Request-ID` 返回请求 ID。错误 JSON 包含 `request_id`、`error.code` 与 `error.message`。保存请求 ID，可用于对照服务日志和反馈记录。

## 命令行使用

已有依赖和模型时，可以在项目根目录直接识别一张本地图片并输出 JSON。

```powershell
$cache = (New-Item -ItemType Directory -Force '.\.ocr-runtime').FullName
$originalProfile = $env:USERPROFILE
$originalPaddleCache = $env:PADDLE_PDX_CACHE_HOME
try {
    $env:USERPROFILE = $cache
    $env:PADDLE_PDX_CACHE_HOME = Join-Path $cache 'paddlex'
    & .\.conda-stage5\python.exe -m multimopaas.receipt_demo 'C:\path\to\receipt.png' --question '含税合计是多少？' --models .\.ocr-models
} finally {
    $env:USERPROFILE = $originalProfile
    $env:PADDLE_PDX_CACHE_HOME = $originalPaddleCache
}
```

## 本地配置

在启动前设置需要修改的环境变量。

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `MULTIMOPAAS_DB` | `.service-data/receipts.sqlite3` | 指定 SQLite 文件位置 |
| `MULTIMOPAAS_MODELS` | `.ocr-models` | 指定 OCR 模型目录 |
| `MULTIMOPAAS_RULES_VERSION` | 由活动配置决定，默认 `receipt-rules-v1` | 当前进程使用的规则版本 |
| `MULTIMOPAAS_RELEASE_FILE` | `.service-data/receipt-release.json` | 指定活动规则配置文件 |

SQLite 文件保存上传原图、OCR 快照和复核记录。需要保留旧文档 ID 时，继续使用原数据库。备份时先停止服务，再复制数据库文件。

## 常见问题

| 现象 | 处理方式 |
| --- | --- |
| `conda` 命令找不到或无法运行 | 从 Miniforge Prompt 打开 PowerShell 7，或使用 Miniforge 安装目录下的 `python.exe -m conda` 创建环境。依赖已装好时可用该环境的 Python 直接启动 |
| 模型目录缺失或上传返回 `ocr_failed` | 在安装用环境中重新执行模型安装脚本，核对 `MULTIMOPAAS_MODELS` 和服务终端日志 |
| 上传返回 HTTP 413 | 将图片文件和解码后的像素数控制在上传限制内 |
| 上传返回 HTTP 415 | 检查实际图片格式，导出为受支持的单帧 PNG、JPEG、BMP 或 WebP |
| 重启后旧文档返回 HTTP 404 | 检查当前实例是否继续使用原 SQLite 文件 |
| 旧复核记录无法显示原图 | 在复核详情中查看保存下来的 OCR 原文和坐标。原图随新上传保存 |
| `8000` 端口被占用 | 使用 `-Port` 选择其他端口，并调整工作台或 API 基址 |

# AI Call Quality Demo

一个面向 AI 外呼场景的轻量质检工作台，用于演示「话单上传 → LLM 意向质检 → 差异复核 → Badcase 沉淀 → ASR 一致性风险检测 → Excel 导出」的完整流程。

本项目是公开展示版。代码中的品牌、车型、城市、手机号、线索编号和对话均为合成示例，不包含真实客户信息或内部业务数据。

## 功能概览

- **话单管理**：上传 `.xlsx`，按表头名解析对话内容、意向等级、通话状态、线索编号和联系电话。
- **品牌规则配置**：按品牌维护有效性标准、意向等级标准和 Prompt 版本。
- **AI 意向质检**：调用 OpenAI 兼容接口，逐条输出有效性、意向等级和判断依据。
- **差异复核**：聚焦 AI 判定与原判不一致的记录，支持筛选和失败重试。
- **Badcase 闭环**：标记错误类型、人工正确值和原因，支持统计与导出。
- **ASR 一致性检测**：独立检测客户表达、机器人理解和后续行为之间的疑似不一致。
- **Excel 导出**：按品牌配置导出复核结果、Badcase 清单和 ASR 风险清单。
- **MCP Server**：通过 stdio 向本地 AI 客户端暴露上传、分析、查询、标记和导出工具。

## 技术栈

- Python 3.10+
- FastAPI / Uvicorn
- SQLite（WAL 模式）
- 原生 HTML / CSS / JavaScript
- OpenAI 兼容 LLM API
- MCP Python SDK

## 项目结构

```text
ai-call-quality-demo/
├── backend/
│   ├── app/
│   │   ├── api/          # FastAPI 路由
│   │   ├── core/         # 配置与数据库
│   │   ├── schemas/      # 请求与响应模型
│   │   └── services/     # 质检、ASR、导出、Prompt 等服务
│   └── tests/            # 单元与集成测试
├── frontend/             # 原生前端页面
├── examples/             # 合成数据、品牌配置与 Prompt 示例
├── mcp_server.py         # MCP Server 入口
├── start.ps1             # Windows 一键启动
└── launcher.ps1          # 启动与基础环境检查
```

## 快速开始

### 1. 创建虚拟环境并安装依赖

在项目根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
```

### 2. 配置模型

启动前设置以下环境变量：

```powershell
$env:LLM_API_BASE = "https://api.example.com/v1"
$env:LLM_API_KEY = "your-api-key"
$env:LLM_MODEL = "your-model-name"
```

未配置模型时，页面和规则管理仍可使用，但 AI 分析接口会返回配置提示。

### 3. 启动服务

```powershell
pwsh -File .\start.ps1
```

也可直接启动：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

访问：

- 页面：<http://127.0.0.1:8000>
- API 文档：<http://127.0.0.1:8000/docs>
- 健康检查：<http://127.0.0.1:8000/api/health>

默认数据库位于 `backend/data/quality.db`，可通过 `QUALITY_DATABASE_PATH` 指向其他路径。

## 使用流程

1. 在「质检标准管理」中新增品牌规则。
2. 在「Prompt 管理」中为该品牌新增并启用意向质检 Prompt。
3. 在「文件分析」中上传 Excel 话单。
4. 选择品牌并开始 AI 分析。
5. 查看差异复核结果，必要时标记 Badcase。
6. 查看 ASR 一致性风险检测结果。
7. 导出复核结果或 Badcase 清单。

Excel 至少需要包含 `对话内容` 列。程序按表头名定位字段，不依赖固定列顺序。

## 合成示例

`examples/` 中包含三个仅用于演示的文件：

- `synthetic_calls.json`：合成通话记录示例。
- `brand_config.json`：虚构品牌的行为配置示例。
- `prompt.json`：意向质检 Prompt 示例。

这些 JSON 文件用于说明数据结构，不直接被网页上传接口消费；网页和 MCP 上传接口要求 `.xlsx` 文件。

## 测试

测试使用临时数据库和 mock LLM，不会调用真实模型：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
```

## MCP 使用

项目提供 `mcp_server.py`，可通过支持 MCP 的本地客户端注册。命令和参数应指向当前项目目录，例如：

```json
{
  "mcpServers": {
    "ai-call-quality-demo": {
      "command": "python",
      "args": ["/absolute/path/to/ai-call-quality-demo/mcp_server.py"],
      "env": {
        "LLM_API_BASE": "https://api.example.com/v1",
        "LLM_API_KEY": "your-api-key",
        "LLM_MODEL": "your-model-name"
      }
    }
  }
}
```

主要工具包括：`qc_health`、`qc_list_brands`、`qc_upload`、`qc_start_analysis`、`qc_get_progress`、`qc_get_review_results`、`qc_export_results`、`qc_mark_badcase`、`qc_badcase_stats`、`qc_get_asr_results`。

## 安全与数据边界

- 默认仅监听 `127.0.0.1`，面向本机使用。
- 数据库、导出文件、缓存、日志和 `.env` 已加入 `.gitignore`。
- 不要上传真实录音、原始话单、客户信息或生产数据库。
- 公开二次开发时，请继续使用完全合成的数据，而不是对真实业务数据做简单替换。
- 当前版本未实现账号权限和多用户协作，不适合直接作为公网多租户服务部署。

## 已知限制

- 分析任务逐条串行调用模型，大批量处理耗时取决于模型速度。
- ASR 检测基于转写文本，只能输出疑似风险，不能替代录音复核。
- 规则和 Prompt 的质量直接影响质检结果。
- 当前面向单机工作流设计，未包含分布式任务队列和复杂权限体系。

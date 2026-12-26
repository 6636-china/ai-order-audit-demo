# AI 养老服务订单审单 · 本地独立版

## 快速启动

在仓库根目录打开 PowerShell，使用 Python 3.12 启动。浏览订单、查看照片和人工复核无需 Vue、Docker 或模型连接。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

打开 [本地审单页](http://127.0.0.1:8010/)，点击左侧「导入订单」。**每次启动均暂停队列并关闭自动审核。** 暂停时仍会扫描目录，手动提交的任务留在队列中。

- 选择一个批次文件夹或直接选 1–2 份 `.xlsx`。文件名不限。每张工作表的前 10 行内应能识别表头，支持封面页和同一文件内分表。
- 每批需要一张订单表（`订单号` 或 `订单编号`），可附一张老人表（`用户编码`、`姓名` 或 `name`、`年龄`）。用订单表的 `被服务人编码` 匹配老人表的 `用户编码`。重复订单编号会标出冲突行，修正后整批重新导入。
- 导入后可筛选最近一次选择的订单，含重复项；回收站中的订单仍需手动恢复。缺档案、缺开始照、缺结束照分别统计，数量可能重叠。“材料齐全”仅表示档案及两阶段照片存在，不代表通过审核。
- 照片按 `服务图片/服务类别/订单号/开始或结束/照片` 放置，也支持 `服务照片`。首次导入可以只选订单表，缺失的档案和照片可分次补充。
- 默认扫描项目内的 `datas/`。也可在启动前设置 `$env:AUDIT_DATA_ROOT = 'D:\path\to\datas'`。网页导入的副本保存在 `pending/`，手动放入的批次使用 `pending/<批次名>/`。归档和有失败记录的订单只允许手动审核。
- 模型推理默认使用 `direct` 和 `audit.v7`。在本机配置 `AUDIT_API_URL`、`AUDIT_MODEL` 和 `VLLM_API_KEY` 后，按需手动恢复队列。请勿提交密钥、订单、照片或本地数据库。

## 补充已有订单

- **批量补档**　打开「导入订单 → 补充材料」，选择一份老人表。按编码精确匹配，可同时补齐同一老人名下的多笔订单。请将有前导零的编码列保存为文本。未匹配行不保存。
- **批量补照片**　选择「服务图片」或「服务照片」文件夹，或选择包含它的批次文件夹，按类别、订单号和阶段关联。补充时不需要订单表。
- **单笔补照片**　在订单详情点「补充照片」，分别选择开始或结束照片即可，无需整理文件夹。

同一订单同一阶段的重复图片按内容跳过。同名异图、档案冲突、照片无法匹配或详情过期时，整批不保存。归档与回收站订单不参与补充。补充后可用「最近导入」和缺件筛选核对结果，队列仍保持原有开关状态。

补充材料单独保存在扫描目录的 `pending/.supplements/`，包括匹配的姓名、年龄、订单绑定清单和新增照片。原件保持不变。请将这个隐藏目录与订单原件一起保管、备份，勿上传到代码仓库。订单行发生变化时，系统跳过不匹配的补充材料并显示提示。

## 核心目录与模块流程

根目录的 `app.py` 是唯一的 Python 入口，`index.html` 是审单页面。后端 12 个模块集中在 [audit/](audit/) 下。包内使用相对导入，入口和测试通过 `audit` 包导入模块。

| 目录 | 职责 |
| --- | --- |
| `audit/` | 导入、扫描、队列、推理、校验、存储和首页统计 |
| `bridge/` | 请求与回执处理、桥接执行脚本 |
| `prompts/`、`contracts/` | 提示词、服务规则和输入输出协议 |
| `tests/` | 合成数据回归测试 |
| `archive/` | 演示入口、历史提示词和部署快照 |

配置、`datas/`、`runs/` 和默认数据库仍以仓库根目录为基准，无需迁入 `audit/`。

```mermaid
flowchart TD
    A["app.py · 本地入口"] --> B["audit/standalone.py + audit/catalog.py · 导入与扫描"]
    B --> M["audit/supplements.py · 校验与关联补充材料"]
    M --> C["audit/batch_flow.py · 材料指纹与版本匹配"]
    C --> D["audit/worker.py · 队列与执行"]
    D --> E["audit/audit_core.py + audit/v7_format.py · 模型调用与结构化输出"]
    P["prompts/common.txt + prompts/service_rules.json · 12 类服务规则"] --> E
    S["contracts/ · 输入与输出协议"] --> E
    E --> F["audit/screening.py · 结果校验"]
    F --> G["audit/store.py · 本地任务、审次与复核记录"]
    G --> H["app.py + audit/home_summary.py + index.html · 查询、展示与复核"]
    B --> H
```

[提示词说明](prompts/README.md) 列出规则来源。[tests/](tests/) 存放合成数据回归脚本。可用 `python tests/verify_standalone.py` 检查暂停扫描，在装有 Playwright 和 Edge 的环境中追加 `--browser` 检查页面操作。

## 归档

[archive/](archive/README.md) 保存旧启动脚本、合成演示、历史提示词和独立服务部署快照。日常使用从根目录的 `app.py` 启动。

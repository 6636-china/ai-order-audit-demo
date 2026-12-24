# AI 养老服务订单辅助审单 Demo

本仓库用于区级民政养老服务监管系统的 AI 辅助审单演示。AI 负责整理照片中的可见事实、服务线索和待核实疑点，最终由人工复核，不自动审批或自动定单。

## 工程结构

- `app.py`：本地演示服务与订单页面。
- `intake.py`、`catalog.py`、`batch_flow.py`：订单导入、材料识别与批次处理。
- `worker.py`、`bridge/`、`bridge_recovery.py`：审核任务执行、远程模型调用与任务恢复。
- `audit_core.py`、`screening.py`、`screening_legacy.py`：提示词组装、当前输出校验与历史回执兼容。
- `contracts/`：输入、输出协议及历史协议定义。
- `prompts/`：当前通用审核原则、服务类别规则和历史提示词快照。
- `tests/`：离线回归测试，使用合成材料和 mock 响应。

## 审核协议与历史兼容

- 输入协议为 `audit.v4`，定义在 `contracts/input.schema.json`。
- 当前模型输出协议为 `audit.v7`，定义在 `contracts/output.schema.json`，由 `screening.py` 校验。
- 当前运行提示由 `prompts/common.txt`、`prompts/service_rules.json` 和输出结构共同组成。
- `prompts/legacy/` 保存历史 R3 / audit.v4 服务提示词，以及历史 R2 提示词快照；这些文件不参与当前新任务提示词生成。
- 历史提示词摘要固定在 `audit_core.py` 中。整理文件名不得改变历史提示词正文或摘要。
- 历史 `audit.v4` 回执由 `screening_legacy.py` 只读兼容，不自动改写。

## 离线验证

使用 Python 3.12 和 `requirements.txt` 中的依赖，从仓库根目录运行 `tests/verify_*.py`。测试不调用真实模型，不使用真实订单或照片。

## 本地独立版

使用 Python 3.12，在项目根目录运行以下 PowerShell 命令。无需 Vue、Docker 或模型连接。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

打开 [本地审单页](http://127.0.0.1:8010/)。每次启动都会暂停队列、关闭自动审核，暂停时不探测模型。独立版默认使用 direct 和 audit.v7 结构化输出，不启动全量分析任务。即使手动提交重审，任务也会留在暂停队列中。

默认扫描项目内的 `datas`，可在启动前用 `$env:AUDIT_DATA_ROOT = 'D:\path\to\datas'` 指向其他目录。沿用 `DEMO_CONFIG` 中的 `scan_seconds`（默认 5 秒）和 `DEMO_DB`（默认本项目的 `reviews.sqlite3`）。请使用独立的本地库，避免指向平台的数据库。

- 点击左侧「导入订单」，选择一个批次文件夹或单独选择表格。每批需要一份 `订单信息详情.xlsx` 或 `服务订单详情.xlsx`。可附 `老人信息.xlsx`，按被服务人编码匹配用户编码。缺少档案或照片可先浏览，后续导入完整批次。
- 照片路径为 `服务图片/服务类别/订单号/开始或结束/照片`，也支持 `服务照片`。网页导入会把文件副本写入 `pending/web-<摘要>`。每批最多 2000 个文件、512 MB，单文件最大 32 MB。相同材料跳过，不用不完整的批次覆盖已导入照片或完整档案。
- 也可以把批次放到 `datas/pending/<批次名>`。扫描还会读取根目录、直属批次和 `processed/<批次名>`，不移动原件。归档或有失败记录的订单只允许手动审核。回收站仅记录本地删除状态。
- `POST /api/import` 需要请求头 `X-Audit-Action: 1`，表单字段为 `files`（相对路径作文件名）和可选的 `times`（逐项毫秒时间戳）。返回 `added`、`updated`、`unchanged`、`photos`。
- 运行 `python tests/verify_standalone.py` 验证暂停扫描。安装 Playwright Python 包并使用本机 Edge 后，可追加 `--browser` 验证网页操作。测试只使用临时合成数据。

## 旧版批次模式

未指定 `AUDIT_DATA_ROOT` 时，显式配置 `DEMO_ROOT` 或 `DEMO_BATCH_ROOT` 会沿用旧版数据源。设置 `DEMO_BATCH_ROOT`、`DEMO_DB` 和 `DEMO_CONFIG` 指向仓库外的本地路径，再运行：

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8010
```

离线演示可运行 `start_offline_demo.bat`。真实模型通道只在本机私有配置中设置。仓库不包含数据库、订单、照片、API 凭据或运行配置。

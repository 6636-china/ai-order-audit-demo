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

## 本地应用

设置 `DEMO_BATCH_ROOT`、`DEMO_DB` 和 `DEMO_CONFIG` 指向仓库外的本地路径，再运行：

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8010
```

离线演示可运行 `start_offline_demo.bat`。真实模型通道只在本机私有配置中设置。仓库不包含数据库、订单、照片、API 凭据或运行配置。

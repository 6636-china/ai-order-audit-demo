# AI Order Audit Demo

本私有仓库以 Codex 本地运行通过后上传的提交 `e4ef741fe0e92660771de10e4286c1b9a71291be` 为工程基线。该提交保留了本地可运行版本；不要用旧仓库文件整目录覆盖。

## 版本来源

- **PR12 工程基线**：新仓库 `main` 已包含 PR12 的 intake、worker、恢复流程及相关回归测试；`intake.py`、`worker.py`、`prompts/round4_model_v4.txt` 等与旧仓库 PR12 最新提交核对一致。PR13 分支将原 audit.v4 `screening.py` 原样保存在 `screening_v4_legacy.py`，当前 `screening.py` 改为 audit.v7。
- **Codex 本地运行调整**：`app.py`、`audit_core.py` 等与旧 PR12 分支有额外差异，作为上传时已跑通的基线保留。
- **PR13 本次整合**：独立分支从上述 `main` 基线派生，把重复审核字段合并为 `audit.v7`，不覆盖 PR12 的导入、队列、worker 和桥接实现。PR12 作为新仓库的基线保留，PR13 以独立 PR 提交审查。

## 当前提示词与输出契约

- 输入协议仍为 `audit.v4`，由 `contracts/Input.schema.json` 定义。
- 当前运行提示由 `prompts/audit_v7_common.txt`、`prompts/service_rules_v7.json` 和 `screening.py` 生成的输出结构共同组成。
- 通用审核原则只维护一份；12 类服务只维护各自的取证规则，不再在每份类别提示词里复制整套通用说明。
- 当前模型输出为 `audit.v7`：逐图事实、老人身份、统一服务证据、场景与前后变化、可见篡改迹象、综合结论。
- `prompts/by-service/*.txt` 是历史 R3 / audit.v4 提示词快照，不是当前运行时提示词；`round4_model_v4.txt` 保留作历史 R2 指纹识别。
- 历史 `audit.v4` 回执由 `screening_v4_legacy.py` 只读兼容，不自动改写；旧版页面仍可查看原始字段。

## 离线验证

使用 Python 3.12 和 `requirements.txt` 中的依赖，从仓库根目录运行 `tests/verify_*.py`。测试使用合成材料和 mock 响应，不调用真实模型。PR12 的导入、任务队列、停止、恢复和本地配置回归必须继续通过。

## 本地应用

设置 `DEMO_BATCH_ROOT`、`DEMO_DB` 和 `DEMO_CONFIG` 指向仓库外的本地路径，再运行：

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8010
```

真实模型通道只在本机私有配置中设置。仓库不包含数据库、订单、照片、API 凭据或运行配置。

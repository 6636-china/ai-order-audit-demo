# Prompt 结构与版本边界

当前线上模型调用只使用两份输入：

1. `audit_v7_common.txt`：所有订单共用的审核原则、字段职责、综合结论和一致性规则。
2. `service_rules_v7.json`：按服务类别选择唯一一条专属取证规则。

`audit_core.build_prompt()` 将两者组合，并追加 `screening.py` 生成的唯一 `audit.v7` 输出结构。新增或修改通用审核规则时只改共用文件；新增或修改服务类别规则时只改 JSON 中对应条目，禁止复制整套通用提示词。

`by-service/*.txt` 是历史 R3 / audit.v4 提示词快照，仅用于旧任务包恢复和历史指纹核对，不是当前运行时提示词。根目录的 `round4_model_v4.txt` 只保留作历史 R2 提示词快照；R2 指纹在 `audit_core.py` 中冻结识别，不再读取这份文件生成新提示词。修改这些历史文件不会改变当前审核。

输入协议仍是 `audit.v4`；当前模型输出升级为 `audit.v7`。旧 audit.v4 回执通过 `screening_v4_legacy.py` 只读兼容，不会被自动改写。

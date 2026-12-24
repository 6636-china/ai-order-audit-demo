# 提示词目录

当前运行提示由两部分组成：

1. `common.txt`：所有订单共用的审核原则、字段职责、综合结论和一致性规则。
2. `service_rules.json`：按服务类别选择唯一一条专属取证规则。

`audit.audit_core.build_prompt()` 将两者组合，并追加 `audit/screening.py` 生成的唯一 `audit.v7` 输出结构。新增或修改通用审核规则时只改共用文件；新增或修改服务类别规则时只改 JSON 中对应条目，不复制整套通用提示词。

[历史提示词](../archive/prompts/legacy/) 保存历史 R3 / `audit.v4` 服务提示词快照，以及历史 R2 提示词快照。它们只用于旧任务包恢复、历史指纹核对和历史回执兼容，不是当前运行时提示词。历史提示词正文及其 SHA256 必须保持不变；仅允许调整文件名和存放路径。历史摘要在 `audit/audit_core.py` 中冻结识别。

输入协议仍是 `audit.v4`；当前模型输出为 `audit.v7`。旧 `audit.v4` 回执通过 `audit/screening_legacy.py` 只读兼容，不会被自动改写。

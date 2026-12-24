# AI 养老服务订单审单 · 本地独立版

## 快速启动

在仓库根目录打开 PowerShell，使用 Python 3.12 启动。浏览订单、查看照片和人工复核无需 Vue、Docker 或模型连接。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

打开 [本地审单页](http://127.0.0.1:8010/)，点击左侧「导入订单」。**每次启动均暂停队列并关闭自动审核。** 暂停时仍会扫描目录，手动提交的任务留在队列中。

- 每批选择一个文件夹，或单独选择 `服务订单详情.xlsx` 或 `订单信息详情.xlsx`。同批可附 `老人信息.xlsx`。
- 照片按 `服务图片/服务类别/订单号/开始或结束/照片` 放置，也支持 `服务照片`。补充材料时选择包含原材料的完整批次。重复材料自动跳过。
- 默认扫描项目内的 `datas/`。也可在启动前设置 `$env:AUDIT_DATA_ROOT = 'D:\path\to\datas'`。网页导入的副本保存在 `pending/`，手动放入的批次使用 `pending/<批次名>/`。归档和有失败记录的订单只允许手动审核。
- 模型推理默认使用 `direct` 和 `audit.v7`。在本机配置 `AUDIT_API_URL`、`AUDIT_MODEL` 和 `VLLM_API_KEY` 后，按需手动恢复队列。请勿提交密钥、订单、照片或本地数据库。

## 核心目录与模块流程

```mermaid
flowchart TD
    A["app.py · 本地入口"] --> B["standalone.py + catalog.py · 导入与扫描"]
    B --> C["batch_flow.py · 材料指纹与版本匹配"]
    C --> D["worker.py · 队列与执行"]
    D --> E["audit_core.py + v7_format.py · 模型调用与结构化输出"]
    P["prompts/common.txt + service_rules.json · 12 类服务规则"] --> E
    S["contracts/ · 输入与输出协议"] --> E
    E --> F["screening.py · 结果校验"]
    F --> G["store.py · 本地任务、审次与复核记录"]
    G --> H["app.py + home_summary.py + index.html · 查询、展示与复核"]
    B --> H
```

[提示词说明](prompts/README.md) 列出规则来源。[tests/](tests/) 存放合成数据回归脚本。可用 `python tests/verify_standalone.py` 检查暂停扫描，在装有 Playwright 和 Edge 的环境中追加 `--browser` 检查页面操作。

## 归档

[archive/](archive/README.md) 保存旧启动脚本、合成演示、历史提示词和独立服务部署快照。日常使用从根目录的 `app.py` 启动。

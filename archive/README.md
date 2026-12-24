# 归档索引

| 路径 | 用途 |
| --- | --- |
| `demo/start_demo.bat` | 旧版 Windows 启动器，检查 8010 端口后启动根目录应用。 |
| `demo/offline_demo.py`、`demo/start_offline_demo.bat` | 合成数据与预设回执演示。可从仓库根目录运行 `python -m archive.demo.offline_demo`，使用 8011 端口。 |
| `prompts/legacy/` | 14 份 R2、R3 提示词快照，用于历史指纹和兼容性回归。请保持原文不变。 |
| `service_deploy/` | 内部 HTTP 服务与 Docker 部署快照，保留了旧版根目录导入路径。复现时请使用打包前的提交 `c9bf94c`，将该目录下的三个文件复制到该版本的干净副本根目录再构建。当前 `audit/` 布局不能直接使用这份快照。 |

本目录只收录代码和提示词快照。历史订单、回执压缩包和运行数据库请保留在本地。

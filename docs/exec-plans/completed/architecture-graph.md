# 架构检查按节点有向图建模

验收以[架构约定](../../development/architecture.md#静态依赖检查)为准。节点声明与有向边分离，叶节点唯一拥有文件，组合节点包含子节点。校验节点命名、归属和直接依赖，保留各语言的扫描能力。

- [x] 盘点现有白名单、插件短名、SDK 两种入口。
- [x] 迁移图配置与检查器，对比迁移前后授权。
- [x] 补充分层、命名和非法依赖回归，验证架构、单测与文档。

## 决策与验证
组合节点的边展开到后代叶节点，包含关系不授予访问权。将 SDK 包入口和公开实现分别归属实际文件。按来源逐项对比，迁移前后的 232 条叶节点授权完全一致。名称的业务含义仍需评审。

项目自带 Python 运行 `-m harness run architecture`，812 个文件（含 406 个 Python 文件）均唯一归属，72 个叶节点、13 个组合节点，0 处违规。`-m pytest -q tests/unit/test_architecture.py tests/unit/test_harness_runner.py` 通过 69 项，含文件改名、插件分拆与层级授权验证。`-m harness run docs` 与 `git diff --check` 通过。未运行远程 CI。

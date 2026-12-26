# Sakura 开发指南

通用协作、表达、反过度防御与 Git 规则见全局 `AGENTS.md`。项目文档从[文档总览](docs/README.md)进入。

## 开始与继续任务

- 记录待办、开始复杂任务、继续或暂停已有工作时，查[执行计划](docs/development/execution-plan.md)。
- 确定功能归属时，查[模块目录](docs/development/architecture.md#模块目录)和[插件接入](docs/development/plugin-sdk.md)，优先通过插件扩展，保持主程序轻量。
- 修改界面时，按[设计规范](docs/development/ui-design.md#适用范围)确认页面边界，保留未保存输入。
- 发现暂不处理的技术问题时，按[技术债务](docs/development/execution-plan.md#技术债务)判断是否记录。

## 验证与收尾

- 验证改动时，按[贡献指南](.github/CONTRIBUTING.md#验证)和 [Harness](harness/README.md) 使用项目自带 Python 运行相关检查。
- 新增模块、调整架构边界或架构检查失败时，查[架构维护](docs/development/architecture.md#架构维护)。修改 Python 模块依赖、插件入口或 SDK 时，按[静态依赖检查](docs/development/architecture.md#静态依赖检查)验证。
- 每次开发任务结束前，按[知识管理](docs/development/knowledge-management.md)判断并同步受影响的文档。涉及待办或计划时，按[计划收尾](docs/development/execution-plan.md#计划收尾)处理。
- 提交或合并时，遵循[提交与 PR](.github/CONTRIBUTING.md#提交与-pr)。

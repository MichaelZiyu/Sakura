# Sakura 开发指南

通用协作、表达、反过度防御与 Git 规则见全局 `AGENTS.md`。项目文档从[文档总览](docs/README.md)进入。

**索引使用要求**：开始、接续任务或范围变化时，逐项判断下列触发条件。命中多项时全部适用。作出相关决定或执行操作前，必须先阅读所链接的适用章节并遵守原文，不能用索引摘要或记忆代替。若链接失效，先在仓库中查找原文。仍无法确认规则时，说明受阻事项并暂停依赖该规则的操作，继续其他可做的工作。

## 设计与代码品味

- 实现功能前，先追踪已有数据流和调用路径，优先复用语义相符的代码与公共能力，避免重复实现。
- 从系统全局判断功能归属。结合业务语义、数据所有权和生命周期，确认行为符合所在模块和类的职责。若放入某个类后难以用它原有的职责解释该行为，重新审视边界。
- 遵循 SOLID 原则。围绕变化原因划分职责，保持接口精简、实现可替换，让依赖方向服务于业务边界。
- 保持实现简洁。新增方法、接口或包装层应能澄清意图、隔离变化或消除重复，避免为形式统一或套用模式而强行拆分。

## 开始与继续任务

- 提出或修改开发规范、文档或本索引前，查[知识管理](docs/development/knowledge-management.md#组织与清理)。
- 新增模块、调整架构边界或架构检查失败时，查[架构维护](docs/development/architecture.md#架构维护)。
- 记录待办、开始复杂任务、继续或暂停已有工作时，查[执行计划](docs/development/execution-plan.md)。
- 确定功能归属时，查[模块目录](docs/development/architecture.md#模块目录)和[插件接入](docs/development/plugin-sdk.md)，优先通过插件扩展，保持主程序轻量。
- 修改界面时，按[设计规范](docs/development/ui-design.md#适用范围)确认页面边界，保留未保存输入。
- 发现暂不处理的技术问题时，按[技术债务](docs/development/execution-plan.md#技术债务)判断是否记录。

## 验证与收尾

- 验证改动时，按[贡献指南](.github/CONTRIBUTING.md#验证)和 [Harness](harness/README.md) 使用项目自带 Python 运行相关检查。
- 新增、移动源码或修改模块依赖、插件入口或 SDK 时，按[静态依赖检查](docs/development/architecture.md#静态依赖检查)验证。
- 每次开发任务结束前，按[知识管理](docs/development/knowledge-management.md)判断并同步受影响的文档。涉及待办或计划时，按[计划收尾](docs/development/execution-plan.md#计划收尾)处理。
- 提交或合并时，遵循[提交与 PR](.github/CONTRIBUTING.md#提交与-pr)。
- 提交或报告完成前，对照实际改动复核所有已触发的规则，补做遗漏项。无法完成的检查须说明原因和影响，不能标记为已通过。

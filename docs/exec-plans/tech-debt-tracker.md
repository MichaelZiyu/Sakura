# 技术债务

## 两个跨端验收脚本仍导入旧版对话模块

[工坊旅程](../../desktop/frontend/tests/visual-plugin.journey.py) 和 [诊断采集](../../services/sakura/tests/capture_core_wire.py) 都导入了当前源码树中缺失的 `app.llm.api_client`，还分别引用了缺失的 `app.agent.runtime` 和 `app.agent.trace`。在当前检出中直接启动会在导入阶段受阻。迁移到现有 Core、Assistant 和模型插件接口后，分别运行 Harness 的 `visual-plugin-browser-journey` 用例和诊断采集脚本，核对工坊渲染及采集记录。静态依赖方向检查无法代替这些运行验证。

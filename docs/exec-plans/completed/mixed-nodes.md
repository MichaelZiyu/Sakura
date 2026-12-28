# 混合节点与桌宠架构

保留原有跨节点授权，允许节点同时拥有直属文件与子节点。以桌宠验证父子边，补全入口协调、状态归属及原生窗口交互说明。依据见[架构约定](../../development/architecture.md#静态依赖检查)。

- [x] 追踪桌面入口、布局提交、回复呈现和鼠标命中。
- [x] 调整节点校验、边展开和桌宠声明，验证原有授权。
- [x] 补充正反例、运行说明和检查结果。

## 验收结果
允许 files 和 children 并存。跨子树授权同时覆盖直属文件与后代，祖先和后代之间的显式边只取祖先的直属文件。桌宠的 panel、renderer、surface 已采用混合节点。逐项核对变更前后两图的文件归属和授权一致。

项目自带 Python 执行 `-m harness run architecture`，项目图 812 个文件、桌宠图 22 个文件，均无违规。`-m pytest -q tests/unit/test_architecture.py tests/unit/test_harness_runner.py` 通过 91 项。Node 运行桌宠布局、角色、回复、命中、拖动、菜单、渲染、显隐、面板等九个测试文件通过。文档链接和 git diff --check 通过。没有改动运行时代码，未做真实窗口或音频设备验证。

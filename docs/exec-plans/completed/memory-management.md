# 按活动记录与管理角色记忆

原先屏幕感知要求整批合并，记忆面板只读。验收同批多活动分条保存、独立反思，以及各列表按角色确认清空，对话原件仍可查询。

- [x] 屏幕插件按活动提取事实，逐项反思。MemoryHost 按清空目标拦截旧批次迟到写入。
- [x] Timeline 保存角色对话起点，历史窗口支持分别清空四个列表和一起清空历史记忆。
- [x] 同步屏幕感知、记忆、对话规格、用户指南及官网摘要。

## 验证

项目 runtime/python.exe 运行 tests/unit/test_screen_awareness_policy.py 通过 19 项。tests/integration/test_context_plugin_chat.py 选择 image_only_restart 和 screen_memory_live_plugin 通过 2 项，使用短路径 --basetemp 和本地模拟模型，验证旧图文不再回放、工作记忆和聊天原件保留。

desktop/frontend/tests/history-images.journey.py 在 Edge 模拟 Tauri 桥接通过，覆盖取消、分别清空、新事实重新显示及历史清空。cargo check --manifest-path desktop/src-tauri/Cargo.toml --locked --offline、Harness architecture、docs 和 git diff --check 通过。

没有调用外部模型或运行原生桌面窗口。识别不同活动的语义边界仍依赖视觉模型，已有历史事实不批量重写。

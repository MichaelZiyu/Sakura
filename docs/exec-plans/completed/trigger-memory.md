# 记忆与触发对话

验收覆盖独立采集和批处理、跨重启图文回放、隔离请求、失败与动态查看。保留已有工作区修改。

- [x] 核对 ScreenHost 资源、RealChat 输入提交、Timeline 原图、Assistant 工具循环与历史窗口。
- [x] 复用 Timeline 按角色投影对话，在同库独立存储事实和反思。宿主管理原图队列，屏幕插件调度和请求模型。
- [x] 替换旧定时策略，按用户补充要求删除等待和空闲唤醒，保留按需截图和手动附件。对话在输入提交前读取快照。
- [x] 历史窗口动态查看，模拟时钟、模型、重启与异常，运行相关测试和架构、文档检查。

## 结果与复查入口

- [屏幕记忆](../../specs/screen-awareness.md)默认关闭，旧定时采样不自动升级为高频采集。每 3 秒采集，独立线程每 10 秒换批。无并发推理重试。慢请求期间新图留在下一批，失败记录阶段和错误，反思失败保留已写事实。
- [记忆列表](../../specs/timeline-memory.md#记忆列表)按角色复用同一 SQLite 数据库和图片目录。历史窗口增量读取，四列表自动刷新。用户对话保留图片和顺序，前缀只在送模时加入。继续保留回复协议、插件上下文、工具和手动截图。

## 验证

使用项目 runtime/python.exe。Windows Harness 临时目录过长时设置 PYTEST_ADDOPTS 为 --basetemp=.pytest_cache/mem-check，依赖硬链接和浏览器在沙箱外运行。

- python -m harness run memory 通过 35 项。journey-screen-capture 三组通过，含 Python 80 项、Rust 9 项和前端 54 项。需要真实显示器的 Rust 采集测试按原配置跳过。
- tests/integration/test_context_plugin_chat.py 覆盖三个阶段请求、真实插件和本地模拟模型、图片顺序及重新打开数据库后的图片回放。tests/unit/test_screen_awareness_policy.py 覆盖时钟、交换批次、慢请求期间采集、反思失败、停用隔离和增量查看。
- Core、Assistant 和屏幕相关 pytest 合并运行 170 项通过，模型异常响应超时和本地重装权限问题两项单独复跑通过。屏幕插件专项一次未在时限内收到请求，加入失败诊断后 11 项复跑通过。阻塞请求测试放宽的是等待本地模型首次收到请求的准备时间，取消与退出时限不变。
- desktop/frontend/tests/history-images.journey.py 与 settings-contributions.journey.py 在 Edge 模拟桌面桥接通过，覆盖四列表动态变化、设置与草稿。Node 相关测试 64 项、Rust chat_bridge 13 项通过。architecture、docs 与 git diff --check 通过。
- 未向真实外部模型发送截图，未做真实桌面长时间运行和跨平台人工验收。完整历史与工作记忆不断增长，仍受所选模型上下文窗口限制。

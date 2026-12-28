# 时间感知与自主活动

目标行为与重置规则统一维护在[时间感知与环境观察](../../specs/time-perception.md)。本计划跟踪实现顺序和验收结果。

## 开工时的现状与入口

- [屏幕感知策略](../../../plugins/builtin/sakura_screen_awareness/policy.py)目前同时调度采样与搭话。复用[截图宿主](../../../app/core_host/screen_host.py)和视觉摘要，避免新旧策略各唤醒一次。
- [Codex 插件](../../../plugins/builtin/sakura_model_codex/plugin.py)声明仅文本、无工具，[请求转换](../../../plugins/builtin/sakura_model_codex/transport.py)会拒绝图片与工具。[固定版本](../../../plugins/builtin/sakura_model_codex/requirements.txt)的 SDK 提供 ImageInput 和 LocalImageInput，尚未验证实际模型请求。

- [统一会话边界](../../adr/single-chat-boundary.md)规定各入口共享当前角色历史和取消规则。核对 [Assistant 上下文与工具循环](../../../plugins/builtin/sakura_assistant/sakura_assistant/agent/runtime.py)及[回复播放](../../../desktop/frontend/pet/reply-playback.js)。
- [主动搭话规格](../../specs/screen-awareness.md#主动搭话的体验)允许 Core 接收无发言结果，但默认 [回复协议](../../../plugins/builtin/sakura_assistant/sakura_assistant/llm/reply_schema.py)要求至少一段。设计显式沉默时同步检查[格式修复](../../../plugins/builtin/sakura_assistant/sakura_assistant/llm/chat_reply.py)和[协议测试](../../../tests/unit/test_reply_prompt_contract.py)。

## 实施进度

- [x] 整理需求，确认计时单位、单一期待、沉默和重置规则。
- [x] 区分用户触发与被动环境事件，确认按需观察、可选定时采样和短期摘要策略。
- [x] 确认具体交互和插件事件清单、空闲概率曲线、判定间隔、观察授权范围和摘要保留期限。
- [x] 核对现有事件订阅、推理、播放结束和取消路径，确定复用边界、沉默表示及无语音时的完成信号。
- [x] 实现回复协议、观察者订阅、计时和生命周期清理。
- [x] 接入环境上下文并同步规格。
- [x] 接入环境事件和只读观察工具，协调旧采样策略与自主活动。分别验证 Codex 图像输入和 Sakura 工具往返，再按实际能力更新声明、使用指南、隐私说明和官网摘要。

## 验收与验证

已核对 SDK 0.180.0 和本机模型列表。使用 ImageInput 和结构化函数请求复用 Sakura 工具循环，保留临时只读线程，禁用 Codex 原生执行工具。已用 gpt-6.2-sol 实测通过纯蓝 PNG 结构化识别和独立工具往返（宿主 ToolRegistry 返回随机值，模型复述一致）。复现时设置 SAKURA_TEST_CODEX_MODEL 后运行 pytest tests/unit/test_codex_provider.py -k live。

以下场景均通过，时间和随机结果用可控输入复现。

1. 提问播放结束后等待 300 Tick。第 180 Tick 收到回复时，原到期点无通知。无输入时第 300 Tick 仅通知一次，包含原描述、300 Tick、5 秒及无输入事实。
2. 到期后选择沉默并再等 600 Tick，新等待独立计时。省略期待则进入空闲，触发自主活动后即使沉默也从零累计。
3. 分别检查三种入口发给模型的请求，都含当前全部可用工具和短期记忆。原有语气、动作和工具调用仍可用。
4. 覆盖同刻输入与到期、重复回调、推理中、播放中、取消、失败、休眠、换角和重启，核对无重复唤醒、无跨会话残留。
5. 等待期间切换窗口并完成命令，验证仅更新环境记忆。定时采样与自主活动同时到点时至多发起一轮。关闭采样后手动附件仍可用。
6. 分别验证只读取终端摘要、需要时请求截图、无权限、撤权与换角。核对后续推理使用文字摘要，旧图不重复上传。
7. 用已知内容的测试图验证 Codex 能识别画面并返回结构化回复。单独验证工具调用、宿主执行和结果回传；能力不足时不得丢图或虚报成功。

## 实施决策与验证记录

- silent=true 与空 segments 同时出现才算沉默。期待限正整数 Tick，最长一天。Core 在提交成功后发 reply.ready，按会话和互动版本关联，发言等待桌宠 presentation.completed（无语音时为字幕结束）。
- 用户文字、语音、手动附件和插件提交进入统一受理。窗口、终端与截图只增加资料。空闲超过 checkIntervalMinutes 后每隔 cooldownMinutes 判定一次，第 n 次概率 min(n/4, 1)，采样不再单独触发。

- Core 集成及回复协议 46 项、桌宠展示 27 项通过。Windows 沙箱临时路径超过 MAX_PATH 且禁止硬链接，Core 集成使用系统临时目录在沙箱外运行。屏幕宿主和策略使用可控随机源。Windows 计时用 QueryUnbiasedInterruptTime 排除睡眠，其他平台使用单调时钟。

- 屏幕策略、宿主及计时 45 项通过，架构检查通过。

- 窗口和按需截图各自授权，终端只读指定 JSONL 会话授权后的新增记录。保留两小时、最近 32 条摘要和最后 4096 字符终端输出。环境轮询与等待计时分线程，窗口列表只取元数据，窗口图按 id 和 pid 定位，图片由宿主单次转为工具 Artifact。
- Cargo capture:: 通过 9 项，另行使用 --ignored 执行 Windows 真实显示器全屏和区域采集，通过。环境端到端验证通过。

- 真实插件与本地模型夹具的 test_environment_round_trip 覆盖外部输入、沉默等待到期、按需截图、静默写入视觉摘要和模拟空闲到期。三种入口均核对工具与文字环境信息。未向在线服务发送桌面或终端内容。桌宠入口浏览器旅程使用隔离 Edge 通过。
- 组合回归 194 项通过、2 项在线测试按默认设置跳过（已独立实测），1 项阻塞读取取消测试在本地服务收到请求前超过 3 秒。原断言不变，单独复核取消、关机和 EOF 三个阻塞读取场景全部通过。

- 会话代次变化清除旧计时和环境缓存。窗口采集与截图按同一宿主授权单次消费。宿主、屏幕与计时回归 52 项，前端聊天、播放与互动 69 项通过。更新后的环境旅程、启动与退出 9 项，最终聊天提交、图片和环境复核 5 项通过。

## 验收结论

1. [计时与宿主测试](../../../tests/unit/test_screen_plugin_hosts.py)覆盖播放后 300 Tick、180 Tick 输入打断、同刻抢占、单次通知、600 Tick 续等、沉默回到空闲、暂停与恢复、会话重置和撤权。休眠通过冻结有效时钟验证。
2. [回复协议测试](../../../tests/unit/test_reply_prompt_contract.py)及 [Core 集成](../../../tests/integration/test_core_host_real_chat_integration.py)验证显式沉默、错误修复、表现控制、历史提交和取消。前端通过 node --test 运行 chat-presentation、tts-runtime 和 host-interaction，覆盖无语音展示及播放结束。
3. [环境旅程](../../../tests/integration/test_context_plugin_chat.py)使用本地 HTTP 模型、临时终端日志、模拟的窗口和图像响应。实际执行插件、工具、Artifact 交付、历史回读和自动受理。自动活动使用可控时钟和随机数。图片识别与工具往返另用真实 Codex 测试。
4. 项目 Python 执行 harness run docs、architecture、journey-pet-entry 通过。桌宠旅程使用模拟 Tauri 桥。Windows Cargo 截图测试含真实显示器采集，未实测真实第三方窗口内容、整机休眠、音频硬件和其他操作系统。

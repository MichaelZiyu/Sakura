# 架构与模块关系

Sakura 由桌面宿主、Core、插件和在线服务组成。桌面宿主提供系统能力，Core 管理共享数据与操作受理，插件实现可替换的业务能力，在线服务提供发布资料和可选诊断。

本页说明模块如何协作。每个模块的职责、流程、数据与失败行为在 [Spec](../specs/README.md) 中维护；选择这些边界的理由在 [ADR](../adr/README.md) 中维护。

## 运行结构

```mermaid
flowchart TB
    User[用户] --> UI[桌面界面：桌宠、设置、工坊、历史]
    UI --> Shell[Tauri / Rust 宿主]
    Shell --> Native[窗口、截图、麦克风与音频设备]
    Shell <--> Core[Python Core]
    Core --> Data[配置、角色、Timeline、持久录音]
    Core <--> Runtime[插件运行时与公开宿主服务]
    Runtime <--> Assistant[Assistant 插件]
    Runtime <--> Models[模型服务插件]
    Runtime <--> Media[表现、TTS / ASR 插件]
    Runtime <--> Features[记忆、上下文、工具插件]
    Runtime <-->|对话提交| Inputs[手机等输入插件]
    Runtime <--> Screen[屏幕感知插件]
    Screen --> Models
    Assistant --> Models
    Assistant --> Features
    UI --> Renderer[插件前端渲染与编辑模块]
    Renderer --> Shell
    Models --> APIs[用户配置的模型 API]
    Shell -. 更新与可选诊断 .-> Online[在线服务]
```

图中箭头表示调用关系。轻量内置插件可在 Core 进程中运行，内置 MCP 和用户安装的插件各自使用独立进程。两种模式都通过服务路由调用，插件前端模块在宿主 WebView 中执行。详见[插件运行模式](../adr/process-plugin-isolation.md)。

在线服务不是本地运行的前提。它不可用时，本地设置、角色和已安装功能仍可使用；模型请求是否联网取决于所选提供方。

## 模块目录

| 模块 | 主要责任 | 主要代码入口 | Spec |
|---|---|---|---|
| 桌面运行时 | Core 生命周期、IPC、原生能力、进程回收 | `desktop/src-tauri/`、`app/core_host/` | [运行时](../specs/desktop-runtime.md) |
| 插件运行时 | 安装、独立依赖、服务路由、贡献和实例生命周期 | `app/plugins/`、`app/plugin_sdk/` | [插件](../specs/plugin-runtime.md) |
| 设置 | 配置归属、页面贡献、草稿、保存与应用 | `desktop/frontend/settings/`、`app/core_host/plugin_settings.py` | [设置](../specs/settings.md) |
| 对话与 Assistant | 统一受理、模型工具循环、取消和最终提交 | `app/core_host/real_chat.py`、`plugins/builtin/sakura_assistant/` | [对话](../specs/conversation.md) |
| 模型服务 | 连接凭据、模型目录、选择槽和实际请求 | `app/core_host/provider_settings.py`、`plugins/builtin/sakura_model_openai_compatible/`、`plugins/builtin/sakura_model_codex/` | [模型](../specs/model-services.md) |
| 历史与记忆 | 已发生的对话事实、轮次读取、记忆整理与召回 | `app/storage/`、[Mem0](https://github.com/Rvosy/Sakura-Mem0) | [历史与记忆](../specs/timeline-memory.md) |
| 角色与工坊 | 角色身份、资源、草稿、导入导出和局部更新 | `app/core_host/character_studio.py`、`desktop/frontend/studio/` | [角色](../specs/characters.md) |
| 窗口与表现 | 可见范围、命中、表现控制和段落呈现 | [桌宠装配](../../desktop/frontend/pet/bootstrap.js)、`app/core_host/visual_host.py`、`desktop/src-tauri/` | [窗口与表现](../specs/window-presentation.md) |
| 语音 | 录音采集、识别、合成、播放和历史留存 | `app/core_host/asr_boundary.py`、`app/core_host/tts_boundary.py`、TTS / ASR Hub | [语音](../specs/voice.md) |
| SakuraTTS | 整合包、推理进程、模型预加载与本地合成 | `plugins/builtin/sakura_sakuratts/` | [SakuraTTS](../specs/sakuratts.md) |
| 屏幕感知 | 手动截图、环境观察、屏幕记忆采集与反思 | `app/core_host/screen_host.py`、`plugins/builtin/sakura_screen_awareness/` | [屏幕感知](../specs/screen-awareness.md) |
| 工具与 MCP | 工具登记执行、MCP 连接、联网和浏览器能力 | `app/core_host/tools.py`、`plugins/builtin/sakura_mcp/` | [工具与 MCP](../specs/tools-mcp.md) |
| 诊断 | 操作日志、原始错误、Trace 与远程报告 | `desktop/src-tauri/src/runtime_log.rs`、`app/core_host/runtime_logging.py` | [诊断](../specs/diagnostics.md) |
| 发行与存储 | 程序交付、用户数据保留与更新 | `tools/release/`、`app/plugins/update_transaction.py` | [发行与存储](../specs/release-storage.md) |
| 在线服务 | 公开发布资料、私人控制台、诊断接收与官网 | `services/sakura/` | [在线服务](../specs/services.md) |

主仓库的 [`plugins/builtin/`](../../plugins/builtin/) 只维护[随应用发行的插件](../specs/release-storage.md#可选插件)。可选插件在各自仓库维护和发布，主仓库记录它们接入宿主所需的公共约定。

[Core 入口](../../app/core_host/server.py)装配各能力并分发请求。[初始化控制器](../../app/core_host/readiness.py)管理会话就绪和发布，[协议写入器](../../app/core_host/response_writer.py)负责响应与事件输出。[角色快照](../../app/core_host/character_snapshot.py)集中校验角色身份和构造公开数据。[回复投影](../../app/core_host/reply_projection.py)将 Assistant 的回复转换为桌面表现，包括延迟解析的控制指令。

插件宿主在 [PluginHostServices](../../app/core_host/plugin_host_services.py) 装配服务。[设置服务](../../app/core_host/settings_host.py) 管理区块和页面贡献，[字段校验](../../app/core_host/settings_fields.py)与[集合校验](../../app/core_host/settings_collections.py)可独立测试。[模型选择服务](../../app/core_host/model_slots_host.py) 管理模型目录和选择槽。共用的登记标识、回调句柄和应用状态校验见[宿主契约](../../app/core_host/plugin_host_contract.py)。

[设置页](../../desktop/frontend/settings/settings.js)维护窗口草稿，[主题编辑器](../../desktop/frontend/settings/theme-editor.js)管理单次选色与撤销，外观控件共用[滑块交互](../../desktop/frontend/settings/slider-control.js)。[语音设置](../../app/core_host/tts_settings.py)读写角色选择。[合成与录音边界](../../app/core_host/tts_boundary.py)管理段落和录音生命周期，通过 [TTS Hub 客户端](../../app/core_host/tts_hub.py)提交、等待或取消合成任务。

## 架构维护

- **新增模块时**，先对照[模块目录](#模块目录)确认职责和依赖方向，检查是否需要补充目录条目、职责说明和[静态导入规则](../../harness/architecture.yaml)。
- **架构检查失败时**，对照模块职责和相关 ADR 定位越界依赖，优先修正实现。禁止仅为通过检查而删除或放宽规则、添加例外。如果现有边界确需调整，按下一条处理。
- **改变架构边界时**，在[相关 ADR](../adr/README.md) 中说明改变的理由和代价，同步更新本页的模块关系、受影响的静态规则和[回归测试](../../tests/unit/test_architecture.py)，覆盖允许和禁止的导入。

## 静态依赖检查

运行结构图中的箭头表示调用，不能直接当作源码导入方向。例如 Assistant 可以请求模型服务，但不能导入模型插件的实现。具体边界见[静态导入规则](../../harness/architecture.yaml)，依据见[插件运行模式](../adr/process-plugin-isolation.md)和[公开 SDK](plugin-sdk.md)。

在仓库根目录用项目自带 Python 安装 [开发依赖](../../tools/requirements-dev.txt)，执行 `runtime\python.exe -m harness run architecture`。CI 的 Python 任务执行同一项检查。新增、移动源码或修改依赖时都要运行。

[检查器](../../tools/check_architecture.py)收集 Git 跟踪的文件和未忽略的新文件，解析源码引用。[架构图校验](../../tools/architecture_graph.py)只处理节点、文件归属和有向边。[architecture.yaml](../../harness/architecture.yaml) 的 `nodes` 定义节点及其内容，`edges` 单独定义允许的依赖。

1. **文件归属**。每张图内的每个受检文件必须且只能直属一个节点，包括没有导入的 Python 文件。用 `files` 列出相对仓库根目录的路径。末尾 `/` 递归匹配，末尾 `/*` 仅匹配直属文件，文件名支持 `*`。每条路径都要匹配源码，父节点的路径不能重复匹配子节点的文件。
2. **节点命名与包含关系**。节点可声明 `files`、`children` 或两者。每个声明的列表都要非空且无重复项。子节点最多有一个父节点，包含关系不能成环。每个节点有唯一标识和唯一的职责名称 `name`。标识用小写字母开头，后续可用小写字母、数字及分隔词的连字符或下划线。检查器拒绝空白、路径、重复名和常见占位词，评审时核对名称能否准确概括职责。
3. **节点依赖**。同一节点的直属文件可以相互引用。其他引用必须命中 `edges` 中的有向边，边的两端只能写节点标识。包含不授予访问权，依赖不传递。双向访问要声明两个方向。自环和重复授权会报错。

| 边的两端 | 授权范围 |
|---|---|
| 两个互不包含的节点 | 来源自身及其后代的文件可引用目标自身及其后代的文件 |
| 祖先与后代 | 祖先一端仅代表其直属文件，后代一端代表该后代及其子树。祖先必须有直属文件 |
| 同一父节点下的两个子节点 | 只影响这两棵子树，父节点的直属文件不获得授权 |

例如，桌宠的 `surface` 直接拥有画面适配代码，内部包含 `appearance` 和 `hit-test`。声明 `surface: [appearance, hit-test]` 允许适配代码调用缩放和命中计算。缩放与命中模块之间、它们对适配代码的反向引用都没有因此获准。

例如下面的节选允许每个内置插件使用公开 SDK。插件之间没有因此获得互相导入的权限。

```yaml
nodes:
  builtin-plugins: {name: 随应用发行的插件, children: [sakura_web, sakura_mcp]}
  sakura_web: {name: 联网工具, files: [plugins/builtin/sakura_web/]}
  sakura_mcp: {name: MCP工具, files: [plugins/builtin/sakura_mcp/]}
  public-sdk: {name: 公开SDK实现, files: [app/plugin_sdk/sakura_*.py]}
edges:
  builtin-plugins: [public-sdk]
```

新增节点时先选择父节点，再声明直属文件、子节点或两者，核对父节点已有的入边和出边。权限只适用于部分子节点时，把边写在对应子节点上。违规报告给出文件、行号、来源、目标和原始引用，目标 `?` 表示无法定位项目内引用。

| 范围 | 检查的直接依赖 |
|---|---|
| Python 宿主、内置插件、服务、工具和测试 | AST 中的 `import`、`from`，含相对导入、别名、函数和条件分支 |
| 桌面前端、插件前端、控制台、官网和边缘服务 | JS、TS、JSX、TSX 中的导入、转出、字面量 `import()` 和 `require()`，HTML 脚本和样式、CSS 导入、MDX 单行导入 |
| Rust 宿主、原生插件 | Cargo 本地路径依赖、`use`、可解析的模块限定路径、字面量 `#[path]` 和 `include!` |
| 安装、启动与打包 | Shell、批处理、PowerShell 中可识别的脚本文件路径 |

**引用解析**。`resolution` 提供源码路径与加载方式的信息。内置插件短名按清单入口解析，插件内的具体模块优先按实际文件归属解析。SDK 包限定名通过 `app/plugin_sdk/__init__.py` 的加载入口解析到 `sdk`，公开短名按实现文件归属解析到 `public-sdk`。运行时私有短名由 `aliases` 指定。工坊 Demo 快照按加载器实际使用的 `web_bases` 解析。

检查范围限于可静态识别的项目内直接依赖。标准库和外部包不受这份白名单管理。检查不验证所有导入能否运行，不展开宏、运行时拼接路径或动态加载，不验证服务授权、IPC 行为、数据所有权或循环依赖。部署配置、SQL、文档正文和仓库外安装的插件不在源码检查范围内。

### 给节点增加内部架构

需要独立检查某个节点的直属文件时，保留它在当前图中的名称、文件范围和对外依赖，在同一份 YAML 的顶层用 `subgraphs` 挂载子图。只指定路径时可使用下列简写。

```yaml
subgraphs:
  pet: architecture/pet.yaml
```

子图路径相对于声明它的 YAML 文件。子图使用同样的 `nodes`、`edges`，也可以继续挂载 `subgraphs`。每张图独立命名，文件路径仍相对于仓库根目录。子图完整、唯一地分配挂载节点的直属文件。已有的 `children` 仍留在当前图，子节点也可独立挂载子图。缺失子图、循环挂载、跨图引用节点名都会导致检查失败。

检查器沿共同路径向下查找，在两端首次分属不同节点的图上检查方向。例如 `pet/renderer → pet/control` 检查桌宠图的 `renderer → control`。一次运行 `architecture` 即可检查全部挂载的图，报告中的斜线标识所属层级。

需要限制跨图依赖时，按[项目图](../../harness/architecture.yaml)中的 `subgraphs.pet` 写成带 `path` 的对象。可分别声明 `incoming`（外部节点可以引用哪些内部节点）和 `outgoing`（哪些内部节点可以引用该外部节点）。声明某个方向后必须列齐该方向的外部邻居。跨图引用须同时满足上层边和对应的内部名单。例如项目允许 `pet → audio`，但 `outgoing` 中的 `audio: [voice]` 只允许语音会话直接导入音频实现。纯分组展开到成员，混合节点只代表直属文件。

### 桌宠内部架构

[app.js](../../desktop/frontend/app.js) 只调用 [bootstrap](../../desktop/frontend/pet/bootstrap.js) 的 `startPet()`。每个桌宠 WebView 持有一套模块状态。装配层依次创建控制器、连接事件、绑定角色并提交首帧，窗口卸载时释放资源。下图摘取[桌宠白名单](../../harness/architecture/pet.yaml)中的主要直接依赖，箭头从调用方指向被依赖方。省略了界面元素、桥接和诊断等共用依赖。

```mermaid
flowchart TD
    Entry["桌面入口"] --> Boot["桌宠装配"]
    Boot --> Input["输入法与发送"]
    Boot --> Appearance["外观变更"]
    Boot --> Pointer["指针与拖动"]
    Input --> Chat["对话与主动互动"]
    Chat --> Session["角色重绑与预览"]
    Chat --> Play["回复队列与分段播放"]
    Session --> State["当前角色与展示状态"]
    Session --> Play
    Play --> State
    Play --> Voice["语音会话"]
    Voice --> Audio["音频模块"]
    Play --> Text["气泡与字幕"]
    Play --> Portrait["角色画面切换"]
    Portrait --> Renderer["渲染宿主"]
    Play --> Panel["面板测量与显隐"]
    Appearance --> Preview["布局预览"]
    Preview --> Panel
    Appearance --> Scale["角色缩放"]
    Scale --> Portrait
    Portrait --> Frame["窗口与画面同步"]
    Panel --> Frame
    Pointer --> Frame
    Pointer --> Hit["命中判定"]
    Frame --> Surface["角色画面适配"]
    Surface --> Hit
```

[对话模块](../../desktop/frontend/pet/conversation.js)接收 Core 事件，通过回复队列控制何时处理下一轮。事件生效后，[播放模块](../../desktop/frontend/pet/reply-playback.js)协调等待提示、语音、字幕和动作。队列通过装配时传入的 `presentCoreEvent` 回调交还事件，角色重绑通过 `resetGeneration` 通知对话模块清理旧轮次。这两条回调都无需反向导入对话模块。

| 要解释的行为 | 谁维护状态 | 哪个结果可以生效 |
|---|---|---|
| 切换角色后，旧动作不能接管新画面 | [角色会话](../../desktop/frontend/pet/character-session.js)的 `rebindCoreGeneration` 和[渲染宿主](../../desktop/frontend/pet/renderer-host.js) | 角色会话取消旧加载、检查切换版本。角色身份改变时重建聊天展示状态，同角色重新绑定可保留已有展示状态 |
| 字幕、语音和角色动作对应同一段回复 | [回复队列](../../desktop/frontend/chat/reply-queue.js)、[打字机](../../desktop/frontend/pet/typewriter.js)与播放模块的 `onSegment` | TTS 在段落准备期间调用 `rendererHost.prepare`。开始回调核对操作 ID 和段落对象，匹配才播放动作并更新展示。打字结束后继续处理排队事件 |
| 气泡变高不会让窗口与可点击区域各用一套位置 | [布局控制器](../../desktop/frontend/pet/layout-controller.js)管理请求版本，[窗口同步模块](../../desktop/frontend/pet/window-frame.js)保存已生效的边界、缩放和锚点 | 常规布局经 `apply_pet_layout` 确认后提交。设置手势可先预览，过期回执不能覆盖较新的预览。原生应用失败时可恢复上次提交的布局 |
| 为什么同一位置有时能拖动，有时打开菜单 | [画面适配](../../desktop/frontend/pet/visual-surface.js)按角色尺寸与缩放计算命中区域，窗口同步模块持有 `currentHitRegions` | [指针分派](../../desktop/frontend/pet/pointer-events.js)调用窗口同步模块转换坐标，结合交互控件、按键和[命中类型](../../desktop/frontend/pet/hit-regions.js)分派。跨窗口穿透由原生窗口处理 |

**静态约束**。[桌宠子图](../../harness/architecture/pet.yaml)负责检查 `pet/` 内的直接引用。下列三处把协调代码直接放在父节点，便于单独约束它使用的计算逻辑。

| 节点的直属职责 | 可以直接调用的子节点 | 保留的边界 |
|---|---|---|
| `panel` 测量输入框和气泡，组织动画事务 | `layout` 计算和提交布局 | 布局算法不导入面板交互代码 |
| `renderer` 管理插件实例与播放生命周期 | `control` 规范化表现指令 | 指令解析不控制渲染器生命周期 |
| `surface` 将角色画面适配到窗口 | `appearance` 限制缩放，`hit-test` 计算命中区域 | 两者接受同一套几何输入，不能相互导入 |

项目图只允许桌面入口导入 `bootstrap`。桌宠内部禁止业务节点反向导入装配层，渲染宿主不能导入对话或播放模块。静态检查覆盖直接引用，回调时序和取消行为由前端测试验证。详见[窗口与表现](../specs/window-presentation.md)与[稳定锚点及原生命中](../adr/native-window-surface.md)。

## 一次对话如何经过各模块

```mermaid
sequenceDiagram
    participant U as 桌面或手机输入
    participant C as Core 聊天入口
    participant A as Assistant 插件
    participant H as 历史、Context、工具
    participant M as 模型提供方
    participant P as 桌面呈现与语音
    U->>C: 提交输入
    C->>C: 固定角色与历史快照，保存本轮输入
    C->>A: 开始本轮任务
    A->>H: 读取固定历史快照并采集上下文
    A->>M: 请求模型
    M-->>A: 回复或工具调用
    opt 需要工具
        A->>H: 执行工具并取得结果
        A->>M: 携带工具结果继续请求
        M-->>A: 生成回复
    end
    A-->>C: 返回本轮结果
    C->>C: 仲裁取消与完成，保存有效回复
    C-->>U: 本轮实际终态
    C-->>P: 可呈现的回复
    P->>P: 逐段准备音频与表现，再同步展示
```

Core 的正文提交与桌面播放是不同完成点。前者确认对话结果是否已保存，后者确认某段内容是否实际展示或播放。没有回复的主动观察可以正常结束；不能据此伪造一条助手回复。

屏幕插件通过 [MemoryHost](../../app/core_host/memory_host.py) 交接会话截图、读取模型绑定、写入事实和反思。[MemorySystem](../../app/storage/memory.py) 从 Timeline 还原对话与原图。用户输入提交前固定快照，Assistant 使用同一视觉对话模型。语音输入先把识别文字放回草稿，由用户发送。设置测试连接使用独立探测能力，不创建聊天记录。

## 数据与资源由谁管理

| 对象 | 主要拥有者 | 其他模块如何使用 |
|---|---|---|
| 角色包与工坊草稿 | Core 的角色与工坊服务 | 插件只解释所属资源；宿主负责发布和归档 |
| 本机角色选择与语音偏好 | 相应宿主配置或 Hub | 导入角色资源不覆盖设备使用选择 |
| 连接密钥 | 模型提供方 | 消费者取得模型引用，不复制凭据 |
| Timeline | Core | Assistant 和插件按授权只读，不另建聊天事实库 |
| 长期记忆 | 所属记忆插件 | 通过 Context、工具与设置参与业务 |
| 合成任务与推理进程 | 语音 Provider | Hub 转交任务，Core 接收结果 |
| 持久录音与临时音频副本 | Core 与各自接收者 | 桌面播放和远程传输不删除原录音 |
| 原生窗口、设备与整棵进程树 | Shell | 前端与 Core 通过现有宿主接口请求 |
| 插件配置及私有数据 | 插件 | 设置页组织展示，安装更新保留数据 |
| 公开版本资料和诊断库 | 在线服务的对应管理者 | 客户端读取发布结果或按开关发送诊断 |

各层只校验自己拥有的格式与边界，避免重复限制。模块之间的可变状态通过请求快照、角色身份和实例身份隔离，不依赖读取另一模块的内部对象。

## 设置、切换和失败的协作

- 保存字段后由其拥有者应用，界面分别展示保存和应用结果；无关插件与草稿不被重建。
- 切换角色先退役旧会话与授权，再建立新会话；模型和引擎等可复用资源继续运行。
- 插件停用或重载撤销服务及贡献，旧绑定不能自动改指向同 ID 的新实例。
- Core 失败时保留界面与原始原因，清理旧资源，由用户明确重试；结果未知的模型、工具和写操作不自动重放。
- 可选资源或诊断失败按所属步骤报告，不改变其他已经完成的业务结果。

这些取舍分别见[生命周期](../adr/explicit-lifecycle.md)、[配置归属](../adr/settings-ownership.md)、[资源所有权](../adr/media-resource-ownership.md)与[校验责任](../adr/validation-ownership.md)。

[开发接口与维护](../README.md#开发接口与维护) · [测试入口](../../harness/README.md)

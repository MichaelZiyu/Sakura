# 宿主职责与跨端验收清理

按[架构目录](../../development/architecture.md)、[桌面运行时](../../specs/desktop-runtime.md)和[对话规格](../../specs/conversation.md)核查主程序、插件、桌面、在线服务及其测试入口。保持协议和插件公开接口，避免测试依赖已移除的实现。

- [x] 复核宿主启动、对话投影、表现回放和模型统计路径，确认工坊和诊断采集仍依赖已删除的旧接口。
- [x] 分离宿主初始化、角色快照、协议写入和回复投影，清理无用状态。
- [x] 修复工坊、设置和诊断验收，复用跨端测试夹具。
- [x] 拆分合成任务和语音设置，清理旧配置和 Assistant 转发模块，合并只读数据库连接及接收端错误处理。

## 发现与决策

旧版 YAML 仍有迁移价值，保留[单向迁移](../../adr/settings-ownership.md#旧配置只用于迁移)。工坊测试桥需要保留按形态返回的结构化错误。诊断本地采集核对文件名，远程报告核对路径脱敏和错误原因。SQLite 只读连接将文件路径编码为 URI，防止含井号的目录被截断。

## 验证与结果

- 用项目 Python 运行 pytest，覆盖宿主启动和协议、角色发布、Assistant、延迟表现、语音任务、插件和配置迁移。Windows 沙箱长路径下部分夹具失败，在普通临时目录复验通过。
- `node --test desktop/frontend/tests/*.test.js` 通过 601 项。`journey-visuals-browser` 首次通过 6 项，修复测试桥后单独复验剩余的 `studio-visuals.journey.py` 通过。
- 按 [Harness 跨端诊断验收](../../../harness/README.md#跨端诊断验收)核对 ZIP。再以 `services/sakura/verify_original_errors.py --capture` 生成另一组输入，通过相同 Rust 测试后运行诊断、原始错误和支持接口测试，共通过 41 项。使用临时依赖和回环服务，Windows 未覆盖 POSIX 文件权限位。
- `runtime\python.exe -m harness run architecture` 和 `runtime\python.exe -m harness run docs` 检查依赖和链接。未运行整套发行打包或真实声卡测试。

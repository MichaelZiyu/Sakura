# 整理插件宿主职责

按[模块目录](../../development/architecture.md#模块目录)和[设置规格](../../specs/settings.md)，保留现有插件协议和架构节点。入口为 `app/core_host/plugin_host_services.py`。

- [x] 核对服务装配、登记、快照读取及卸载路径。区块注销后仍能按同名区块找到旧集合及 surface。
- [x] 同名重建测试先复现旧 surface 残留。改为由区块实例持有 surface 与集合，旧注销请求无法移除新贡献。分离设置、模型选择和共用校验，移除无效状态与空清理方法，角色服务自行管理工坊授权。
- [x] 运行相关单元测试、集成测试、架构与文档检查。

## 验证

使用项目 Python 运行以下命令。Windows 沙箱临时路径过长，pytest 在普通系统临时目录下完成，352 项通过。诊断脚本的 `--capture` 模式在隔离目录输出 6 条记录，未运行后续 Rust 和在线服务链路。

```powershell
runtime\python.exe -m pytest -q tests/unit/test_plugin_settings_collections.py tests/unit/test_plugin_settings_contract.py tests/unit/test_plugin_settings_media.py tests/unit/test_plugin_settings_apply.py tests/integration/test_plugin_settings_pages.py tests/unit/test_model_provider_profiles.py tests/unit/test_plugin_character_generation.py tests/unit/test_core_host_provider_settings.py tests/unit/test_plugin_runtime_v4.py tests/unit/test_sakuratts_plugin.py tests/unit/test_context_host_contract.py tests/unit/test_core_host_tools.py tests/unit/test_tool_artifact_delivery.py tests/unit/test_speech_host.py tests/integration/test_visual_plugin_boundary.py
runtime\python.exe -m harness run architecture
runtime\python.exe -m harness run docs
```

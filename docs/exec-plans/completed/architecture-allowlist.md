# 全仓静态依赖白名单

## 验收
以 [架构约定](../../development/architecture.md) 为依据，用明确的源码归属与允许依赖替换禁止列表。覆盖桌面、插件、在线服务、基础设施、工具和测试。新增未归属源码及未授权项目内引用均应失败。

## 进度
- [x] 盘点源码和现有六项约束。区分 SDK 短名、服务端 app.py 和 Cargo 的 ASR 原生依赖。
- [x] 在 tools/check_architecture.py 和 harness/architecture.yaml 实现跨语言规则。
- [x] 补充正反例，运行 architecture、单元测试和 docs，核对检查范围。

## 决策与结果
按模块单向授权，内置插件分别归属，SDK 公开短名和宿主内部路径分开处理。工坊快照采用加载器的实际基准目录，服务验收脚本和 Rust 日志测试单独授权。检查范围与局限见[静态依赖检查](../../development/architecture.md#静态依赖检查)。两个旧验收入口的导入问题见[技术债务](../tech-debt-tracker.md)。

使用项目自带 Python 运行 `-m harness run architecture`，811 个文件无违规。`-m pytest -q tests/unit/test_architecture.py tests/unit/test_harness_runner.py` 通过 47 项。未执行远程 CI 或完整业务旅程。
文档链接检查 `-m harness run docs` 通过，0 个错误。`git diff --check` 通过。

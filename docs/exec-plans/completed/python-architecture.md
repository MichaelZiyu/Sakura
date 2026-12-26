# Python 静态依赖检查

## 目标与验收

扫描宿主和内置插件的实际依赖，对照[模块职责](../../development/architecture.md#模块目录)与[插件隔离决策](../../adr/process-plugin-isolation.md)。让开发者和 CI 运行同一项检查，能从违规报告找到具体源码和依据。

## 扫描与决策

- [x] 基于 `fb9d989d` 扫描 113 个宿主文件和 53 个内置插件文件。Core Host 使用配置、存储、插件运行时和 SDK，未发现宿主直接导入内置插件实现。
- [x] 存储层使用共享日志和 SDK 数据契约。配置与插件运行时分别复用资源路径校验和配置读取，未将整个目录间的双向引用判为违规。在线服务的 `verify_original_errors.py` 是跨端验收脚本，首批规则仅约束本地代码对服务端源码的依赖方向。
- [x] 首次检查定位到 `sakura_web/web.py` 的一处宿主内部回退导入。宿主通过 `app/plugin_sdk/__init__.py` 提供公开模块路径，子进程通过 `plugin_runner_v4.py` 提供。移除回退，保留公开导入。
- [x] 接入 [Harness 和 CI](../../development/architecture.md#静态依赖检查)，增加规则回归用例。

## 验证结果

`python -m harness run architecture` 覆盖 166 个文件，修复后无违规。检查器、Harness、Web 插件、代理和加固回归共 54 项通过。两项代理测试因 Windows 沙箱临时目录过长，改用常规临时目录复核通过。未运行远程 CI。

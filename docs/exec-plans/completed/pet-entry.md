# 桌宠入口按职责拆分

保留原有启动、取消和窗口交互行为。将 [app.js](../../../desktop/frontend/app.js) 的业务编排收进具名节点，明确桌宠内部的直接依赖并检查反向引用。依据见[桌宠内部架构](../../development/architecture.md#桌宠内部架构)。

- [x] 核对共享状态、启动顺序与清理路径。
- [x] 拆出桌宠协调模块及静态边界，保持现有功能。
- [x] 验证前端行为、跨节点反例和文档。

## 发现与决策

入口原先同时持有角色、回复与窗口状态，文件内调用无法由导入检查区分。拆出业务模块后，装配层传入队列发布和换角重置回调，项目图按方向限定桌宠与外部节点的连接。

## 验证与结果

- `runtime\python.exe -m harness run architecture` 通过，桌宠 41 个文件、34 个节点，零违规。
- `runtime\python.exe -m pytest -q tests/unit/test_architecture.py tests/unit/test_harness_runner.py` 通过 106 项，覆盖反向引用、跨图限制和桌宠依赖环。
- `node --test desktop/frontend/tests/*.test.js` 通过 600 项。
- `runtime\python.exe -m harness run journey-pet-entry` 在 Edge 通过，覆盖启动、缩放、拖动请求、对话、换角和卸载。使用模拟桥接和测试渲染器，未验证真实窗口、模型和音频设备。

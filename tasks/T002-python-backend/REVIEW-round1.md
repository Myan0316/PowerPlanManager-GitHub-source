# T002 第一轮验收：REWORK

独立验证：56 项 Python 测试、6 组前端测试、diff check 通过。真实只读对照 /query 133 项、/qh 144 项的字段和只读判断全部一致。但存在以下必须修复的兼容缺陷。

## R01 计划动作返回契约
operations.execute copy/rename/import 返回内部小写 id/name/active，TASK 明确要求 Id/Name/IsActive；management.js 使用 result.value.Id/Name，导入后选中和提示会错误。请在业务边界恢复旧结构；delete value 也应为备份路径（旧 Remove-ManagedPowerPlan 返回 backup），不是 None。加入实际字段契约断言，不能只检查 backup。保持 list_plans 小写契约。

## R02 无分组属性注册表路径与 Missing 类型
独立真实只读对照 evidence/visibility-parity-detail.json 表明 5 个无分组设置旧版能读取 DWord Value=2，新版 Snapshot=null 报节点不存在。检查旧版无分组设置直接位于 PowerSettings 下的特殊路径，并兼容实现。另无 Attributes 值的节点应 Kind=Missing 而非 None。测试模拟真实注册表路径，修复后对照 visibility-legacy.json 的 entries/records/invalid，要求内容一致（允许排序不同），不能只比较条目数量。只允许注册表读取，禁止真实写入。

## R03 布尔参数拒绝隐式转换
export overwrite 当前 bool("false") 为 True，可能越过调用者的覆盖意图；snapshot hidden 同样隐式转换。显式校验布尔参数，省略时按 False，非法类型拒绝，并测试错误值在调用业务函数前被拒绝。

以上修复交给 dsh，范围和禁令沿用 TASK v1。更新 IMPLEMENTATION.md，修正此前将 5 个无分组节点读失败视为旧版行为的结论。完成必要测试后停止，待 Codex 复验。

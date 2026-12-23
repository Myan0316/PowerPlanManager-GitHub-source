# 5C：单个自有子进程优先级控制契约

这一步只交付可测试的 Python 控制器，**不是可用的 Windows 调节功能**。唯一允许的方向是将自有测试子进程由 `Normal` 调低到 `BelowNormal`，然后可显式恢复原来的 `Normal`。已有 `BelowNormal`、无法确认的优先级、外部目标和高／实时优先级不在控制范围内。没有进程搜索、按 PID 打开、跨进程规则、后台监视、亲和性、提权、持久化或外部 Agent/API/GUI 入口。

## 受信调用边界

1. 受信本机启动者先获得并持有一个自有子进程的句柄，调用 `ProcessPriorityController(port, identity)`。`ProcessIdentity` 为 PID 和创建标记，必须在同一已保留句柄上证明；不能从任意 PID、名称、前端数据或进程列表重开另一句柄。端口须用**同一**对象读取、写入和读回，句柄始终由启动者负责管理。端口遇到退出、受保护、拒绝、无法证明身份或值时不得修改；这些状态不能伪装为已验证。
2. `preview_apply()` 只读，返回原值、新值及存活 15 秒的一次性修订号。收到明确的本机交互后，调用者才能构造 `ApplyConfirmation(revision, "APPLY BELOW_NORMAL")` 交给 `apply()`。修订号用于绑定当次预览，不是授权凭据，不能暴露为远程控制接口。控制器在条件写入前再次验证存活、精确身份、当前值和时效，成功则再次读回目标值。
3. 仅一次经读回确认的调低操作可获得 `preview_restore()`；再明确输入 `RESTORE NORMAL`，交由 `RestoreConfirmation` / `restore()`。退出、PID 复用、外部值已变化、权限拒绝和状态不明都不触发恢复。已派发但结果未知或读回不一致只报告 `unknown`，结束此轮，不重试、不盲目回滚。无隐式或后台恢复。

## 原生接入限制

`RetainedPriorityPort` 要求 `write_if_current(expected, wanted)` 能在变更边界实质保证当前值和存活身份仍匹配；无此证据则不实现写端口。独立 `GetPriorityClass` + `SetPriorityClass` 之间可能发生外部改值，应用内的锁仅能防止本控制器的重复调用。Microsoft 的 [`SetPriorityClass`](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-setpriorityclass) 签名只有进程句柄和新优先级，没有预期旧值参数；`PROCESS_SET_INFORMATION` 权限也不提供独占。可以用 [`GetProcessTimes`](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes) 查询创建标记，但这不能解决竞态。只在可验证拥有目标和所有写入口的隔离场景，重新设计并审查正式原生写端口；不能以“写后读到目标”为不覆盖外部值的证据。控制器不声称能识别与原值相同且没有观测到的外部改动历史。

## 验证

`python -m unittest discover -s tests/python -p test_process_priority.py` 使用模拟优先级值核对原值、条件写和读回，数量精确到调用和改值次数，覆盖恢复期间改值、身份替换、防重放、受保护、未知读回和本机确认时效。实际启动的无害临时子进程只验证原持有对象真实退出后不尝试恢复；没有调用 Windows 原生写接口，也不代表调度收益、Windows 权限或真实进程控制得到验证。

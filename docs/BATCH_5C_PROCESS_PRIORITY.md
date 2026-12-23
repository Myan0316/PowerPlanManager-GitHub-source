# 5C：单个自有子进程优先级控制契约

这一步只交付可测试的 Python 控制器，**不是可用的 Windows 调节功能**。唯一允许的方向是将自有测试子进程由 `Normal` 调低到 `BelowNormal`，然后可显式恢复原来的 `Normal`。已有 `BelowNormal`、无法确认的优先级、外部目标和高／实时优先级不在控制范围内。没有进程搜索、按 PID 打开、跨进程规则、后台监视、亲和性、提权、持久化或外部 Agent/API/GUI 入口。

## 受信调用边界

1. 受信本机启动者先获得并持有一个自有子进程的句柄，调用 `ProcessPriorityController(port, identity)`。`ProcessIdentity` 为 PID 和创建标记，必须在同一已保留句柄上证明；不能从任意 PID、名称、前端数据或进程列表重开另一句柄。端口须用**同一**对象读取、写入和读回，句柄始终由启动者负责管理。端口遇到退出、受保护、拒绝、无法证明身份或值时不得修改；这些状态不能伪装为已验证。
2. `preview_apply()` 只读，返回原值、新值及存活 15 秒的一次性修订号。收到明确的本机交互后，调用者才能构造 `ApplyConfirmation(revision, "APPLY BELOW_NORMAL")` 交给 `apply()`。修订号用于绑定当次预览，不是授权凭据，不能暴露为远程控制接口。控制器在条件写入前再次验证存活、精确身份、当前值和时效，成功则再次读回目标值。
3. 仅一次经读回确认的调低操作可获得 `preview_restore()`；再明确输入 `RESTORE NORMAL`，交由 `RestoreConfirmation` / `restore()`。退出、PID 复用、外部值已变化、权限拒绝和状态不明都不触发恢复。已派发但结果未知或读回不一致只报告 `unknown`，结束此轮，不重试、不盲目回滚。无隐式或后台恢复。

## 原生接入限制

`RetainedPriorityPort` 要求 `write_if_current(expected, wanted)` 能在变更边界实质保证当前值和存活身份仍匹配；无此证据则不实现写端口。独立 `GetPriorityClass` + `SetPriorityClass` 之间可能发生外部改值，应用内的锁仅能防止本控制器的重复调用。Microsoft 的 [`SetPriorityClass`](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-setpriorityclass) 签名只有进程句柄和新优先级，没有预期旧值参数；`PROCESS_SET_INFORMATION` 权限也不提供独占。可以用 [`GetProcessTimes`](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes) 查询创建标记，但这不能解决竞态。只在可验证拥有目标和所有写入口的隔离场景，重新设计并审查正式原生写端口；不能以“写后读到目标”为不覆盖外部值的证据。控制器不声称能识别与原值相同且没有观测到的外部改动历史。

## 验证

`python -m unittest discover -s tests/python -p test_process_priority.py` 使用模拟优先级值核对原值、条件写和读回，数量精确到调用和改值次数，覆盖恢复期间改值、身份替换、防重放、受保护、未知读回和本机确认时效。该控制器套件中的实际子进程只验证原持有对象真实退出后不尝试恢复，不调用 Windows 原生写接口。

### 单独的 Windows CI 原生测试

`test_process_priority_windows.py` 随现有构建的 `test_*.py` 发现。原生写入用例默认跳过，即使在 [GitHub 托管 Windows x64](https://docs.github.com/en/actions/reference/workflows-and-actions/variables) 也需要该构建步骤显式设置 `PPM_CI_OWNED_PRIORITY_TEST=1`，同时满足托管标签和 64 位 Python 等条件。这些环境标记是显式测试开关，不是运行环境的安全认证。没有修改 workflow 或启用桌面功能。

测试用 [`CreateProcessW`](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessw) 启动一个 `Normal` Python 空闲子进程，由 [`PROC_THREAD_ATTRIBUTE_JOB_LIST`](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute) 在创建时纳入匿名、不可继承、活动进程最多一个的 [关闭即终止 Job](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_limit_information)。[另行确认 Job 成员身份](https://learn.microsoft.com/en-us/windows/win32/api/jobapi/nf-jobapi-isprocessinjob)，再验证本次随机启动标记和子进程 PID。若 runner 原有 Job 不允许此约束，失败并不降级到无约束启动。

只在未更换的启动句柄上核对存活、PID、创建时间、原生 `Normal`、改写后 `BelowNormal` 和恢复后 `Normal`。[GetPriorityClass](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getpriorityclass) / [SetPriorityClass](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-setpriorityclass) 不请求提权，也不按 PID 打开。失败时不盲目恢复。即使直接终止失败，仍尝试关闭唯一 Job 句柄，然后有限等待 5 秒，超时才在同一进程句柄再等 35 秒；只有确认退出才显式释放进程句柄。若子进程执行了 Python 代码，它也会在空闲 30 秒后自行退出，但验收不依赖计时器一定启动。关闭 Job 失败、持续超时或无法确认句柄信号都不能报通过。

这个原生测试控制的是唯一协作写入方，**不是外部竞争、PID 复用、标准用户审批或正式产品写入的原生证据**。Linux 运行只验证启动证明、测试边界和模拟读回。现有构建不逐个打印用例状态，以准确提交的 Windows 构建日志中的 `PPM_NATIVE_PRIORITY_CI_PASS` 为准；只有读回两次且子进程退出、句柄关闭后才打印，不把 `skipped` 当作通过。

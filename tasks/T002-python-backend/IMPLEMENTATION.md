# T002 Python 后端业务迁移 · 实施报告

- 状态：**待 Codex 复验**（R01–R03 返工完成）
- 任务单：`tasks/T002-python-backend/TASK.md` v1
- 验收反馈：`tasks/T002-python-backend/REVIEW.md` 的 R01、R02、R03
- 基线：`ed3871b7339a8b18757f18fd325a3fee9cc33883` + 派发时工作区
- 实现范围：`src/core/`、`src/desktop/operations.py`、`tests/python/`、`README.md`、本报告
- 未修改：`TASK.md`、`REVIEW.md`、`src/web/`、`tests/web/`、旧 PS1/C#、构建发布脚本、依赖配置
- 未创建其他执行者；未安装依赖；未提交、推送或发布；未执行真实电源/注册表/外观写入

## 1. 实施结果

新版桌面的业务 action 全部由 Python 实现，`desktop.operations.execute` 不再启动 PowerShell，也不再引用 `operations.ps1`、`PowerPlan.Core.ps1` 或 `PowerPlan.UI.ps1`。保留现有 `{value, backup}` 返回结构和前端数据结构。

| 模块 | 内容 |
| --- | --- |
| `core/system.py` | 使用 `%SystemRoot%\System32\powercfg.exe` 绝对路径、参数列表、`CREATE_NO_WINDOW`、15 秒超时、非零退出与权限提示；无 shell 拼接 |
| `core/validation.py` | 严格 GUID、uint32/十进制输入、名称长度与控制字符校验 |
| `core/paths.py` | `LOCALAPPDATA\PowerPlanManager` 路径、`.pow` 路径/ADS/NUL/大小校验 |
| `core/power_plans.py` | 保留 `list_plans`/`activate`/`timeouts` 调用兼容；新增活动计划解析 |
| `core/plans.py` | 计划查询、复制、改名、删除、备份、导出、导入；备份前后复核、删除后复核、部分完成提示 |
| `core/settings.py` | `/query`、`/qh` 中英文解析、元数据只读判定、范围/步长/枚举校验、备份后冲突检查、逐侧写入读回与定向回滚 |
| `core/visibility.py` | 分类/设置节点分别读取、仅清 bit0、命名 mutex、Prepared/Applied/Restored 记录、路径/机器/字段/冲突校验与读回 |
| `core/appearance.py` | Mode/Accent 白名单、损坏/超大回退、临时文件原子替换 |
| `desktop/operations.py` | 全部 action 路由、参数必填校验、每次调用独立 `backup`、未知 action 拒绝 |
| `tests/python/` | 62 个标准库 unittest，mock 命令/注册表/原生写入，临时目录数据根 |
| `README.md` | 更新 Python 迁移状态、测试命令；PyInstaller 示例移除 PS1 资源；明确未完成提权/打包/真机写入验收 |

### 本轮返工（REVIEW R01–R03）

- **R01 计划动作返回契约**：`copy/rename/import` 在 `desktop.operations` 边界映射为旧结构 `Id`/`Name`/`IsActive`；`delete` 的 `value` 与 `backup` 均为本次备份路径。`core.power_plans.list_plans` 继续返回小写 `id`/`name`/`active`/`timeouts`，未改变前端首页契约。
- **R02 无分组属性路径**：无分组 GUID `fea3413e-...` 的设置直接读取 `PowerSettings\<SettingId>`，不再错误读取 `PowerSettings\<GroupId>\<SettingId>`；分类入口仍直接返回 `Missing`。无 `Attributes` 值时 `Kind` 固定为 `Missing`，不再返回 `None`。
- **R03 布尔参数**：`overwrite`、`hidden` 仅接受显式 JSON 布尔值；省略为 `False`，字符串/数字/`null` 等非法类型在调用业务函数前拒绝。

## 2. 验收标准对应

- **AC01**：`copy/rename/delete/export/import/snapshot/save/visibility/reveal/restoreVisibility/appearance/setAppearance` 均有 Python 路径；代码检索确认 `src/**/*.py` 无 `powershell`/`pwsh`/`operations.ps1`/旧 Core/UI 脚本引用；未知 action 与缺少参数在 `execute` 拒绝。`copy/rename/import` 返回 `Id/Name/IsActive`，`delete` 返回备份路径，`list_plans` 保持小写列表契约；字段契约有独立断言。
- **AC02**：`core/system.py` 使用绝对路径、参数列表、隐藏窗口和超时；`tests/python/test_system.py` 验证中文/引号/空格参数、非零退出权限提示、超时、NUL 拒绝。GUID/名称校验见 `tests/python/test_plans.py`、`test_settings.py`。
- **AC03**：复制生成新 GUID 且不自动启用；改名/删除在备份前后复核目标名称，删除前后检查活动/最后计划并读回确认；复制/导入失败提示新 GUID 且不自动删除未知状态计划。
- **AC04**：导出/备份保留 `.pow`、16B–64MiB 校验、目录/ADS/NUL 拒绝、覆盖确认、临时文件发布；备份失败在写入前抛出。`tests/python/test_plans.py` 覆盖覆盖保护、空导出、缺失/截断/失败导入。
- **AC05**：中英文设置解析、范围/步长/枚举、AC/DC、SettingsError、重复 GUID、重复字段、缺失值、歧义枚举和缺失枚举名称均保持只读或拒绝；实机只读解析见第 3 节。
- **AC06**：`save` 重新读取实际元数据并核对前端基线；冲突→校验→备份→写入前再次核对→AC/DC 逐侧写入与读回；失败只回滚本次尝试且仍等于目标值的字段；恢复后核对并报告备份；仅当活动计划仍是目标时刷新。测试覆盖备份失败、备份期间冲突、AC 失败、DC 失败回滚、外部 AC 改动不被覆盖、静默写入失败。
- **AC07**：显示属性按分类/设置节点分别读取，仅清 bit0；无分组设置使用 `PowerSettings\<SettingId>` 特殊路径，无 `Attributes` 节点返回 `Kind=Missing`；跨进程 `Local\PowerPlanManager.Visibility` mutex；Prepared 先落盘；恢复校验目录、大小、Schema、Machine、GUID、uint32、Before/After、Phase；拒绝外部冲突、跨机器、重复恢复；读回确认后更新阶段。测试覆盖高位保留、分组入口、备份失败、写入拒绝/读回失败、篡改记录及真实注册表路径模拟。
- **AC08**：外观 Mode/Accent 白名单、默认回退、损坏/超大文件回退、临时文件原子替换；测试覆盖损坏、超大、非法选项与往返保存。
- **AC09**：新增 62 个测试覆盖正常调用与非法参数、备份失败阻止写入、备份期间冲突、部分写入失败恢复、外部改动不回滚、隐藏位保留/恢复冲突、偏好损坏、未知 action、R01 字段契约、R02 注册表路径/Missing、R03 非法布尔值。现有前端测试保持通过。实机只读核对完成。

## 3. 验证证据

| 检查 | 结果 |
| --- | --- |
| `python -m unittest discover -s tests/python -p "test_*.py"` | `Ran 62 tests`，`OK`，退出码 0 |
| `node tests/web/t001-ui-flow.test.mjs` | 6 项 `PASS`，`T001 UI flow tests passed.`，退出码 0 |
| `git diff --check` | 退出码 0；仅有已有文件的 LF→CRLF 提示，无空白错误 |
| `python -m compileall -q src/core src/desktop tests/python` | 成功，退出码 0 |
| 只读实机查询 | 退出码 0；`list_plans` 4 个计划；活动计划 `/query` 解析 133 项、`/qh` 解析 144 项，`SettingsError` 均为空；`visibility_data` 返回 164 个条目、0 条记录、0 个无效文件、0 个条目错误 |
| R02 只读对照 | 与 `evidence/visibility-legacy.json` 的 `entries`/`records`/`invalid` 完全一致：164/0/0；按 Key 比较无缺失、无新增、字段差异 0 |
| R01/R03 契约测试 | `test_operations.py` 与 `test_plans.py` 断言 `Id/Name/IsActive`、`delete.value==backup`、`list_plans` 小写字段，以及字符串/数字/`None`/列表布尔参数在业务函数调用前被拒绝 |
| 基线保留 | 前端 5 个文件、`tests/web` 2 个文件、旧 `PowerPlan.Core.ps1`/`PowerPlan.UI.ps1`/`operations.ps1`、`api.py`、`main.py` 的 SHA-256 均与 `baseline-hashes.json` 一致 |

只读实机查询仅执行 `/list`、`/query`、`/qh` 和注册表读取；未调用 `/setactive`、`/setacvalueindex`、`/setdcvalueindex`、`/duplicatescheme`、`/changename`、`/delete`、`/import`、`/export`，未调用 `PowerWriteSettingAttributes`，未写入外观文件。

## 4. 最终文件哈希（SHA-256）

| 文件 | SHA-256 |
| --- | --- |
| `README.md` | `6f5b7dd623db2dba278d594962e7c41a04fb57c8f9273a2968b0cac9de042f35` |
| `src/core/power_plans.py` | `54bc1e0571dc04d4e335050b5bbb4b7fbd014ba817fd8dc5ba192798c8e341bf` |
| `src/core/system.py` | `c72de9742e9d8f085022d32469693ee92c573fe4284a606b925b415b564b8baf` |
| `src/core/validation.py` | `30dc676f8265d8c2129c90ee8907025409b592c506adedcffe6b9684c20bec81` |
| `src/core/paths.py` | `ba206a7c30da64ab8cd877fbca48471f51222765cfa84e5d6d5f4bfaf24f5718` |
| `src/core/plans.py` | `6abc603c2a023561762b0c802534beb254c3792a507103f4588f3131d2eb2bbc` |
| `src/core/settings.py` | `f762d564dd06951d32c6c0f502f3ba8a1f541e60c6448b288d8bf8f906e0324e` |
| `src/core/visibility.py` | `7c216fd128220346c788ed06161213031e17c254f31d97a8e7794223dd989057` |
| `src/core/appearance.py` | `6f337ef4348226347796be7760f96942a8dd390bb3ddc8721363cc129111fb78` |
| `src/desktop/operations.py` | `4dde06d592d90dc4ffcc78d9d799b00f0743e91d470a24eef9be3abd62b379fb` |
| `tests/python/support.py` | `b621f60036ac084ecacdf29b2006067377560162822a5179392d93a3a896ba5d` |
| `tests/python/test_operations.py` | `7b15823c2c3e6b8d294719653f7c4efc8f0e1d541660ea18b28aeff898239ca4` |
| `tests/python/test_plans.py` | `cbb08f9d6a47d10c9aa2b05a120d02b5bbedde17af43f59fe53acf2a4ea8778b` |
| `tests/python/test_settings.py` | `66cd76b98aa8e01c9534749edafc7cfd1eeb23afaa0b83f88a75dc74dedf262c` |
| `tests/python/test_system.py` | `7cde935023ab5fcc8c7c3d4923f1808b00fe29011ae273da5b2cf75f00cc8718` |
| `tests/python/test_visibility.py` | `bfbb161c5a979becff6d5263fe03121845e9c78075e55bf4e560c78f706f63c4` |

## 5. 未验证范围与限制

- 未执行任何真实电源计划写入、计划复制/改名/删除、`.pow` 实际导入导出、显示属性写入或外观文件写入；相关成功/失败路径均由 mock 验证。
- 未验证按需提权、UAC 取消/拒绝、真实权限不足、命令超时后的系统实际状态。
- 未验证 WebView2/pywebview 集成、窗口布局、DPI 缩放、键盘焦点与打包 EXE；`src/desktop/api.py` 和 `src/desktop/window.py` 未改动。
- 未验证非中文/英文的 `powercfg` 输出；只解析中文和英文，其他语言按设计保持只读。
- 未验证多显示器、不同 Windows 版本/架构、真实硬件是否提供全部隐藏节点。
- R02 已用本机只读数据与 `visibility-legacy.json` 做全量对照；未覆盖其他机器的注册表布局差异。

## 6. 备注

- 本次没有接口或范围变更；`PlanApi` 公开方法、action 白名单及前端数据结构保持原样。R01 是在 `desktop.operations` 边界恢复旧计划对象字段，不改变 `list_plans` 的小写列表契约。
- 旧 PowerShell/WinForms 入口和旧测试仍保留，仅作对照；新版 Python 运行路径不依赖它们。
- R01–R03 已完成必要测试与只读对照；完成后不再修改代码，等待 Codex 复验。

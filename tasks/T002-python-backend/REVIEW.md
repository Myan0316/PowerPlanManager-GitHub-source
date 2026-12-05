# T002 验收：PASS（Python 业务迁移阶段）

Codex 独立验收，2026-12-03。实现由 dsh 完成，session-ea4e0261-3e9d-463a-ad66-f674ff1aea09 两轮均 exit 0、final.reason.kind=completed。第一轮缺陷及返工依据保存在 REVIEW-round1.md。

## 结论与版本

AC01–AC09 在本任务限定的代码审查、模拟写入和实机只读验证范围内通过。新版运行无 PowerShell 业务执行路径；计划操作、参数解析/保存、备份与恢复、隐藏属性及外观偏好已接入 Python。尚不能据此宣称最终软件交付通过。

未提交工作区的准确验收版本见 evidence/accepted-hashes.json（SHA256）；基线 HEAD ed3871b7339a8b18757f18fd325a3fee9cc33883 加 baseline-hashes.json。基线中前端及旧 PS1/C# 文件均未被 T002 改动。

## 独立证据

- python -X utf8 -m unittest discover -s tests/python -p 'test_*.py'：62 项通过，退出 0。
- node tests/web/t001-ui-flow.test.mjs：6 组通过，退出 0。
- git diff --check：退出 0，只有换行格式提示。
- /query 133 项、/qh 144 项：GUID、名称、范围、步长、枚举、AC/DC 及只读判断与旧版一致；见 evidence/codex-parity.json。此文件 visibilityEqual=false 属第一轮发现，已由下项最终结果替代。
- 最终 visibility 164 项：按 Key 比较 entries 全字段、records、invalid 全部一致；见 evidence/codex-final-visibility-parity.json。
- Python 源码搜索没有 powershell/pwsh/.ps1 执行引用。

## 缺陷关闭

R01：业务计划结果恢复 Id/Name/IsActive，列表保留小写；delete.value 恢复备份路径；已有字段契约测试。
R02：无分组设置读取 PowerSettings 直接子节点；缺失 Attributes 返回 Missing。5 个错误节点已消除，最终真实数据全部匹配。
R03：overwrite/hidden 显式布尔校验，非法类型在业务调用前拒绝。

## 验收范围和限制

模拟测试覆盖非法输入、备份失败、冲突、部分写入回滚、外部变化不覆盖、写后核对、隐藏属性位与恢复冲突、外观损坏和路由契约。没有执行真实电源/注册表写入；未验证写权限、UAC、原生 WebView2、DPI、打包和无 Python 环境启动。T003 按需授权、T004 便携包及最终真实流程回归仍待完成；T001 原生界面检查仍保留。

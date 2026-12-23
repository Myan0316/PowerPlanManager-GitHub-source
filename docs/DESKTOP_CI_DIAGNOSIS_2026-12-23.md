# 独立桌面 CI 故障复核 · 2026-12-23

比较 main 的 [e4d59da 桌面任务](https://github.com/Myan0316/PowerPlanManager-GitHub-source/actions/runs/51231054168/job/158247498241) 及 [c8ce787 桌面任务](https://github.com/Myan0316/PowerPlanManager-GitHub-source/actions/runs/51226232716/job/158231942011)，读取对应的[验收证据](https://github.com/Myan0316/PowerPlanManager-GitHub-source/actions/runs/51231054168/artifacts/17619888615)和[对照证据](https://github.com/Myan0316/PowerPlanManager-GitHub-source/actions/runs/51226232716/artifacts/17618159127)。核对报告同一次运行的便携 ZIP 摘要；没有改测试、运行新任务、操作实际设备。

- **首个失败**：两次都在第 1 轮等待本应用通知区图标，自动规则关闭，0/20。通知区与溢出面板可以枚举，但对应用标题和前缀的匹配数均为 0。打包版 WebView 与设置界面此前通过，测试电源计划已恢复且未留副本。
- **独立对照**：同一登录会话中，独立 Win32 控件调用 Shell 注册返回 false，后续窗口清理确认；源码 WinForms 图标对象有提示和菜单，三次检查均未确认 Shell 图标矩形。这是 Windows Server 2025 托管镜像的结果，两轮均为 Explorer 高完整性、被测应用中完整性。
- **不作过度结论**：0 匹配不说明屏幕上必定没有图标；打包版没有独立的 Shell 矩形证据或截图。Shell 注册前提、图标本身和 UI 自动化选择器是不同的检查，不把此结果称为产品故障定论、已通过或用户实机结果。
- **最短区分测试**：获准的普通 Windows 桌面会话中，用同账号、同完整性、原校验和便携包，先单独核对控制图标是否注册且有 Shell 矩形。若失败，记录环境阻塞并停止；若通过，跑一轮打包版并核对实际图标和 UIA 匹配。图标存在而 UIA 不匹配才查选择器；只有同会话控制正常且应用图标确实不出现才优先查注册或打包。定位后按原 20 轮门槛复验，不缩减验收。

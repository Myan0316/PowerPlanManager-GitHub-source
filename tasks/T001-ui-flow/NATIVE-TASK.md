# T001 收尾任务：可视缺陷修复与原生容器验证

- 日期：2026-12-04；状态：READY（dsh 认证用途待确认）；对应 TASK v1，不放宽验收标准。
- Codex 验收；dsh 实现；工作目录：C:/Users/陈彦铮/Documents/GitHub/PowerPlanManager-GitHub-source。
- 基线：T002 evidence/accepted-hashes.json 的 35 个文件均无变化；保留全部已有未提交工作。

## R04：短窗口分类文字重叠（AC02/AC08）

Codex 目视检查发现 evidence/desktop-default.png 和 125pct-css-equivalent.png 中，长 GUID 分类文字溢出自身按钮，与上下分类重叠。src/web/styles.css 的 category-nav 使用 flex column + max-height，子按钮默认 flex-shrink:1，需验证并修复该原因；setting-list 同样检查多行名称与分组标题，不要只修截图中的特例。保持分类滚动与窄屏横向换行。至少用真实浏览器或 WebView2 的文字区域/按钮区域检查防止回归，不能只检查容器无横向溢出或静态 CSS 字符串。

## 原生验证

在 tests/web/ 新增精简可重复的 Python WebView2 验收脚本，使用 .local/venv/Scripts/python.exe（pywebview==6.2.1 尚未安装成功；先报告该环境限制，脚本可先交付）。载入 src/web/index.html 和真实 JS/CSS，通过 Python mock bridge 提供多分类、长 GUID 回退、多行名称、只读项和隐藏属性记录。禁止真实电源/注册表/用户偏好写入。

用 evaluate_js 和事件同步验证分类/搜索/空状态、AC/DC、两项草稿、隐藏管理返回、失败保存与单项保存，窗口尺寸1000x700、940x620、420x460。有界等待，保存 JSON 和主页/高级/隐藏/窄窗截图到 evidence/native/。失败退出非零并清理自己的窗口。

记录 renderer、WebView2 版本、窗口 DPI、JS devicePixelRatio。可以补 WebView2 ZoomFactor 125%/150%，但必须标记为浏览器缩放，不能冒充 Windows DPI。不得修改用户 Windows 显示缩放、注册表或系统设置。可用原生 CapturePreviewAsync 截图，不新增测试框架或永久调试端口。若 dsh 沙箱拒绝启动 GUI，交付脚本及精确命令，由 Codex 独立运行；不得绕过沙箱。

主要动作应可滚动到达，不要求小窗口一屏展示全部内容；新增检查必须能识别上述分类文字溢出。

## 范围与交付

允许：src/web/ 必要修复、tests/web/、tasks/T001-ui-flow/IMPLEMENTATION-native.md、evidence/native/。禁止改 TASK/REVIEW/本任务、T002 后端、构建与依赖配置。需要超范围先报告。不得提交/推送，不创建其他执行者，不切换模型或路由。

报告修改、命令/退出码、已验证与未验证、最终 SHA256；完成后停止修改，状态为待 Codex 验收。


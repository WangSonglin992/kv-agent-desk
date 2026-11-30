# Changelog

## 0.10.7

- Accept passive Gemini quota updates from a user-started Antigravity CLI's Status Line. Display a discreet login reminder only when the CLI reports authentication.
- Keep desktop task events and today's Token totals independent from the CLI quota feed.

## 0.10.6

- Read Gemini quota from the visible Antigravity desktop usage panel. Retain the last reliable values when the panel closes.
- Support desktop task status from lifecycle hooks and count today's Tokens from timestamped local usage records. Keep automatic CLI launches disabled.

## 0.10.5

- Remove automatic Antigravity CLI calls that could open a browser when the CLI login had expired. Keep the last reliable dashboard data when the desktop telemetry connection is unavailable.

## 0.10.4

- Restore Antigravity's Gemini quota refresh through the official read-only CLI when the running desktop client no longer exposes the legacy local authentication flag. Track quota freshness separately from retained desktop activity and Token usage.

## 0.10.3

- Reflow the cluster panel into evenly spaced rows with fixed 20px text, bold node headings, CPU/GPU columns and a separate memory row.
- Show two-character allocation states: green 空闲, yellow 负载 and red 忙碌, with larger status dots; faults and unknown data remain neutral.
- Retain GPU-free visibility, stable element IDs, local configuration and saved layouts.

## 0.10.2

- Use one shared resource font size across all four cluster nodes, regardless of GPU presence; fit long numbers and constrained layouts as a group.
- Keep GPU-free rows hidden, CPU allocation colors, stable element IDs and saved appearance overrides.

## 0.10.1

- Hide GPU rows for nodes confirmed to have no GPUs, and enlarge all cluster text, including GPU nodes, status labels and update timestamps, across all three themes.
- Color node status by allocated CPU: below 40% green, from 40% to below 70% yellow, and 70% or more red; unavailable or invalid states remain neutral.
- Preserve existing layout element IDs, saved styles and cluster settings.

## 0.10.0

- Add an optional four-node Slurm resource panel in place of the two balance cards, with CPU, allocated memory, GPU totals and successful data timestamp.
- Add persistent SSH-alias and refresh settings, defaulting to 60 seconds with 15–3600 second choices, plus throttled manual refresh.
- Keep node collection asynchronous and read-only, restore a host-scoped last-good cache, and preserve account mode and existing layouts.

## 0.9.0

- Add 25–300% mascot scaling to the visual layout inspector and proportional four-corner drag handles with the opposite corner fixed.
- Save per-mascot scale with layout profiles; retain legacy 100% defaults, multi-selection percentage edits, reset and cancellation behavior.
- Correct preview pointer coordinates under CSS zoom while preserving ordinary movement, text styling and business data.

## 0.8.1

- Enlarge the Agent characters from 64 to 144 pixels and reserve a dedicated portrait area.
- Reflow the status, task summary, subscription details, Token totals and quota reset dates to keep the three themes readable.
- Repack the original artwork at 192 pixels per frame for sharper large portraits, preserving existing profile IDs and saved appearance records.

## 0.8.0

- Replace the three Agent status spinners with local animated chibi mascots, with separate idle, working and busy frame sequences.
- Keep status labels, stale-data behavior, theme support and existing layout overrides; fall back to the original indicator when an atlas is unavailable.
- Include all three transparent sprite sheets in source, wheel and Windows release packages without changing account collectors.

## 0.7.5

- Let Setup own shortcut creation and validated removal, avoiding a second PowerShell shortcut process during installation.
- Return a failed Setup exit code if saving installation options fails.

## 0.7.4

- Preserve Setup shortcut/startup task choices across reinstalls; remove `checkedonce` and retain prior selections.
- Cover default-on install/reinstall and explicit opt-out/reinstall cases with a four-stage regression matrix.
- Release CI exposed a timeout in the remaining runtime shortcut helper during opt-out; no Release was published. Keep the tag.

## 0.7.3

- Release the Windows Setup wizard defaulting to `D:\APP\KV-Agent-Desk`, with shortcut and startup selected by default.
- Persist the selected install path in `%USERPROFILE%\.kv-agent-desk\installation.ini`; upgrades use that registration and preserve independent user data.
- Remove the application desktop shortcut using Inno `[Icons]` uninstall logging, avoiding a PowerShell/COM subprocess in uninstall.

## 0.7.2

- Setup uninstall CI timed out during PowerShell/COM shortcut deletion; no Release was published. Keep the tag.

## 0.7.1

- Shortcut path normalization CI had one failed assertion and one skip; no Release was published. Keep the tag.

## 0.7.0

- Windows TEMP fixture path protection produced CI false positives; no Release was published. Keep the tag.

## 0.6.2

- 修复从 Windows 打包宿主启动与从桌面 Explorer 启动时，AppData 重定向导致读取不同配置的问题。Windows 用户数据统一放在 `%USERPROFILE%\.kv-agent-desk`。
- 自动迁移普通 LocalAppData 和 Codex 隔离目录内的旧设置、套餐、样式及缓存；保留旧文件并先创建迁移备份，现有目标文件不覆盖。
- 桌面快捷方式与自启动命令明确绑定同一用户数据目录，旧版默认数据目录参数会自动迁移到新位置。

## 0.6.1

- 修复登录自启动时本地配置暂不可读后一直停留在默认样式的问题：保留保存的选择，每 5 秒重试恢复设置、套餐资料和自定义样式。
- Windows 使用系统 LocalAppData 目录接口，自启动命令明确指定绝对数据目录，避免登录环境和工作目录差异。
- 临时读取失败保留上次有效设置与样式；读取未成功时阻止用默认值覆盖现有配置，并记录不含内容和路径的错误类别。

## 0.6.0

- Windows EXE 默认安装到当前用户的固定应用目录，并创建或修复桌面快捷方式；新版本沿用相同入口。
- 安装或更新前备份设置、订阅资料和所有自定义布局，程序替换与本地数据目录分离；不覆盖已保存副本。
- 已安装版本后台自动检查稳定版本，校验 EXE 的 SHA-256 后交接安装；关闭应用会取消未完成的更新检查或下载。
- 提供自动更新开关和“检查并更新”按钮；手动操作不受自动检查间隔限制。
- 更新优先使用随版本发布的公共清单，不需要 GitHub 登录或 API Key；无法联网或校验失败时继续运行当前版本。
- 新增 `--portable` 保留便携运行方式，演示、源码和专用端口不触发自动安装或程序更新。

## 0.5.0

- 新增可视布局编辑：点击预览选择文字、图标、图形或整张卡片，Ctrl 多选后可拖动、方向键微调或输入 X/Y。
- 支持左/中/右、顶/中/底对齐，以及三个及以上对象的水平、垂直等距分布；移动采用整数像素，父子对象不会重复位移。
- 文字可分别设置字号、本机字体、颜色、加粗和斜体；多选文字可一起调整。
- 草稿预览与实际屏幕输出分开；支持重置所选、撤销草稿、取消、另存及保存并应用。内置样式编辑时自动保存副本。
- 元素样式随 JSON 模板导入、导出和重启恢复。旧版本模板继续兼容；模板只接受样式属性，不能修改显示内容或数据绑定。
- 文字、Logo、图形和卡片使用固定语义标识；选框元数据不包含真实显示文字、账号、用量或字体文件路径。

## 0.4.4

- 接入 Antigravity 本机真实任务状态：父级任务运行、忙碌或取消中时计数，完成后恢复可信的空闲与 0 个任务；跨窗口去重。
- 任务状态约每 2 秒刷新，与 60 秒一次的订阅额度查询分开。
- 新增后台 15 秒刷新一次的 Antigravity 生成用量元数据查询，读取输入、输出和缓存 Token；缓存单列，不重复加入输入加输出的合计。
- 当前接口缺少可靠的逐次生成时间，Antigravity 用量标为“累计 TOKENS”，不将跨日会话累计冒充今日消耗。
- 所有 Token 元数据请求关闭消息正文；未知状态、接口失败与不完整结果继续保留最近可信显示。

## 0.4.3

- 三套 UI 在暂无任务数或 Token 用量时显示 `0`；已有可信历史继续保留，数据来源的未知标记不变。
- 放大套餐标题及内容、额度和重置时间、品牌名称、DeepSeek 余额说明，并调整间距。

## 0.4.2

- 三套 UI 的官方 Logo 按 Agent 名称的实际字形居中对齐。
- Token 数字统一使用 K / M / B 单位，修复等宽字体缺少中文字形时出现的方框或问号。
- Antigravity 使用与其它 Agent 一致的任务、Token、周额度及双窗口布局。
- 从本机 Antigravity 共享摘要读取 Gemini 的 5 小时和周额度及重置时间，排除 Claude/GPT 额度组；未知任务数与 Token 显示 `—`。
- 缺少或无法识别的额度窗口保留最近可信值并提示检查更新，不从逐模型数据猜测周期。

## 0.4.1

- 来源暂未更新时，保留最近可信任务数对应的忙碌颜色和动画，并继续显示低调的更新提示。

## 0.4.0

- 新增 Aurora 极光、Paper 纸感，与经典深色在应用内切换并记住选择。
- 新增本机 JSON UI 导入、样式模板导出和独立演示缩略图。
- 三套样式均显示官方 OpenAI/ChatGPT、GLM、Google 与 DeepSeek 标志。
- 工作状态加入旋转指示；可靠任务数严格超过 3 个时显示红色“忙碌”并加快旋转。
- 动画帧与数据采集分开，切换 UI 不额外查询账户；启动恢复与当前 UI 匹配的缓存画面。

## 0.3.1

- 修正额度重置时间测试的时区比较，支持 UTC 和本地时区的等价时间。
- 公开构建增加打包后 EXE 的隔离演示检查。

## 0.3.0

- 首次公开发布 Windows 托盘应用及 KV 9.16 USB 屏幕输出。
- Codex、ZCode 本地工作状态、正在进行的任务数、今日 Token 和额度窗口。
- Antigravity 本机服务的模型额度及重置时间；未知字段保持未知。
- 两个 DeepSeek 余额槽位，仅从本机环境变量读取密钥。
- 本地套餐信息填写、最后可信数据保留、低调的过期提示。
- 上次画面恢复、开机自启、方向与软件亮度设置。
- 无 5 小时限额的 ChatGPT 账户可手动选择始终显示 100%；默认读取实际窗口。
- 公开构建只包含源码与公共静态资源，不包含账户配置、运行缓存或真实截图。

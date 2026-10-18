# 技术设计：XOR 画布 AI 选图案

> 2026-08-04 双钻讨论收敛。原始问题见 [README.md](README.md)，依赖与许可证见 [DEPENDENCIES.md](DEPENDENCIES.md)。

2026-08-05 拆分设计方案文档。

## 一、背景与决策

### 问题定义

画布 512×512，8×8=64 个区域，每区一个整数参数 `a ∈ [-64, 63]`（128 种取值），图案是 `(dx^dy) & a` 的纯函数，负值只换黑白。参数空间 128^64 ≈ 10^134，暴力搜索不可能。

**核心问题：** 让一个纯文本 LLM 为这个纯函数图像选择参数。难点不在"画"（画是确定的纯函数），而在**评价闭环**——AI 看不见图，评价信号断链，它不知道下一步往哪改。

多次讨论，目前的结论：
1. "模拟点击"是伪命题：点击是人的接口（点→看→判断→再点），AI 的接口是文字/JSON。真正的问题是 AI 能否复现"看→想→改"评价循环。
2. 已经不用指标：AI 先想清楚图案意图，选值后用 view_region 回显的图案描述核对是否一致。v1 曾用代码指标（黑白平衡度）代替"看"，实测 AI 刷指标（Vibe Coding用的AI称之为“作弊解”），2026-08-07 已从 AI 目标中移除（见"指标 v1 的去留"）。
3. 图案可以用文字描述（见"图案语义字典"），AI 不用看图也能推理。

拆成三个子问题：**描述**（图案语义文字化，见 pattern_description.md）、**评价**（2026-08-07 起为意图自检，无量化目标）、**闭环**（function-calling 逐格点击 + view_region 回显核对 + evaluate 看进度）。

### 关键决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| 交互粒度 | 逐格点击（set_region/evaluate） | 最忠实于"模拟点击"；与 test-agent 的 move/view 同构，主循环可整体复用 |
| 评价闭环 | 意图自检（生成范式）：描述→选值→view_region 回显核对 | 忠于原始问题"根据图案描述选图案"，无需量化目标 |
| 图案描述 | pattern_description.md（手写参考，运行时读入系统提示词）+ pattern_desc.py 程序化描述 | 单一来源，AI 拿到详细图案语义后自行设计 |
| 指标 | 无（黑白平衡度 2026-08-25 已完全移除） | v1 曾作 AI 目标，实测刷指标作弊（见下），2026-08-07 移除 AI 目标；2026-08-25 删除快照记录与前端展示 |
| 种子约束 | 保留（用户给 1 个初始值，AI 填其余；区域编号 `--seed-index` 0-63，默认 0） | 忠于原始问题 |
| 决策可视化 | 实时网页（stdlib http.server + SSE 推送 + 原生 JS） | 零新框架、零 CDN；思考/快照到达即推（2026-08-25 由 1 秒轮询升级为 SSE，轮询降为兜底） |
| 技术栈 | Python | 复用 test-agent 的 agent.py/logger.py/tools.py 模式 |
| 运行代码位置 | 根目录（上游参考 test-agent-src 已删除，改用上游链接 [minimal-agent](https://github.com/qp91mn64/minimal-agent)） | 导入/运行简单，来源边界清晰，依赖记账不混淆 |

## 二、整体架构

**一句话**：DeepSeek API ↔ `agent.py` 主循环 → `tools.py` 工具分派 → `xor_world.py`（状态/渲染）→ `output/` 快照 + SSE 推送 → `web/index.html` 实时渲染。

```
AI（DeepSeek function calling）
   │ ① 调用工具（set_region / view_region / evaluate）
   ▼
agent.py 主循环 ──执行──▶ tools.py 分派 ──▶ xor_world.py（改 grid / 渲染）
   │                        │
   │ ② 每步 snapshot()       └── 返回结果文本 ──▶ 回填 messages，进入下一轮
   ▼
output/<运行ID>/state.json   # 每次运行独立文件夹（秒精度时间戳，同秒冲突加字母）
   │ ③ SSE 推送（/events：思考 delta 与快照到达即推；web 3s 低频轮询兜底）
   ▼
web/index.html（画布 / 参数示意图 / 决策过程：思考+点击）
```

模块职责：

| 模块 | 职责 |
|---|---|
| `agent.py` | 主循环：API 调用、assistant_message 回填、终止条件、成功判定；内嵌 stdlib HTTP 服务 |
| `tools.py` | 工具 schema（发给模型）与 execute_tool 执行分派 |
| `xor_world.py` | 世界：网格状态、numpy 渲染、种子锁定、快照 |
| `pattern_desc.py` | 图案语义单一来源：读 pattern_description.md + 单值程序化描述 |
| `logger.py` | 时间戳日志（复用 test-agent，MIT） |
| `web/index.html` | EventSource 订阅 /events 实时渲染（原生 JS，无框架；3s 轮询兜底） |
| `tests/selftest.py` | 离线自测（不依赖 API，交付前必跑） |

## 三、关键机制

### 工具协议与主循环

工具（schema 见 tools.py）：

| 工具 | 参数 | 作用 | 对应 maze |
|---|---|---|---|
| `set_region` | index(0-63), value(-64..63) | 点一个区域，设定参数值（种子区域锁定；非种子区域每个最多成功设定 3 次） | move |
| `view_region` | index | 查看区域当前值和图案描述 | view(局部) |
| `evaluate` | 无 | 返回整幅画布进度（已设定/未设定区域数） | view(整体) |

主循环（流式）：AI 调用工具 → 执行 → 结果文本回填 messages → 循环，直到 AI 不再调用工具或触达终止条件。每次工具调用后写一份快照到 `output/<运行ID>/state.json`（每次运行独立文件夹，历史运行不被覆盖）。模型可能一次请求返回多个工具调用（批量并行，实测一轮 16~31 个，或者一轮填满 63 格）；点击按轮次（round）记录。

**每轮记录（`xor_world.record_round`，可视化唯一权威来源）**：一轮（= 一次 API 请求）的全部工具执行完后，把该轮的 `reasoning`（完整思考）、`content`（模型正文输出，末轮的正文即最终总结）、`calls`（**按调用顺序**的工具调用列表 `{name, args, result}`）、`tools`（由 calls 派生的次数统计，供组头概览）、`clicks`（本轮成功点击数）追加进 `state["rounds"]` 并快照。**思考不随点击保存**：只查看（`view_region`）/只评估（`evaluate`）/只输出总结的轮次没有 set_region 点击，若把思考挂在点击条目上，这些轮次的思考在任何地方都不会落盘、界面上会静默消失（2026-10-17 修复的 bug 根因，实测 3 份真实日志各有 3~4 轮中招、第 1 轮 5~8 万字符思考全丢）。**工具结果也必须落盘**：真实运行里工具结果是模型下一步决策的直接依据（终端同步打印），原来它只进日志文件、不进 state，网页于是看不到"结果"，时序上就永远对不上（2026-10-17 用户实测反馈后补上）。

终止条件（仅第一条可调：`--rounds`，其余为代码常量）：
- 最多 N 次循环（一次循环 = 一次 API 请求，默认 30，`--rounds`）
- 连续 3 次无效点击（越界 / 超范围 / 种子区域；常量 MAX_INVALID）
- AI 直接输出文字不再调用工具
- 工具调用总数上限 240 次（含 set_region / view_region / evaluate；常量 MAX_TOOL_CALLS）

不设总点击上限，点击数量由"单格最多 3 次成功设定"（`xor_world.MAX_SET_PER_REGION`，即首次 + 2 次调整）和工具调用上限兜底：最多 63 × 3 = 189 次点击，落在 240 次之内。第 4 次设定同一格会被拒绝，返回文本**不带 `Invalid` 前缀**（它表示"用尽"而非参数错误，不能被连续无效点击计数，否则连撞 3 次上限会误终止）。原来"总点击 64 次（`--clicks`）"与"允许调整"直接冲突：2026-08-25 实测一次运行先用 1~4 号格验证负值语义、再按正式设计回改 3 格，64 次点击只覆盖 61 格就提前终止（见 context-log/2026-10-17_重复点击提前终止.md）。

成功判定不看模型输出，看画布状态：已点击的非种子区域数 == 63 即成功（覆盖率）。口径：未设定一律按"未点击过"统计（`unset_regions()` 以点击轨迹为准，成功判定与 evaluate 一致）——grid 初始全 0，0 既是纯黑图案也是未点击的初始态，刻意设 a=0（纯黑）算已设定，否则"刻意选纯黑"会被误报成未设定。

### 图案语义字典

来源：手写参考文档 [pattern_description.md](pattern_description.md)（低/高三位感知描述、叠加规则、组合建议），运行时由 `pattern_desc.pattern_doc()` 读入并嵌入系统提示词；`pattern_desc.pattern_description(a)` 提供单值的程序化描述（工具返回用），两者口径一致。核心事实：
- 每个区域值 `a` 决定 `(dx^dy) & a` 的图案（白格 = (dx^dy)&a != 0）；**单个位 2^k → 2^k×2^k 棋盘格**。
- a=0 纯黑；a=1 是 1px 细棋盘格（50% 黑）；a=2 是 2×2 块棋盘；a=4 是 4×4 块棋盘。
- 多位置位 = 各棋盘格的**白格并集**（黑格变少）；a=63（全位）黑格只剩主对角线，约 98% 白——不是最密。
- 负值 = 反色版（对应 ~a 的图案，黑白互换）；a=-1 全白。

### 指标 v1 的去留（2026-08-07）

v1 曾以黑白平衡度 `1 - |黑像素占比 - 0.5| × 2`（渲染后数像素，精确）作为 AI 的优化目标，为的是给"评价闭环"一个可量化的信号。**已知坑（诚实记录）**：单指标存在作弊解——任一单一位值（1/2/4/8/16/32，黑白各半）即可满分。2026-08-05 实测证实：两轮运行均以 1.000 满分收尾，产出图案单调（"1,2,4,8,16,32 循环渐变"和"大片 a=1 + 单个 15"）。

这与原始问题（"根据图案描述选图案"）相悖：AI 不是在选图案，而是在刷分数。2026-08-07 回到生成范式：指标不再是 AI 目标，`evaluate` 只报进度。2026-08-25 决策：意图自检范式下黑白平衡度是噪音（AI 不关心它、也不反映绘画质量），`metric()`/`metric_history` 与前端曲线卡片、状态栏数字一并删除；`black_ratio()` 保留，仅作 selftest 的渲染正确性验证（全 a=1 黑占比应为 0.5）。

### 实时可视化

**架构一句话**：agent 每走一步把状态落盘到 `output/<运行ID>/state.json`（JSON，每次运行独立文件夹）并广播 SSE 事件（`/events` 长连接），`web/index.html` 用 EventSource 订阅实时渲染；中间只有一个标准库 HTTP 服务，无框架、无 CDN、无 WebSocket。

**服务端（agent.py，标准库实现）**
- `start_server()`：`socketserver.ThreadingTCPServer` 子类（`allow_reuse_address=False`，Windows 端口复用坑：必须显式关闭，否则固定端口 fallback 永不触发、与占用者共存，见 context-log）+ `SimpleHTTPRequestHandler`（`directory=BASE`，BASE=脚本所在目录，不依赖 cwd，防止从系统盘启动暴露目录）。固定绑定 `127.0.0.1`，端口默认固定 8765（被占时自动 fallback 随机并打印实际端口），`--port` 可覆盖（0=随机）；后台守护线程运行。
- 路径白名单：`/` 或 `/index.html` 改写为 `/web/index.html`；只放行 `/web/` 与 `/output/` 前缀的文件，以 `/` 结尾的目录请求一律 404（不列目录、不枚举文件），其余路径一律 404——所以 `/output/state.json`、`/output/reasoning_live.json` 可直接 fetch（这两个固定 URL 由服务端映射到**当前运行文件夹** `output/<运行ID>/` 下的同名文件，见下），而 `.env`、`*.py` 等根目录文件不可达。
- 运行产物按运行分文件夹（2026-09-01 起）：`init_run_dir()` 在启动时（`main()` 与 `sim_agent.py` 回放均走此函数）创建 `output/<时间戳>/`，秒精度 `%Y%m%d_%H%M%S`（与日志命名 `xor_agent_*.log` 同款），**同秒冲突自动加字母 a/b/…**（`os.mkdir` 原子创建 + `FileExistsError` 后 `_next_letter` 递增重试，两个进程同秒启动也各拿唯一文件夹）。`state.json` 与渲染图 `state.png`（每次工具调用后覆盖写本运行文件夹内）及流式思考中间文件 `reasoning_live.json` 都在该文件夹内——历史运行不被覆盖；`output/` 根目录不落任何实时文件，只含各次运行的文件夹。
- 敏感文件拒绝（白名单之外的第二道防线）：`.env` 等点文件、`*.log`、`probe_*`/`_` 前缀的探针临时脚本一律返回 404，防止密钥/日志被本机 HTTP 下载（`_is_sensitive_path`）。`do_GET` 先 `unquote` 再 `normpath` 再检查，URL 编码的路径穿越（`%2e%2e`=`.`/`..`、`%2eenv`=`.env`、嵌套 `%252e`）与含 ASCII 控制字符（`%00`/`%0a`）的路径同样 404（实测可下载 `.env`，见 context-log/2026-08-22_HTTP路径穿越密钥泄露.md）。
- 自动打开浏览器：启动后 `webbrowser.open(url)`（`--no-open` 可关），避免思考流把网址刷出视野。
- `xor_world.snapshot(out_dir)`：**每次工具调用后、以及每轮结束时**写 `output/<运行ID>/state.json`（含 grid、seed_index、seed_value、clicks（每条含 index、value、prev、round）、rounds（按轮决策记录：round、reasoning、content、calls（工具调用与结果，按顺序）、tools、clicks）、status、final_reason、model（API 返回的模型别名））与 `state.png`（同一画布状态的 512×512 灰度渲染图，numpy `render()` + PIL 存盘，随快照覆盖写、运行结束即最终画布，供后台存档/离线查看）。前端不读此图——按 grid 在 canvas 复刻 `(dx^dy)&a` 渲染（与原始作品 Interactive Drawing XOR.html 一致）。启动时先做一次初始快照。`model` 只存别名（如 `deepseek-flash`）：API 响应没有版本字段，精确版本只在官方更新日志/价格页，写死版本号会静默过期。
- 无密钥不退出：启动后若 `.env` 未配置 `DEEPSEEK_API_KEY`，不报错退出——`state["status"]` 置为 `no_key` 并快照，网页显示配置引导（复制 env.example 填 key）；主线程每 2 秒重读 `.env`，检测到密钥后 `status` 恢复 `running` 并自动开始运行（无需重启）。不能在这里直接 `SystemExit`：进程退出会杀死服务线程，浏览器只剩一个连不上的死页面。
- 流式实时思考：API 调用用 `stream=True`，思考增量（reasoning_content）实时打印到控制台、原子写当前运行文件夹内 `reasoning_live.json`（`{round, reasoning}`，web 兜底轮询用）并 SSE 广播 `reasoning` 事件（`{round, reasoning}` 全文，前端即时显示）；该文件只承载"当前轮正在流出的思考"，下一轮的 delta 到达即被覆盖，运行结束删除——**每轮思考的正式存档在 `state.rounds`**（`xor_world.record_round`，一轮一条，见 §三 主循环），所以实时文件被覆盖/删除不会丢信息。流式仅改变传输方式，不改变 token 计费，无额外成本。
- SSE 推送（2026-08-25 新增，见 context-log/2026-08-25_SSE实时推送.md）：`/events` 端点返回 `text/event-stream` 长连接（`_Handler.protocol_version="HTTP/1.1"`，HTTP/1.1 才有标准 keep-alive 流）。每连接一个 `queue.Queue` + 专属线程阻塞消费，空闲 15s 发注释行心跳；`_sse_broadcast` 向所有连接广播事件，广播前丢弃队列旧事件只留最新（快照语义，中间版本丢弃无妨）。推送事件两类：`reasoning`（思考全文，`write_reasoning_live` 每个 delta 触发；运行结束/API 失败时 `clear_reasoning_live` 推 `{round:-1}`）与 `state`（state 全量，`snap()` 快照后触发，含按轮记录）。轮次正常结束时**不**清 `reasoning_live`：该轮记录先随 `state` 落盘广播，前端实时组由正式记录接管；提前清文件会让进行中那一轮的流式思考在界面上被抹掉。浏览器关闭/刷新连接时写失败即移除连接，不影响主循环；`daemon_threads=True` 保证 SSE 长连接线程不阻塞进程退出。

**客户端（web/index.html，原生 JS）**
- 主通道是 `EventSource('/events')` 长连接（SSE）：`reasoning` 事件（`{round, reasoning}`）更新进行中轮思考全文，`state` 事件（state 全量）整体重渲染，两者合并为一张卡（2026-08-24 布局定稿：一张卡优于"实时思考+轨迹"两张卡，见 context-log）。渲染经 `requestAnimationFrame` 合并（delta 频率高于 60fps 时只渲染最新状态）。`setInterval(tick, 3000)` 低频兜底轮询（EventSource 断线自动重连，重连间隙靠轮询保证最终一致）；页面加载先 fetch 一次全量（SSE 无历史事件）。`fetch` 一律带 `{cache:'no-store'}`（HTML 响应头也 `Cache-Control: no-store`，浏览器缓存旧版页面会让前端修复不生效——实测多次踩坑）。
- 状态栏：`状态 · 模型 · 点击 N 次 · 已覆盖 X/63 格 · 结束原因`。模型只显示 API 返回的别名（`state.model`，如 `deepseek-flash`），不显示版本号——响应里没有版本字段，写死版本号会静默过期（2026-10-18 实测，见 context-log/2026-10-18_模型元数据实测与显示.md）。状态栏下方一行提示：模型名称不等于精确版本；精确版本请查阅模型提供商的说明文档。提示语不点名提供商，换模型测试（如 MiMo）时不会误标。不单独显示“提供商”：当前 `base_url` 写死为 DeepSeek，API 也不返回 provider 字段；从 `base_url` 推断在代理/聚合场景会出错，以后支持多提供商再把它做成配置项。
- 时间线：**按真实发生的时间顺序线性显示**，每轮依次是「轮次标题（`第 N 轮 · 格数 · 工具统计`）→ 该轮思考 → 点击轨迹（紧凑一行 `#49→43(原0) #50→27(原0) …`）→ 该轮模型正文」，**全部轮次都渲染、不截断**。完整参数与结果留在 `state.rounds[].calls`（state.json）里按需查看。
- 实时思考显示：`reasoning` 事件**直接显示思考全文**——agent 每次收到 API 思考 delta 就广播一次，前端即时显示，显示速度与终端（控制台实时打印）一致。流式期间时间线结构不变，前端只把最新全文写进进行中组 `#live-why` 文本节点（避免每个 delta 重建整棵时间线）；轮次落盘、新点击、新轮次出现才重建。
- 智能跟随滚动（2026-08-25，方向感知 + 按钮兜底，见 context-log/2026-08-25_滚动跟随修复.md）：向上滚动且距底 ≥ 40px（PAUSE_DIST）→ 暂停跟随，内容照常追加不打扰；向下滚动且距底 < 150px（RESUME_DIST）→ 自动恢复跟随（方向感知，避免"内容持续追加、底部移动"时差一点够不到底；单一阈值放大会导致翻历史时被误拉回，故暂停/恢复阈值分离）；暂停时时间线右下角浮现「↓ 回到底部」按钮，点击必回底并恢复跟随。
- 渲染三块：当前画布（`<canvas id="canvas-main" width="512" height="512">`，前端按 grid 复刻 `(dx^dy)&a` 逐像素渲染——每区 64×64，负值 mask 写 `-a-1`（numpy 语义，JS 的 `~a` 是 32 位补码不能直接用）；参数示意图（canvas 2D，每格灰度 = 该区白像素占比——只取决于参数二进制 1 个数 k：ratio=(64−2^(6−k))/64，负值取补（128 值暴力遍历校验一致）；文字黑/白随底明暗、种子格边框随之切换；原「热力图」色相隐喻已弃用，2026-08-28 定稿，见 context-log/2026-08-28_参数格显示方案测试.md）；**AI 决策过程：思考 + 点击**（一张卡，见上条分组口径；思考与正文均经 `esc()` 转义防 HTML 注入）。

**为什么用"SSE 推送"而不是高频轮询**（2026-08-25 决策）：1 秒轮询把思考 delta 累积成"一段段蹦"，观感远不如终端逐字实时；SSE（EventSource）是浏览器原生单向推送（服务器→浏览器，本场景浏览器不发数据，无需 WebSocket 的双向能力），stdlib `http.server` 可实现。文件轮询降为 3s 兜底：EventSource 断线自动重连，重连间隙靠轮询保证最终一致。

**地址与端口（唯一约定）**：HTTP 服务固定绑定 `127.0.0.1`（本机回环地址；访问 URL 一律用 `127.0.0.1`，不用 `localhost` 字样），端口默认固定 **8765**（避开 8123 等知名端口；被占时自动 fallback 随机并打印实际端口），`--port` 可覆盖（0=随机）。控制台打印的访问地址格式固定为 `http://127.0.0.1:<port>/`，并在启动后自动打开浏览器（`--no-open` 关闭）。v1 仅支持本机浏览器访问，不绑 `0.0.0.0`、不做跨设备方案。

## 四、实验设计与扩展

### 基线对照

生成范式下没有量化目标，random 对照不能靠数值比较，改为人工评价。原始画布作品 Interactive Drawing XOR.html，改用随机初始化 grid，打开之后直接保存图片，徒手比较即可，不需要单独脚本。

### 后续扩展点

1. 支持输入一个主题，AI按照主题创作。
2. 批量提交模式（set_regions 一次改多个区域）。

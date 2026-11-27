# 技术设计：XOR 画布 AI 选图案

> 2026-08-04 双钻讨论收敛；2026-11-27 按现状重写简化。
> 原始问题见 [README.md](README.md)，界面见 [UI_DESIGN.md](UI_DESIGN.md)，依赖与许可证见 [DEPENDENCIES.md](DEPENDENCIES.md)。

## 一、问题与决策

### 问题

画布 512×512，8×8=64 个区域，每区一个参数 `a ∈ [-64, 63]`（128 种取值）。图案是 `(dx^dy) & a` 的纯函数，负值只换黑白。参数空间 128^64 ≈ 10^134，暴力搜索不可能。

核心问题：**让纯文本 LLM 为这个纯函数图像选参数**。难点不在“画”（画是确定的），而在评价闭环——AI 看不见图，怎么知道下一步往哪改。

### 方案

1. **逐格点击**：`set_region` 一次设一个区域；`view_region` 回显该区域的图案描述；`evaluate` 报整幅进度。对应原始作品的“点→看→判断→再点”。
2. **图案文字化**：`pattern_description.md` 给模型完整的图案语义，工具返回单值描述；AI 不用看图也能推理。
3. **意图自检**：AI 先想清楚要什么图案，选值后用 `view_region` 核对；不一致就调整（每格最多 3 次）。不用量化指标。

### 关键决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| 交互粒度 | 逐格 `set_region` / `view_region` / `evaluate` | 贴近原始点击；与 minimal-agent 的 move/view 同构 |
| 评价闭环 | 意图自检（描述→选值→回显核对） | 忠于“按图案描述选图案”，无需量化目标 |
| 图案描述 | `pattern_description.md` + `pattern_desc.py` | 手写参考与程序化描述共用一套口径 |
| 指标 | 无 | v1 单指标可刷分，见下 |
| 种子 | 保留 1 个初始值，AI 填其余 63 格 | 忠于原始问题 |
| 可视化 | 标准库 HTTP + SSE + 原生 JS | 零框架、零 CDN |
| 技术栈 | Python + OpenAI SDK | 复用 minimal-agent 的主循环骨架 |
| 代码位置 | 仓库根目录 | 导入/运行简单 |

### 为什么没有量化指标

v1 用黑白平衡度 `1 - |黑像素占比 - 0.5| × 2` 作为 AI 目标。任一单一位值（1/2/4/…/32）都能满分；2026-08-05 实测两轮均以 1.000 收尾，图案单调。2026-08-07 移除 AI 目标；2026-08-25 删除指标代码与前端展示。`black_ratio()` 只保留给 selftest 验证渲染（全 a=1 时黑占比应为 0.5）。详见 [2026-08-05_real-run-result](context-log/2026-08-05_real-run-result.md)。

## 二、整体架构

### 数据流

```
AI（DeepSeek function calling）
  │ ① 工具调用
  ▼
agent.py 主循环 ──▶ tools.py 分派 ──▶ xor_world.py（改 grid / 渲染）
  │ ② 每步 snapshot
  ▼
output/<运行ID>/（state.json / state.png / reasoning_live.json / 日志）
  │ ③ SSE /events（reasoning、state）；web 3s 轮询兜底
  ▼
web/index.html（画布、悬停参数提示、主题卡、创作过程）
```

### 模块职责

| 模块 | 职责 |
|---|---|
| `agent.py` | 主循环、API 调用、终止条件、内嵌 HTTP 服务、SSE |
| `tools.py` | 工具 schema 与执行分派 |
| `xor_world.py` | 网格状态、渲染、点击轨迹、按轮记录、快照 |
| `pattern_desc.py` | 图案语义：读 `pattern_description.md` + 单值描述 |
| `theme.py` | 最终总结 → 主题字段的唯一解析入口 |
| `logger.py` | 时间戳日志（复用 minimal-agent，MIT） |
| `web/index.html` | 实时页：EventSource + 3s 轮询兜底；结构与交互见 UI 文档 |
| `tests/` | 离线自测、假 Agent、回放、时间线检查、主题测试 |

### 一次运行

`output/<运行ID>/` 用秒精度 `%Y%m%d_%H%M%S`，同秒冲突自动加 `a/b/…`（`os.makedirs` + 重试）。一次运行的全部产物都在这个目录：

- `state.json`：`grid` / `seed_index` / `seed_value` / `clicks` / `rounds` / `status` / `final_reason` / `model` / `theme`。
- `state.png`：当前画布的 512×512 灰度渲染图，供离线查看；前端不读。
- `reasoning_live.json`：当前轮正在流出的思考；下一轮覆盖，运行结束删除；正式存档在 `state.rounds`。
- `xor_agent_*.log`：完整日志（思考、工具调用、结果、输出）；结尾的“日志已保存”行路径相对项目根目录。

`state.model` 只存 API 返回的别名（如 `deepseek-flash`）；响应里没有版本字段，写死版本号会静默过期。`status` 取 `running` / `no_key` / `success` / `incomplete`。

## 三、关键机制

### 工具与主循环

| 工具 | 参数 | 作用 |
|---|---|---|
| `set_region` | `index` 0-63，`value` -64..63 | 设定一个区域（种子区域锁定；非种子每格最多成功设定 3 次，首次 + 2 次调整） |
| `view_region` | `index` | 查看当前值与图案描述，可用于核对 |
| `evaluate` | 无 | 返回已设定/未设定区域数；不提供量化指标 |

参数在工具边界校验：缺键、非整数、类型不对一律返回 `Invalid: …`，不抛异常。

主循环：

- 一次循环 = 一次 API 请求（流式）。模型可能一轮返回多个工具调用（批量并行，实测 16~31 个，甚至一轮填满 63 格）。
- 每个工具调用按顺序执行，结果回填 `messages`，进入下一次请求；每次调用后 `snap()`（写 state + SSE 广播）。
- `assistant_message` 把 `reasoning_content` 回填给 API（DeepSeek 要求工具调用轮次回传，防 400）。

### 每轮记录

`xor_world.record_round` 在每轮拿到模型返回后（`finally`）追加到 `state["rounds"]`：

- `round`、`reasoning`（完整思考）、`content`（正文；末轮即最终总结）、`calls`（按调用顺序的 `{name, args, result}`）、`tools`（次数统计）、`clicks`（本轮成功点击数）。
- **思考不挂在点击上**：只查看、只评估、只输出总结的轮次没有 `set_region`；挂在点击上会让这些轮的思考丢失（2026-10-17 修复的 bug 根因）。
- **工具结果必须落盘**：模型下一步决策依赖它；只写日志会让网页丢失因果。
- `state.rounds` 是正式记录的唯一权威来源；进行中的一轮是临时组，落盘后由正式记录接管。

### 终止与成功

终止条件（仅 `--rounds` 可调）：

- 最多 N 次循环（默认 30）。
- 连续 3 次无效点击（越界 / 超范围 / 种子区域 / 参数非法；`MAX_INVALID`）。
- 模型直接输出文字、不再调用工具。
- 工具调用总数达到 240（`MAX_TOOL_CALLS`）。

不设总点击上限：单格最多 3 次 → 最多 63×3=189 次点击，落在 240 次工具调用之内。第 4 次设定同一格返回“已设定 3 次”，**不带 `Invalid` 前缀**，不计入连续无效点击（否则连撞 3 次会误终止）。

成功判定看画布状态，不看模型输出：已点击的非种子区域数 == 63。`unset_regions()` 以点击轨迹为准，未点击一律算未设定；刻意设 `a=0`（纯黑）算已设定。

### 图案与主题

**图案语义**

- `a=0` 纯黑；`a=1` 1px 棋盘（50% 黑）；`a=2` 2×2 块棋盘；`2^k` → 2^k×2^k 棋盘。
- 多位置位 = 各棋盘的白格**并集**（黑格变少）。`a=63` 只剩主对角线，约 98% 白，不是最密。
- 负值 = `~a` 的反色版；`a=-1` 全白。
- 描述来源：`pattern_description.md`（系统提示词）+ `pattern_desc.pattern_description(a)`（工具返回），两者口径一致。

**主题解析**

- 最终总结前三行固定：`主题 / 英文 / 含义`（`theme.FORMAT_HINT`）；英文要求全大写。
- `theme.parse_theme` 只读前 15 行，兼容加粗、全/半角冒号、书名号；缺名称或含义时 `_repair_theme` 用一次“只带最终总结”的请求补录（不写 `reasoning_live`、不推 SSE）。
- 画布未完成不补录（没作品可命名）；结果写 `state.theme = {name, en, meaning}`。
- 主题卡只显示名字 + 英文 + 一句话；详细设计说明留在过程框。

## 四、实时可视化与运行

### 服务端

- `socketserver.ThreadingTCPServer`（`allow_reuse_address=False`，Windows 端口复用坑）+ `SimpleHTTPRequestHandler`（`directory=BASE`，不依赖 cwd）。
- 固定绑定 `127.0.0.1`，默认端口 8765；被占时 fallback 随机；`--port` 可覆盖（0=随机）；后台守护线程。
- 路径白名单：`/` → `/web/index.html`；只放行 `/web/` 与 `/output/`；目录请求 404；`.env`、`*.log`、`probe_*`/`_` 前缀 404；先 `unquote` 再 `normpath`，防编码路径穿越。
- `/output/state.json` 直接返回内存 `xor_world.state`（不读文件，避免 Windows 上写档案与读页面并发）。
- `/output/reasoning_live.json` 映射到当前运行目录。
- 无密钥不退出：`status=no_key`，网页显示配置引导；主线程每 2 秒重读 `.env`，检测到 key 后自动开始，无需重启。
- 自动打开浏览器（`--no-open` 关闭）。
- 字体打包在 `web/fonts/`（woff2）；`.woff2/.woff/.ttf/.otf` 显式映射 MIME，否则 Windows 回 `octet-stream`，浏览器不加载字体。

### 数据契约

**SSE `/events`**（HTTP/1.1 长连接；空闲 15s 心跳；广播前丢弃旧事件，只留最新）：

- `reasoning`：`{round, reasoning}`，思考全文；`round=-1` 表示运行结束/清空。
- `state`：`xor_world.state` 全量。

**轮询兜底**：页面每 3 秒取 `/output/state.json`；SSE 未连上时再取 `/output/reasoning_live.json`（SSE 打开时不取，避免旧文件把文本回退）。EventSource 断线自动重连，重连间隙靠轮询保证最终一致。页面加载先取一次全量。

**时间线数据口径**：以 `state.rounds` 为主；进行中的一轮用 `reasoning` 事件/`reasoning_live.json` 拼临时组，点击轨迹从 `state.clicks` 按 `round` 取；`state.clicks` 同时用于总点击数和覆盖率。UI 具体渲染见 [UI_DESIGN.md](UI_DESIGN.md)。

**最终状态投递**：最终 `snap()` 后，有 SSE 时等 0.5s 刷出；检测到页面在轮询时，最多等 4s 让它取走终态再退出。否则最后一轮/主题可能到不了页面（2026-11-25 修复）。

**为什么用 SSE 而不是高频轮询**：1 秒轮询会把思考 delta 累积成“一段段蹦”，观感远不如终端逐字实时；SSE 是浏览器原生单向推送（本场景浏览器不发数据，无需 WebSocket 的双向能力），标准库可实现。轮询降为 3s 兜底。

### 测试与扩展

- `tests/selftest.py`：离线自测（渲染/工具/快照/按轮记录回归）。
- `tests/fake_agent.py`：假流式 client 跑真实主循环，验证终止条件与计数口径；不消耗 tokens。
- `tests/sim_agent.py` / `check_timeline.py` / `test_theme.py`：回放、时间线口径（`timelineItems/renderGroups`）、主题解析；命令见 README。

生成范式没有量化目标，随机基线只能人工比较：用原 `Interactive Drawing XOR.html` 随机初始化，保存图片后徒手对比。

扩展点：

1. 支持输入一个主题，AI 按主题创作（当前主题是 AI 在最终总结里自拟，不是输入）。
2. 批量提交模式（`set_regions` 一次改多个区域）。

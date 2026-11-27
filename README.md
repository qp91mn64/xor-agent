# XOR 画布选择图案 Agent

有自己的作品 [Interactive Drawing XOR](https://openprocessing.org/@u594485/2922410)，点击不同区域即可选择不同的图案填充画布，按下 `s` 保存图片。

那么通过点击来选择图案的过程，能不能用 AI 来模拟呢？

或者说，由于本质是选择参数，参数值的除了来自现成文件、鼠标键盘输入、随机数值/噪声、代码编写有规律的数据以外，能不能来自 AI 的“选择”呢？

比如说，指定一个初始值，让 AI 自行选择剩余区域的参数值，然后其余代码把参数值转化为图形？

注意：这里的 Agent 能产出的图片，都能通过原 Interactive Drawing XOR 复现，本质上是现有参数空间里面选择一组参数，不会画出任何全新类型，不同于常见的 AI 画图方式，亦不能仅从像素判断是否有 AI 介入画图。

## 实现方式

Vibe Coding。

AI 编程工具：目前用的 DeepSeek Harness（DSH，会话配置里的模型名为 `deepseek-flash`）。最开始用的 Trae，2026-10-15 迁入 DSH。

模型，开发以及项目内 Agent 用：目前使用 deepseek-flash，曾用 DeepSeek-V4-Flash-0731。通过 DeepSeek API 调用。注：API 只返回模型别名 `deepseek-flash`，精确版本以官方更新日志/价格页为准。

起步：从复用之前的项目 [minimal-agent](https://github.com/qp91mn64/minimal-agent) 代码（偷懒，免得重新发明轮子）开始。

## 状态

设计见 [技术设计](TECH_DESIGN.md)，界面见 [UI 设计](UI_DESIGN.md)，依赖与许可证见 [DEPENDENCIES.md](DEPENDENCIES.md)。核心已实现：Agent 主循环 + XOR 图案绘制 + 实时决策可视化 + 主题解析。AI 按 [图案描述](pattern_description.md) 自主设计画布，并在最终总结里给作品命名。

目前没有量化指标，Agent 画完即可。早期开发过程中，AI 曾引入黑白平衡度指标，实测发现问题之后弃用。

## 快速开始

```powershell
# 安装依赖（openai/dotenv/numpy/pillow）
python -m pip install -r requirements.txt

# 复制 env.example 为 .env，填入 DEEPSEEK_API_KEY

# 运行；自动打开可视化页面
python agent.py --seed 5
# 可选：--seed-index 0-63 指定种子区域编号（默认 0）；
##     --port 端口（默认固定 8765，被占自动 fallback 随机）；
##     --no-open 不自动打开浏览器；--rounds 调整循环上限（默认 30）
```

未配置 `DEEPSEEK_API_KEY` 时程序不退出：服务照常启动，网页显示配置引导，填好保存后自动开始运行（无需重启）。

每个非种子区域最多设定 3 次（首次 + 2 次调整）：允许“核对后不一致就调整”，但不许反复刷同一格。没有总点击次数上限，点击数量由单格上限和工具调用上限（240 次）兜底。

一次运行的产物在 `output/<运行ID>/`：`state.json`、`state.png`、`xor_agent_*.log`；运行期间还有 `reasoning_live.json`，结束即删除。日志结尾的“日志已保存”行是相对项目根目录的路径。

## 实时页面

启动后自动打开 `http://127.0.0.1:<port>/`（默认 8765；`--no-open` 关闭）。打开的是白底新页，旧暗色页已删除。

页面可看到：512 画布、悬停参数提示、右侧主题卡、下方“创作过程”。AI 每次“点击”后的画布与决策过程实时更新。决策过程**按真实发生的时间顺序**一轮接一轮显示：每轮的思考 → 点击轨迹 → 模型正文；组头一行概括这轮做了什么（如 `第 5 轮 · 15 格 · 设定×15`、`第 6 轮 · 评估×1`）。**每一轮的思考与模型正文都按轮留档**（只查看/只评估/只输出总结的轮次同样保留），运行结束后仍可在时间线上回看；完整的工具参数与结果存在 `output/<运行ID>/state.json` 的 `rounds[].calls` 里按需查看（界面不展开）。AI 思考过程在命令行与可视化界面同步显示。

信息行显示 `状态 / 覆盖 X/63 / 点击 N 次 / 模型 / 种子 / 结束原因`。其中“点击”含对同一格的重复调整，“覆盖”是去重后的区域数，两者可以不同。

最终总结必须以三行抬头开头，缺一不可：

```text
主题：<中文作品名>
英文：<英文名，全大写；没有就写“无”>
含义：<一句话>
```

后端 [theme.py](theme.py) 解析抬头；缺名称或含义时补录一次。主题卡只显示名字、英文和一句话；详细设计说明留在创作过程里。

启动日志记录一行 `模型: deepseek-flash`，页面信息行同步显示；API 只返回别名、不返回版本号，因此只显示别名，精确版本请查阅模型提供商的说明文档。信息行下方的提示也说明这一点，不点名具体提供商。

## 快速测试

```powershell
python tests/selftest.py        # 离线自测（渲染/工具/快照/按轮记录回归）；改动代码后先跑
python tests/fake_agent.py      # 假 Agent 回归：用假流式 client 跑真实主循环，验证终止条件与计数口径；不消耗 tokens
python tests/sim_agent.py       # 模拟 Agent 回放，不消耗 tokens，也可测试前端 UI
python tests/check_timeline.py  # 按新页时间线口径检查（timelineItems/renderGroups）
python tests/test_theme.py      # 主题抬头解析与补录
python tests/probe_model_metadata.py  # 抓 API 原始返回，核对模型别名/元数据（需要 key，约几十 tokens；结果存 output/probe/）
```

详见各测试代码。

## 项目结构

```text
xor-agent/
├── .agents
│   ├── skills/                     # 可复用方法（DSH 自动发现）
│   │   └── context-log/                # 存档上下文 skill
│   └── skills-pending/             # 暂不参与自动发现
│       └── browser-ui-test/            # 用探针脚本的浏览器 UI 测试 skill（待按 DSH 工具链重写）
├── context-log/                    # 排查/实测/设计记录
├── tests/                          # 测试
│   ├── selftest.py                     # 离线自测
│   ├── fake_agent.py                   # 假 Agent 回归（终止条件与计数口径）
│   ├── sim_agent.py                    # 模拟 Agent 回放
│   ├── check_timeline.py               # 按新页时间线口径检查
│   ├── test_theme.py                   # 主题解析/补录
│   ├── probe_model_metadata.py         # 模型元数据探针
│   └── example_data*.txt               # 回放样例（2026-11-27 真实运行）
├── web/
│   ├── index.html                  # 白底实时页（默认 /）
│   └── fonts/                      # woff2 字体文件（第三方开源，OFL）
├── .gitignore
├── agent.py                        # Agent 主循环 + 内嵌可视化 HTTP 服务
├── DEPENDENCIES.md                 # 依赖与许可证
├── env.example                     # 环境变量模板
├── Interactive Drawing XOR.html    # 原始图案来源
├── logger.py                       # 日志记录
├── pattern_desc.py                 # 图案描述处理
├── pattern_description.md          # 图案描述文档
├── requirements.txt                # 装依赖用
├── TECH_DESIGN.md                  # 技术设计
├── theme.py                        # 主题抬头解析/补录
├── tools.py                        # 工具定义
├── UI_DESIGN.md                    # UI 设计
├── xor_world.py                    # XOR 图案绘制
└── output/                         # 运行产物；已 gitignore
```

## 许可证

MIT

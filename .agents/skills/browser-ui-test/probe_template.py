"""小脚本模板：用一段模拟事件让网页有内容可显示，再用浏览器检查。

用法：
1. 复制本文件到项目根目录，改名 probe_<你测的东西>.py，按需要改 pump()。
2. 后台运行：python -u probe_<你测的东西>.py。它会打印网页地址。
3. 新开会话，用浏览器打开这个地址。
4. 看完停掉进程（job_kill 或 Ctrl+C）。

保存数据时注意（2026-11-30 的接口）：
- 保存画面用 agent.snap()，不带参数；
- 设定格子用 xor_world.set_region(序号, 值, round_id=轮次)，没有 reasoning 参数；
- 一轮的思考、正文、工具调用用 xor_world.record_round(轮次, reasoning=..., content=..., calls=...) 保存。
"""
import threading
import time

import agent
import xor_world

PORT = 0  # 0=随机端口；固定端口便于连接，但可能被占

httpd, port = agent.start_server(agent.BASE, PORT)
print(f"[0] server port={port}", flush=True)

xor_world.init(seed_value=5, seed_index=0)


def pump():
    line = "第{}段思考。模拟流式 delta 文本，撑高时间线容器使其出现滚动条。"
    # 1) 铺历史：长 reasoning 撑高时间线，再逐格点击
    for r in range(1, 6):
        reasoning = "\n".join(line.format(r) for _ in range(20))
        agent.write_reasoning_live(r, reasoning)  # 流式写入（与真实链路同构）
        calls = []
        for i in range(6):
            idx = r * 6 + i
            if idx >= 63:
                break
            value = idx - 32
            result = xor_world.set_region(idx, value, round_id=r)
            calls.append({"name": "set_region", "args": {"index": idx, "value": value}, "result": result})
            agent.snap()
        xor_world.record_round(r, reasoning=reasoning, content=f"第{r}轮正文", calls=calls)
        agent.snap()
        time.sleep(0.2)
    # 2) 持续追加实时流：测“移动靶”时文本要逐次增长，等长文本 scrollHeight 不变
    k = 0
    while True:
        k += 1
        agent.write_reasoning_live(6, "第6轮实时思考…" + "追加文本" * (5 + k))
        time.sleep(0.1)


threading.Thread(target=pump, daemon=True).start()
# 主线程保活：不要用 input()（非交互终端立即 EOF → httpd.shutdown() 提前退出）
try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    pass
httpd.shutdown()

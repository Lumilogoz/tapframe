# Tapframe

一个用 Python 验证分层 Computer Use 的小实验。Planner 只在开始或重新规划时运行。Action 根据筛选出的四个字段、最近四次尝试和当前截图给出坐标或按键。本地只做校验和执行。

先回答两个问题。一次“看图到给出可用坐标”究竟要多久？坐标实际能点中多少次？

## 1 · 跑通离线流程

在项目目录使用 Python 3.11 或更高版本。无需 API Key，也不给程序任何桌面权限。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python tapframe.py
```

期望看到三次 HIT 和 DONE。打开 `reports/offline.html`，十字线是预测点。离线版用固定计划和蓝色像素检测器模拟两种模型，经过实际的 JPEG 编码、HTTP 模拟传输、流式响应解析和坐标换算。它的耗时只代表本地代码。

## 2 · 测真实 DeepSeek 延迟

默认通过 OpenCode Go 调用 DeepSeek V4.1 Flash。选择与密钥匹配的通道，程序不会自动切换计费方式。每次运行生成独立的 OpenCode 会话 ID，同一次运行内复用。

| 参数 | 密钥环境变量 | 默认模型 |
| --- | --- | --- |
| `--provider go`（默认） | `OPENCODE_API_KEY` | `deepseek-v4.1-flash` |
| `--provider opencode`（按量） | `OPENCODE_API_KEY` | `deepseek-v4.1-flash` |
| `--provider deepseek`（直连） | `DEEPSEEK_API_KEY` | `deepseek-flash` |

```bash
python tapframe.py bench -n 10
open reports/benchmark.html
```

在终端隐藏提示中输入自己的 API Key，或预先设置上表对应的环境变量。密钥只在运行时使用，程序不会把它写入配置。在线调用会产生费用。测速只发送合成靶图和固定指令，不取桌面截图，不移动鼠标。每轮都是一个独立靶位，只有 Action 模型参与，共发出 n 次请求。默认同一个 HTTP 客户端复用连接，第一轮可能包括建连开销。

想测完整双角色流程，运行 `python tapframe.py demo --live`。顺利完成时共 5 次请求，含一次规划、三次点击决策、一次完成判断。误点立即停下，打开 `reports/live.html` 检查。测试多轮准确率请用 bench。

| 指标 | 起止点与含义 |
| --- | --- |
| TTFT | 发起 HTTP 请求到收到首个非空输出片段，含网络时间。Action 关闭思考 |
| API | 同一起点至完整 SSE 结束。已包含 TTFT |
| Step | 合成帧准备好至解析完整动作并判分，包含缩放、JPEG、请求、验证。未计 OS 截屏或界面响应 |
| Error | 预测点到圆心的距离，按原始 1024 × 640 画面计算。误差 ≤ 34 px 计为命中 |
| p50 / p95 | 中位数和按最近秩计算的第 95 百分位。10 次时 p95 就是最大值 |

先看命中率，再看 Step 能否达到预期的 400 ms。测速和真实桌面任务的难度不同。无效输出、服务出错或流中断时停机，报告只含此前已完成的样本。用相同的 seed 比较输入尺寸，每次报告会覆盖同名文件。

```bash
python tapframe.py bench -n 20 --seed 8 --width 1024
cp reports/benchmark.json reports/large.json
python tapframe.py bench -n 20 --seed 8 --width 512
```

JSON 包含逐次耗时、输入输出 token 数（服务有返回时）、真值和预测坐标。所有坐标误差都在原图上计算。报告不会保存 API 密钥或真实桌面截图。

### 两种规划模式

```bash
python tapframe.py demo --live
python tapframe.py demo --live --quick
```

默认开启 Planner 思考，`--quick` 将其关闭。两种模式的 Action 均关闭思考。mac 模式同样可以加 `--quick`。

一次小样本试跑（OpenCode Go，1024 × 640 合成图）中，`bench -n 5 --seed 7` 命中 5/5，TTFT 中位数 1.42 s，Step 中位数 1.48 s，第一步 4.95 s。在默认 seed 42 下各跑一次完整 demo，常规模式 16.21 s（规划 10.56 s），quick 模式 11.14 s（规划 5.27 s），均命中 3/3 并返回 DONE。测试包含建立连接和网络传输。单次对照不能排除网络抖动，也无法衡量真实桌面上的定位能力。

## 3 · 可选的 macOS 实验

仅在自己的非敏感测试窗口中尝试。先在「文本编辑」中新建空白文档，放在主屏内，关闭弹窗与通知。每次启动后有 5 秒时间切换到该窗口。默认要求前台应用为 `com.apple.TextEdit`。第一次按系统提示给运行脚本的终端授予录屏权限，真实输入还需要辅助功能权限。授权后可能要重启终端并重新激活虚拟环境。

```bash
python -m pip install -r requirements-mac.txt
python tapframe.py mac "在当前空白文档中输入 Tapframe，看到文字后停止，不保存"
```

上面只预测一步。**即便仅预览，mac 模式也会把任务和前台窗口矩形范围内可见的画面发往所选服务商及其模型服务**，包括覆盖在上方的其他内容。识别到的计划和动作会写到终端。不要在包含隐私、密钥或聊天记录的窗口里使用。

确认预览后，若要让脚本真实输入，单独运行下面的命令。仅在可丢弃的空白文档中测试。

```bash
python tapframe.py mac "在当前空白文档中输入 Tapframe，看到文字后停止，不保存" --execute --steps 4
```

- 鼠标移位、按住 Esc、前台应用或窗口标识改变时程序尝试停止。网络等待期间约每 80 ms 检查一次，无法保证捕获瞬时输入。终端可用 Ctrl+C 中断。
- 真实输入前再次抓图，整体画面或点击附近变化明显时丢弃这一步。坐标映射使用窗口逻辑点，支持等比例缩放。图像差分和前台检查都存在误差和时间差，无法提供系统隔离。
- 用 `--bundle` 指定其他测试应用的 bundle ID。参数只检查前台窗口，无法限制点击后产生的副作用。避免终端、账号、支付或敏感操作。模型输出从不作为程序代码执行。
- 默认最多 6 次 Action 决策，最多重规划一次。模型返回 DONE 仅表示它认为完成。mac 模式没有自动判分。
- 真实执行打印 Frame to dispatch，包含截图、模型推理、二次验图和发送输入，不含目标应用完成响应的时间。未采用持续视频流。

## 实验结构

`agent.py` 维护请求、路由和动作语法。Planner 默认开启思考，Action 关闭思考。可用 `--planner` 和 `--actor` 独立指定兼容 ID。请求之间只复用显式数据。路由器只提取最终 XML 中的四个字段，不传递推理文本、无关字段或历史图片。

```xml
<plan>
  <action>点击蓝色圆心</action>
  <constraint>忽略其他颜色</constraint>
  <expect>显示 CLEARED</expect>
  <replan>面板消失</replan>
</plan>
```

每轮只接收一条完整指令，例如 `C 532 348`、`T Tapframe`、`K TAB`、`WAIT`、`REPLAN`、`DONE`、`STOP`。两轴分别归一化到 0–1000。收到完整结束标记后才校验执行，拒绝截断输出和多动作响应。异步用于请求期间检查接管，同一时刻只有一个决策在途。

- `tapframe.py` 管理 CLI、模型调用和计时。
- `lab.py` 生成合成画面、模拟响应、判分及输出 HTML / JSON。
- `mac.py` 提供可选的 macOS 录屏、输入与过期指令检查。
- `python -m unittest -v` 运行离线测试，无需 Mac 或 API Key。

接口参考 [OpenCode Go](https://opencode.ai/docs/console/go/)、[DeepSeek Vision](https://api-docs.deepseek.com/guides/vision/)、[Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) 和 [Computer Use](https://api-docs.deepseek.com/guides/computer_use/)。项目直接使用 HTTP 和自定义短指令。

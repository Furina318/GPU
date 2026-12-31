# TinyGPT 训练、推理与回归

## 快速开始

本页命令默认从**仓库根目录**执行。已经在 `sw/ai/` 时，`make -C sw/ai infer` 简写为 `make infer`，`python3 sw/ai/infer.py` 简写为 `python3 infer.py`。

```bash
make -C sw/ai help          # 查看终端模型目录、缺少的文件和启动命令
make -C sw/ai help-bench    # 查看构建、验证和性能测试
```

### 第一次运行，没有训练权重

克隆仓库后即可用固定权重检查硬件路径。准备 Python 3、Make、cpp、C++17 编译器和 [Linux Kconfig 的 conf](../../docs/CONFIG.md)。RTL 另需 Verilator。下列命令会自动构建，不需要安装训练依赖。

```bash
make -C sw/ai test-sm              # 先用 C++ 指令模拟器检查计算、输入边界和显示
make -C sw/ai check-sm-rtl-debug   # 再用 RTL 验证完整前向，输入 4 个 ID，生成 2 个 ID
```

RTL 末尾出现 `PASS 10 GEMM, 2 tokens, hidden, logits and KV` 和 `生成 ID 101 101` 表示这组固定输入通过。要自己输入英文，需要训练后导出的权重和分词器。没有现成模型时，按 [TinyStories 实验](#tinystories-实验) 从 `setup` 做到 `export`。

### 已有模型，开始续写

终端默认读取 `sw/ai/build/run/prompt0/` 下的 `manifest.json`、`weights.f32` 和 `tokenizer.json`。只有缺少 Python 分词依赖时才需运行 `make -C sw/ai setup-infer`。它会在 `sw/ai/build/venv` 安装依赖，模型文件由 `export` 生成。

| 想做什么 | 从仓库根目录运行 | 运行后 |
|---|---|---|
| 在终端试一句 | `make -C sw/ai infer` | 输入 `Once upon a time`，按 Enter，贪心生成 |
| 逐步查看采样结果 | `make -s -C sw/ai story STREAM=1 TOKENS=8` | 输入英文，等待续写逐步显示 |
| 跑一次完整 RTL 推理 | `make -C sw/ai infer BACKEND=rtl TOKENS=1` | 输入 `Once`，等待预填充和第一个新 token |
| 打开图形窗口 | `make -C sw/ai sdl` | 需要 SDL2 开发包和 pkg-config，Enter 提交，Esc 退出 |

`infer`、`story`、`sdl` 默认使用指令模拟器并自动构建。加 `BACKEND=rtl` 切换为 [RTL 全系统仿真](../../sim/run-sim/README.md#tinygpt-推理)。`make -C sw/ai sim` 和 `make -C sw/ai rtl` 只构建程序。`TOKENS` 指新生成的 token 数，v1 模型下三个入口分别默认生成 16、48、32 个。

**换模型**　Make 的相对路径从 `sw/ai/` 算起。`RUN=build/run128 CASE=prompt1` 组合成 `build/run128/prompt1`，也可用 `MODEL=/绝对路径/prompt1` 直接指定目录。`MODEL` 优先。SDL 默认优先选用 `build/run128`，详见 [SDL 显示](#sdl-显示)。直接调用 Python 时，`--model` 的相对路径从当前工作目录算起。

**找结果**　普通终端推理会打印“本次目录”。到 `sw/ai/build/inference/<后端>-*/` 查看 `result.json` 和 `run.log`，RTL 另有 `perf.log`。`STREAM=1` 时日志保存在同一目录，终端只显示文本。SDL 使用临时目录，关闭后清理。

## 输入提示词

模型在英文故事上训练，适合续写短英文前缀。`infer.py` 可以直接读取一行文字或 UTF-8 文件，`--verify` 会用主机参考检查生成结果。

```bash
python3 sw/ai/infer.py --prompt 'Once' --tokens 2 --verify
python3 sw/ai/infer.py --prompt 'Once upon a time, a little rabbit' --tokens 16 --verify
python3 sw/ai/infer.py --prompt-file story.txt --tokens 8
python3 sw/ai/infer.py --backend rtl --prompt 'Once' --tokens 1 --verify
```

第二条命令在已有检查点上生成过 `Once upon a time, a little rabbit named Sally. She was very happy and she loved to play with her friends`。多行和含 Shell 特殊字符的文本可直接放进 UTF-8 文件。输入由 [infer.py](infer.py) 交给训练时的 ByteLevel BPE。已有[扩训权重](#扩大语料并评估续写)时，用 `make -C sw/ai story RUN=build/run128` 交互采样，或用 `make -C sw/ai infer RUN=build/run128` 贪心生成。

- 默认 `--backend sim` 运行 C++ 指令模拟器，执行与 RTL 相同的 SM 镜像和矩阵命令。第一次自动构建，后续增量构建。`--backend rtl` 使用 Verilator 逐周期运行整个 SoC，长请求可能需要数十分钟。可用 `--no-build` 复用已构建版本。
- `--model DIR` 选择含 `manifest.json`、`weights.f32` 和 `tokenizer.json` 的导出目录。启动前核对文件哈希。文本模式可用训练环境中的 tokenizers。用 `--fixture` 读取导出的输入 ID，无需分词器。
- 主模型默认贪心生成 16 个新 token，遇 EOS 仍继续。输入不能为空，输入 token 数加生成数减一至多为 128。预填充已产生第一个新 ID，最后一个 ID 不再写入 KV。超长请求会报错。
- 每个请求新建 `build/inference/<后端>-<随机后缀>/`，也可用 `--output DIR` 更换父目录。这里保留原文、ID 和生成文本的 `result.json`、日志、指向模型的符号链接及[设备记录](sm/README.md)。要保留可重放结果，请同时保留导出目录。
- `--verify` 额外保存每笔 INT32、各层输出和 KV，在生成后逐位对照同算法标量参考，另报相同前缀下原生数学库的 logits 误差与 ID 差异。正常推理不读回中间张量。

### 命令调度和常驻推理

终端和 SDL 默认使用 `--schedule pipeline`，Makefile 对应 `SCHEDULE=pipeline`。在 v1、`columns`、每 SM 4 个 warp 槽下生效，其他配置自动沿用 `batch`。预填充合并多行归一化与量化，`dual` 和 `history` 直接写入 KV。输入超过 8 行时，第一块 FFN 的还原、GELU 和量化与第二块矩阵乘法重叠。达到 16 行时还会拆分 QKV、注意力输出和 FFN 下投影，让下投影先处理已打包的前段。`dual` 和 `history` 会将后段注意力与前段输出投影并行。单行 strict 把下一次归一化和打包合入嵌入或残差回写。详见[融合入口与数据依赖](sm/README.md#流水调度)。

| 调度 | 用途 |
|---|---|
| `pipeline` | 在依赖允许时融合算子并重叠 SM、GEMM。仅在队列空间不足、回读或采样时等待 |
| `batch` | 使用原算子序列，预填充每层提交一次，单行每两层提交一次，队列接近满时提前提交 |
| `immediate` | 原算子逐个提交，便于定位单个内核的周期 |

`--verify` 会在复用缓冲区前等待回读，两端请使用相同的验证选项。`device/operations.tsv` 保留每次实际调用的顺序和 warp 数。批量提交只在末行记录 `batch_cycles`，逐算子的 `cycles` 留空。`result.json` 中的 `compute_waits` 不含装载和最后一次显示刷新。RTL 的 `logical_projections` 统计模型投影数，`gemm_commands` 统计分块后的实际矩阵命令数，`schedule_counters.sm_gemm` 是两个引擎同时工作的周期数。

默认将两段残差后处理合入一次启动，比例和偏置跨段保留。使用 `make -C sw/ai infer CACHE_FFN=1` 或在 `infer.py`、`sdl.py` 上加 `--cache-ffn`，可让同一 SM 的四个 warp 共享 FFN 上投影的通道参数。16 行样例中，这个选项将两个 SM 的合计读取量再降低 10.59%，预填充周期增加 0.77%，默认关闭。仅在上述流水条件下且输入至少 16 行时生效。

从仓库根目录复测 [RTL 流水调度](PERF.md#120-合并后处理与注意力流水)。下列目标固定使用 v1、history、columns、strict，关闭显示。

- `bench-pipeline` 用 MODEL 下的 `request.txt` 对比 batch 与 pipeline，默认生成 16 个 token。
- `bench-prefill` 要求至少 16 个输入 ID，默认生成 1 个 token。两侧都使用流水调度，基线只拆分 FFN 上投影，实验组同时拆分其余三次投影。
- `bench-stages` 在相同的行切分下依次启用合并后处理、FFN 参数共享、Attention 与输出投影重叠，最后回到关闭 FFN 缓存的默认配置。每行百分比相对前一行，预填充周期只统计首次前向，启动和流量计数覆盖整个请求。默认生成 1 个 token。
- `bench-cuts` 使用首个输入 ID，默认生成 2 个 token。每次只移动 QKV、FFN 上投影或词表的一个切分点，向前和向后各试 64 列，比较后续解码的平均周期。结果只覆盖实测配置，保留现有默认值。
- `bench-decode` 只取第一个输入 ID，默认生成 2 个 token，首次前向和后续解码都走单行路径。两侧使用相同的四 warp 归一化，仅改变 GEMV 与后处理是否重叠。

两侧核对输入、镜像、逻辑投影、矩阵流量、ID 和 logits。分段重读的激活单列为 `extra_activation_read_B`，结果写入打印目录下的 `summary.json`。加 `VERIFY=1` 时额外逐字节核对 INT32、每层隐藏状态和 KV，并用标量参考检查两次输出。

```bash
make -C sw/ai bench-pipeline TOKENS=16
make -C sw/ai bench-pipeline TOKENS=2 VERIFY=1
make -C sw/ai bench-decode
make -C sw/ai bench-prefill
make -C sw/ai bench-stages
make -C sw/ai bench-cuts VERIFY=1
python3 sw/ai/bench_pipeline.py --report "$DIR"  # DIR 为上一次打印的目录
```

SDL 连续按 Enter 会复用设备、模型、SM 镜像和字形。每次提交独立重置采样器、上下文长度与光标，按上一帧的实际像素更新输入和背景。Esc 中断正在运行的任务时会销毁会话。终端也可测试常驻路径，逐行输入 JSON 字符串，收到 `done` 后可读取输出。后续请求覆盖同一目录里的设备结果。

```bash
printf '"Hi"\n"A"\n"Hi"\n' | python3 sw/ai/infer.py --resident --tokens 1 --screen --display overlap
```

### SDL 显示

项目已有 SDL2 时直接运行。构建使用 C++17、pkg-config、SDL2 开发包和 Python 3。点阵字库随代码提供，使用现有推理环境中的 tokenizers。无浏览器、网络服务或 SDL_ttf 依赖。

```bash
make -C sw/ai sdl
make -C sw/ai sdl FULLSCREEN=1 TOKENS=48 SDL_ARGS=--autostart
make -C sw/ai sdl MODEL=build/run/prompt0 BACKEND=rtl TOKENS=2 SDL_ARGS='--greedy --verify'
```

`make -C sw/ai gui` 也启动 SDL。默认选用已导出的 `build/run128/prompt0`，缺少该模型时使用 `build/run/prompt0`。窗口默认 960×540，`SCALE=1` 到 `4` 对应 480×270 到 1920×1080。`SDL_ARGS=--autostart` 会用预填的英文提示词先演示一次，然后保留窗口。窗口只显示 INPUT 和 OUTPUT，终端报告进度、命令数、校验与耗时。默认使用指令模拟器、strict、32 个新 token、故事采样和异步刷新。参数 `NORM=fast` 会改变浮点归约次序。`DISPLAY_MODE=serial` 可切回同步 BLIT。

| 操作 | 按键 |
|---|---|
| 输入或修改英文提示词 | 直接输入，左右键、Home、End、Backspace、Delete 编辑 |
| 清空或粘贴 | Ctrl+U 或 Ctrl+V |
| 提交或重新生成 | Enter |
| 全屏切换 | F11 |
| 取消正在运行的任务，空闲时退出 | Esc |

[窗口层](sdl_window.cpp)只处理按键、窗口事件和纹理上传。[控制器](sdl.py)在推理子进程运行期间持续处理 SDL 事件。键入时本地预览，提交后将提示词和背景写入设备 FB 区。2D 引擎仅复制新增 token 的字形，下一步嵌入与 BLIT 并行，FLUSH 后读回并更新 SDL 纹理。末帧单独刷完，逐字节比对全部设备像素。输出写满时清空输出区，保留提示词。小字库支持可打印 ASCII，超出范围的输出以 `?` 代替。输入 token 数加生成数减一不能超过模型上下文长度。

**测试和导出**　交互请求退出后清理临时目录。`--save-frame` 保存设备的原始画面。以下第一条用 SDL 的 dummy 视频驱动执行编辑、取消、串行和异步生成测试，第二条核对 RTL 混合命令，第三条自动生成后退出并保存原始帧。

```bash
make -C sw/ai test-sdl
make -C sw/ai test-display-rtl
SDL_VIDEODRIVER=dummy make -C sw/ai sdl SCALE=1 TOKENS=8 SDL_ARGS='--once --check-pixels --verify --save-frame build/demo.argb'
```

终端入口 `infer.py` 默认关闭显示。`--display serial|overlap` 只生成输出区域的矩形。加 `--screen` 还会上传输入和背景，生成 `device/screen.argb`。`--events` 输出 JSON Lines，含输入、token、回读像素、翻页和最终计数。`--stream` 仍只打印文本。以下命令用于[混合显示对照](PERF.md#115-宽读融合与混合显示)，完整帧的上板接口见 [FPGA 显示约定](../../fpga/README.md#推理显示帧)。

```bash
python3 sw/ai/infer.py --prompt 'Spot. Spot saw the shiny car and said, "W' --tokens 16 --backend rtl --display overlap --verify --events
```

### RTL 安静流式输出

```bash
make -s -C sw/ai story RUN=build/run128 BACKEND=rtl STREAM=1 TOKENS=8
python3 sw/ai/infer.py --backend rtl --model sw/ai/build/run128/prompt0 \
    --prompt 'Once upon a time' --tokens 8 --stream --verify
```

第一条读取交互提示词并采样，第二条贪心生成。两者都等 RTL 仿真完成预填充再显示第一个新 token。每步完成后立即解码新 ID，逐字符刷新终端。一个 BPE token 可以包含多个字符，跨 token 的 UTF-8 字符会等到字节齐全再显示。逐周期仿真时两个 token 之间可能间隔几十秒。字符默认间隔 25 毫秒，设置 `CHAR_DELAY_MS=0` 或 `--char-delay-ms 0` 即时显示。

`-s` 关闭 Make 自己的输出，`STREAM=1` 启用 `--stream`。通过命令行或管道输入时，成功的标准输出只含完整文本和末尾换行，交互终端另显示输入提示。构建信息、执行日志和可选的校验报告分别保存在运行目录的 `build.log`、`run.log` 和 `verify.log`。RTL 仍生成 `perf.log`，最终结果仍写入 `result.json`。失败时查看标准错误和退出状态。流式输出在最终校验之前显示。用 `--fixture` 时输出空格分隔的生成 ID。将 `BACKEND` 设为 `sim` 可用指令模拟器快速预览。`infer` 和 `story` 均支持这些 Make 参数，省略 `STREAM` 保持原有显示方式。

### 贪心和采样

`make -C sw/ai infer` 保留贪心解码。小模型有时会连续选择相同的片段。交互式续写可以试 `make -C sw/ai story`。它使用下列参数，换一个 `--seed` 可试另一条路径。

```bash
python3 sw/ai/infer.py --prompt 'Once upon a time, a little rabbit' \
    --temperature 0.55 --top-p 0.9 --no-repeat-ngram 4 --seed 42 --tokens 48 --verify
```

温度为 0 时贪心，正温度时先按分数排序，从累计概率达到 top-p 的最短前缀中抽取一个 ID。`--no-repeat-ngram 4` 在抽样前排除会使连续 4 个 **BPE token** 重复的候选，历史包含提示词。设为 0 可关闭。固定种子可重放同一次采样。该限制能减少逐字重复，不能保证情节合理。默认定长生成，末尾可能停在单词中间。

[主机采样器](sampler.hpp)仅使用最后一行设备 logits。启用采样或重复限制时，运行目录中保存 `sampling.txt`。离线检查器重放相同采样顺序，用相同前缀比较设备与标量参考，并单独比较两种数学实现的贪心 ID。

### 注意力模式

默认 `--attention history` 在两个 SM 上分配注意力。多行预填充交替负责奇偶行，短前缀单步解码按头分工。v1 单行解码从第 17 个位置起，每头用两个 warp 分段计算 QK。需要定位差异时可按 `serial`、`reuse`、`multi`、`heads`、`dual`、`history` 的顺序测试[概率复用和并行调度](sm/README.md#注意力分工)。指令模拟器能对拍数值，周期由 RTL 给出。

```bash
make -C sw/ai bench-attention             # debug 模型，4 个输入和 2 个输出
make -C sw/ai bench-attention PRESET=v1   # 4 层，3 个输入和 2 个输出，耗时较长
```

两者均用固定测试权重，逐一运行六种模式的真实 RTL，核对相同的镜像、请求、INT32、逐层结果、KV、logits 和生成 ID。每次在 `build/attention/` 下新建目录。打开 `summary.csv` 比较各模式的注意力周期和完整请求周期。预填充和注意力总计已包括独立的 KV 写入。原目录可用 `python3 sw/ai/bench_attention.py --report DIR` 离线复验。

### 其余算子模式

默认 `--ops columns` 保留单行 LayerNorm 与量化融合。v1 单行的两次独立量化改为按列分工，注意力输出用一个 SM 的四个 warp，FFN 下投影用两个 SM 的八个 warp。选择 `--ops fused` 可回到按行量化。多行预填充取决于调度模式，debug 沿用按行分工，详见[分工规则](sm/README.md#其余算子的分工)。`--ops single` 全部使用单 warp，`gelu` 只并行 GELU，`multi` 在 SM0 上并行四项。注意力由 `--attention` 单独控制。

```bash
make -C sw/ai bench-ops
make -C sw/ai bench-ops PRESET=v1
python3 sw/ai/infer.py --ops multi --attention dual --prompt 'Once upon a time' --verify
```

前两条使用固定测试权重，将注意力固定为 dual，检查六种调度的中间张量、ID、浮点请求和完整周期。结果在 `build/operators/<配置>-<随机后缀>/summary.csv`。这里的 prefill 和 decode 覆盖整步，`bench-attention` 对应两列只覆盖注意力与 KV。离线复查用 `python3 sw/ai/bench_attention.py --operators --report DIR`。

### 量化与除法吞吐

```bash
make -C sw/ai bench-quant
make -C sw/ai bench-quant DIV_SLOTS=4
python3 sw/ai/infer.py --backend rtl --fixture --tokens 2 --verify --div-slots 4
```

RTL 默认每 SM 两个除法槽。`--div-slots 4` 使用独立的 `ai-div4` 构建，与附加加法器组合时使用 `ai-add-div4`。激活仍逐元素执行 FP32 除法和最近偶数舍入。独立测试核对随机值、全零、半整数和每个生产者提供最大值的情况。`build/quant-*/summary.csv` 中的 cycles 只计量化内核的 SM 活动时间。512 列测试预置八个峰值，完整请求需同时统计 `post_gelu` 和 `quant_columns`。从仓库根目录执行 `python3 sw/ai/profile_sm.py 运行目录`，`gemm_ports` 分开记录 32 位与 64 位流量。

### 单行 LayerNorm

`--norm strict` 默认从左到右累加，兼容旧请求。`--norm tree` 用一个 warp 执行固定的求和树。`--norm fast` 让同一 SM 的四个 warp 各处理 32 列，执行同一棵树。后两种模式要求 v1 以及 `--ops fused` 或 `--ops columns`，仅改变单行 128 列的融合调用。多行预填充保留按行并行，词表投影前的末行可以使用 fast。详见[归约次序和共享区布局](sm/README.md#单行树形归约)。

`--verify` 使用所选顺序逐位检查 INT32、隐藏状态、KV、logits 和生成 ID。两种树形模式应相同。相对 strict，舍入差异可能改变长序列生成结果。要求复现旧记录时请保留 strict。

`bench-norm` 的 `residual_norm` 行覆盖流水解码的四 warp 严格归一化，包含残差写回。比较不同版本时用 `active` 查看 SM 活跃周期，`barrier` 是各 warp 等待周期之和。

```bash
make -C sw/ai check-sm NORM=fast
make -C sw/ai bench-norm
make -C sw/ai bench-norm-add
python3 sw/ai/infer.py --backend rtl --fixture --tokens 2 --norm fast --verify
python3 sw/ai/infer.py --backend rtl --fixture --tokens 2 --norm fast --verify --extra-fadd
```

标准与附加加法器的 RTL 构建分别保存在 `sim/run-sim/build/ai` 和 `ai-add`。`--extra-fadd` 或 `make -C sw/ai infer BACKEND=rtl NORM=fast EXTRA_FADD=1` 为每个 SM 增加一条 FP32 加减通路。该选项独立于归约顺序，默认关闭。两个 bench 目标无需训练权重，将 8 组输入的全行打包结果、比例和性能计数保存在 `build/norm-*/`，汇总见 `summary.csv`。完整请求的分项周期保存在运行目录内的 `result.json`。

### Warp 归约对照

```bash
make -C sw/ai bench-warp       # C++ 指令模拟器，默认用 build/run/prompt0 的 16+2 请求
make -C sw/ai bench-warp-rtl   # 同一 RTL 比较两种归约的算子周期
make -C sw/ai bench-history    # 单层注意力，17、32、64、128 个位置
```

前两项固定 `@dual +dual`，用 `TINYAI_SHARED_REDUCE` 切回共享区归约，对拍 INT32、隐藏层、KV、logits 和 ID。没有训练权重时先执行 `make -C sim/simulator test-tinygpt`，然后追加 `MODEL=../../sim/simulator/build/tinygpt/v1`。第三项独立构造输入，包含历史首位置和新增 KV，统计两次启动及额外镜像加载开销。

### 构建与 C 级回归

```bash
make -C sw/ai sim                  # 汇编 SM 并构建 tinygpt-run
make -C sw/ai rtl                  # 加建无波形的 build/ai/run_sim
make -C sw/ai test-sm              # 固定权重，含上下文和异常输入
make -C sw/ai check-sm-rtl-debug   # 固定权重，完整 RTL 4+2
make -C sw/ai check-sm             # 下面导出后，用指令模拟器运行三组 16+16
make -C sw/ai test-prompt          # 已有导出模型和分词器时检查三种输入
make -C sw/ai check-sm-rtl CASE=prompt0
```

默认无波形构建目录位于 `sim/run-sim/build/ai/`，与图形仿真隔离。`check-sm-rtl` 可用 `CASE=prompt0`、`prompt1`、`prompt2` 分别检查已导出的请求。结果在对应的独立请求目录，不会改写训练记录或 [B 级投影对照](#rtl-联合生成) 轨迹。

## TinyStories 实验

从仓库根目录执行。前两步需要联网。训练依赖单独安装到 `sw/ai/build/venv`，不改变系统 Python。模型和数据都在 `sw/ai/build/`，清理构建目录前请保留需要的检查点。以下命令用于 Linux x86-64、小端主机，实测 Python 3.10。

```bash
make -C sw/ai setup
make -C sw/ai fetch
make -C sw/ai prepare
make -C sw/ai train
make -C sw/ai export
make -C sw/ai check-qkv
```

已有相同数据、环境和检查点时，可以直接运行最后两步。另一次实验用不同的 `RUN` 目录，避免覆盖已有记录。快速冒烟可用 `make -C sw/ai train RUN=build/smoke TRAIN_ARGS="--steps 5 --batch 4"`，再用相同的 `RUN=build/smoke` 导出或对拍。

### 数据与分词

[下载脚本](fetch_stories.py)固定 [TinyStories 数据版本](https://huggingface.co/datasets/roneneldan/TinyStories/tree/f54c09fd23315a6f9c86f9dc80f725de7d8f9c64)，读取原始训练文件的前 48 MiB 和验证文件的前 1 MiB，截到最后一个完整的 `<|endoftext|>`。这一前缀子集不代表完整语料分布。地址、大小和校验和保存在 `build/data/source.json`。

[预处理](prepare.py)按故事边界切分，去掉首尾空白，对内容做 SHA-256 去重，剔除与训练集相同的验证故事。ByteLevel BPE 只拟合训练故事，保留全部字节，词表 1,024 项，EOS 为 0。逐篇验证解码还原，再追加一个 EOS。数据目录包含以下文件。

| 文件 | 内容 |
|---|---|
| `train.tsv`、`valid.tsv` | 原文件故事序号、内容哈希、token 起点和含 EOS 的长度 |
| `train.u16`、`valid.u16` | 小端无符号 16 位 ID 流。此次分别为 55,662 篇、16,038,275 个 ID 和 1,320 篇、328,764 个 ID |
| `tokenizer.json`、`vocab.json`、`merges.txt` | 分词器、词表和合并规则 |
| `dataset.json` | 来源、校验和、特殊 ID、3 段验证前缀的原文和 16 个确切 ID |

### 训练与评估

[训练脚本](train.py)将连续 129 个 ID 按 128 步长切窗，前 128 个为输入，后 128 个为标签。先检查未来输入不会影响历史输出，再过拟合两个窗口 30 步。丢弃测试模型，重设种子 42。主模型每步随机取 64 个窗口，使用 AdamW、梯度裁剪 1.0、60 步预热和余弦衰减。默认 1,221 步，共 10,002,432 个训练 token。

验证固定使用前 128 个窗口的 16,384 个标签。训练集词频基线做加一平滑。第 1 步、每 100 步和最后一步评估，最低验证交叉熵对应的模型保存为 `build/run/best.pt`。同目录的 `config.json` 和 `loss.jsonl` 记录参数、运行环境、学习率、损失和墙钟耗时。检查点仅包含模型及验证信息，不含优化器状态。

[导出脚本](export.py)重新加载最佳权重，复核验证交叉熵。在相同验证位置比较 PyTorch FP32 和 W8A8 的困惑度及 Top-1 一致率，结果写进 `metrics.json`。另从最后一个选点标签所在故事之后开始，按相同方式评估其余故事。若还有完整窗口，结果保存在 `held_out`，并记录该部分在 `valid.u16` 中的起始 token。量化评估用 CPU FP32 乘整数值，最大累加绝对值不超过 `512 × 127²`，在 FP32 整数精确表示范围内。C++ 模拟器执行真正的 INT32 点积。

`prompt0` 至 `prompt2` 各保存一组真实权重、输入、生成 ID、逐层张量、命令和校验和。逐步用同一前缀比较 PyTorch 和 C++ 的 FP32 logits，主机 W8A8 与模拟器各自生成 16 个新 ID。每一组的 `prefill.kmeta` 和 `decode.kmeta` 都引用首层实际 QKV 输入和期望输出。`check-qkv` 默认回放 `prompt0`，也可指定 `CASE=prompt1` 或 `CASE=prompt2`，结果在 `build/run/checks/`。

### 扩大语料并评估续写

先完成上面的初始训练和导出。以下命令另建数据和检查点目录，保留 `build/run` 供回归使用。

```bash
make -C sw/ai fetch DATA=build/data128 FETCH_ARGS='--train-mib 128'
make -C sw/ai prepare DATA=build/data128 PREPARE_ARGS='--reuse-tokenizer build/data/tokenizer.json'
make -C sw/ai train DATA=build/data128 RUN=build/run128 \
    TRAIN_ARGS='--init-from build/run/best.pt --steps 2000 --lr 0.0008 --seed 42 --threads 4'
make -C sw/ai export DATA=build/data128 RUN=build/run128
make -C sw/ai check-sm RUN=build/run128
make -C sw/ai compare-stories DATA=build/data128 BASE_RUN=build/run RUN=build/run128
make -C sw/ai story RUN=build/run128
```

沿用原始词表和验证语料。复用分词器时先保留验证故事，随后去除训练集内重复及与验证集重合的故事。128 MiB 前缀得到 146,795 篇训练故事、42,506,577 个 token。训练从原最佳模型加载参数，检查词表哈希，重建 AdamW 并重新预热。先复测起始权重，把它作为第 0 步候选，再按同一验证规则选点。新训练的步数和 token 数从零累计。

[续写评估](evaluate_stories.py)先核对验证流、分词器和导出权重哈希。只取选点区之后的完整故事，按前 32 个 ID 的小端 uint16 字节串的 SHA-256 排序。取 128 个不同前缀，要求后面至少有 48 个 ID、边界后有空格、前缀可分词往返。两个模型使用同一组输入和同一个 C++ W8A8 标量参考。该离线评估不执行 RTL，不写入设备结果。

- **前文匹配**　每篇各用自身和排序中上一篇的 32 个 token 作前缀，第一篇配最后一篇。两次都逐个输入真实下文。跳过交界处 8 个 token，比较接下来 40 个 token 的平均负对数似然。正确前缀损失更低计一次胜出。正的平均差值表示前文降低了预测损失。
- **自由续写**　分别贪心生成和按 `story` 的固定参数采样 48 个 token。只统计首个 EOS 前的续写，取小写英文单词，保留词内直撇号。统计出现重复连续四词的篇数，以及所有四词窗口中超出首次出现的比例。四个单词可能跨越更多 BPE token。另统计至少出现一次句末标点的篇数，仅反映有无句界。
- **人工复核**　查看 `build/run128/stories/pairs.jsonl` 中相同前缀的两份续写，检查人物、指代和事件因果。汇总在同目录的 `summary.json`。前文匹配和低重复率都无法单独证明逻辑连贯。

### 角色与目标物对照

```bash
make -C sw/ai check-continuity
```

[对照脚本](evaluate_continuity.py)使用原版和扩训版导出权重、同一 BPE 与离线 W8A8 参考。在 8 个受控英文场景中各替换两个角色名和两件目标物，组合成 32 个等位置的提示词。每次只替换一处，接相同的提示短语，比较同一个正确名字或物品在两种前文下的整词负对数似然。另用种子 7、42、2026 分别从每个原提示词自由续写 48 个 token，参数同 `story`。统计 EOS 前的续写是否再次提到名字、物品以及两者。按小写完整英文单词精确匹配，保留词内直撇号。代词、所有格和同义词可能漏计。复现原词也不代表事件的因果关系正确。

结果在 `build/run128/continuity/summary.json` 和 `pairs.jsonl`。可用 `BASE_RUN`、`RUN` 和 `DATA` 切换导出目录与语料。用另一词表时需先确认场景内的提示词长度和位置一致。

## RTL 联合生成

本节保留 B 级对照，用来单独测量投影开销。完整 GPU 前向使用上方 C 级入口。

从仓库根目录执行。调试用例只需要 Verilator、模拟器构建工具和 Python 标准库。三组真实请求要先完成上面的 `export`。已有旧版导出文件时也要重新导出，以生成请求和完整的 INT32 对照数据。

```bash
make -C sw/ai check-rtl-debug
for name in prompt0 prompt1 prompt2; do
    make -C sw/ai check-rtl CASE="$name" || exit 1
done
python3 sw/ai/check_rtl.py sw/ai/build/run/prompt0
```

[在线入口](../../sim/run-sim/rtl_tinygpt.hpp)等价于对模型目录执行 `run_sim --tinygpt DIR --perf-log DIR/rtl/perf.log`。推理只读取 `weights.f32` 与 `request.txt`。后者是配置名和十进制输入 ID，`debug` 后接 4 个，`v1` 后接 16 个。输入词嵌入与 LM head 共用同一份权重。[后端布局](gemm_layout.hpp)先上传全部 INT8 权重，每次线性投影再上传本次激活、提交一条同步命令并读回 INT32。读回值与当前输入的主机点积逐一核对后，继续参与下一层或下一步。注意力、KV、位置和词嵌入、归一化、量化与还原、偏置、残差、GELU 和贪心采样留在主机。

[比较脚本](check_rtl.py)在仿真结束后检查参考文件校验和、命令、计数、原始 INT32、逐层输出、KV、logits 与 ID。上面最后一行可以单独复查已有结果。复查旧固定阵列（`a5602e2`）轨迹时追加 `--fixed-array`。每次仿真覆盖该请求的 `rtl/` 张量和表格，性能日志追加，比较脚本读取最后一段。主模型完整仿真较慢，优先用调试用例定位接口问题。

| `DIR/rtl/` 下的文件 | 内容 |
|---|---|
| `commands.tsv`、`results.i32` | 每条命令的 16 字、周期、主机传输字节、GEMM 读写字节和阵列计数。整数结果按命令顺序连续保存，每条为 M×N 个小端 INT32 |
| `steps.tsv` | 从 0 开始的步号、生成 ID、投影总周期及主机前向、仿真回调、整数核对的微秒数 |
| `run.tsv`、`summary.json` | 权重装载周期和耗时、命令数和有效 KV 长度。通过检查后汇总整次请求，`by_step` 保存每步周期、读写量和利用率 |
| `layerL.f32`、`kv.f32`、`logits.f32` | 与导出目录同名 W8A8 张量逐字节比较 |
| `perf.log` | 整个请求的上升沿、分主口流量、RAM 计数复核与阵列利用率 |

`host_us` 计前向与采样，扣除投影回调。`sim_us` 包括上传本次激活、驱动提交、等待与读回，`check_us` 计额外的主机点积及比较。权重装载 `load_us` 单列。以上均为仿真主机墙钟时间。测试台写入每字消耗一拍，读回用 `peek`，不推进 RTL 时钟。板级主机传输和回退成本还需实测。

## 无需训练的固定权重回归

在仓库根目录运行。沿用[模拟器构建环境](../../sim/simulator/README.md)，需要小端主机、C++17、Python 3.10 以上和标准库。无需下载语料或安装训练框架。

```bash
make -C sim/simulator test-tinygpt
cat sim/simulator/build/tinygpt/v1/tokens.tsv
```

[样例生成器](fixtures.py) 用种子 42 生成未训练的 FP32 权重，直接把下表中字符串的 ASCII 字节作为输入 ID。模型使用 1024 项词表，输入嵌入与无偏置的词表投影共享权重。两组请求独立运行，定长贪心生成，平分时选最小 ID。

| 配置 | 层数 × 宽度，头数，上下文 | 输入 | 新 token | GEMM | 投影 MAC |
|---|---|---|---:|---:|---:|
| debug | 1 × 32，2 头，16 | `Once` | 2 | 10 | 126,976 |
| v1 | 4 × 128，4 头，128 | `Once upon a time` | 16 | 272 | 26,476,544 |

这两组未训练权重专用于快速回归。验证集质量和真实投影请使用上面的 TinyStories 流程。

## 验证了什么

1. [C++ 前向](tinygpt.cpp)用 FP32 全前缀重算检查增量推理。逐层输出、KV 和最后一行 logits 均要求有限，容差为 `1e-4 + 1e-4 × abs(参考值)`。同时检查因果性、历史 KV 不变、最后合法位置、非法输入和清缓存后的第二个请求。[独立 Python 复算](../../tb/tests/transformer/check_reference.py)从导出的权重逐个位置计算，用双精度核对每层输出及 logits。
2. W8A8 权重按输出通道、激活按行量化，零点为 0。嵌入查表先还原共享行。主机参考直接计算 INT32 点积。[模拟器后端](sim_gemm.hpp)将 INT8 权重加载一次，经命令环逐条提交 `B_TRANSPOSED` GEMM，等队列清空且状态为 `0x2` 后读回 C。每个 INT32 元素都与主机点积比较。后续算子使用实际读回值，KV、归一化、注意力、GELU 及采样均在主机执行。
3. [回归程序](../../tb/tests/transformer/test_tinygpt.cpp)让三条路径各自使用上一步的贪心 ID。v1 预填充 16 行后已得到第一个新 ID，再解码 15 次。W8A8 主机与模拟器的 16 个 ID 一致。当前样例的 FP32 和 W8A8 在第 6 个新 ID 首次分歧，分别为 163 和 333。后续两者读取的前缀已有差异，不能直接用来估算单步量化误差。

## 复用输出

每次运行更新 `sim/simulator/build/tinygpt/{debug,v1}/`。两套结果合计约 6 MiB，均由 Git 忽略。二进制数组均为连续行主序、小端序，无文件头。

| 文件 | 含义 |
|---|---|
| `manifest.json`、`weights.f32` | 版本、种子、输入、执行命令、文件 SHA-256，以及每个 FP32 张量的字节偏移、形状与大小。主配置共 940,800 个参数 |
| `request.txt`、`simu.results.i32` | 模型配置名与输入 ID，另存模拟器按命令顺序生成的全部原始整数结果 |
| `tokens.tsv`、`commands.tsv` | 从 0 开始的步号、各后端新 ID，以及每条 CP 命令的序号、权重名和 16 个无符号十进制字。词表投影使用 `embedding` |
| `{fp32,w8a8,simu}.layerL.f32` | 第 L 层所有有效位置的输出，按位置、宽度排列。v1 有 31 行，debug 有 5 行 |
| `{fp32,w8a8,simu}.kv.f32`、`*.logits.f32` | 请求结束时完整缓存，顺序为层、K/V、头、位置、头维。logits 每个生成步骤 1024 项 |
| `qkv.w.i8`、`qkv.w_scale.f32` | 首层 QKV 的 W[N,K] 与每个输出通道的比例。浮点权重和偏置在 `weights.f32` 的 `blocks.0.qkv.weight` 和 `blocks.0.qkv.bias` |
| `{prefill,decode}.cmd.u32` | 首层预填充和首次解码各一条完整描述符，v1 的 M 分别为 16 和 1，K=128、N=384 |
| 同前缀的 `input.f32`、`a.i8`、`a_scale.f32` | W8A8 路径首层归一化后的 A[M,K]、量化字节和 M 个行比例 |
| 同前缀的 `c.i32`、`output.f32` | 首层原始 INT32 输出 C[M,N] 及按 `(float(C) × sA) × sW + bias` 还原的结果 |

提取单个算例时，按描述符 word2、word3 写入 A 和 W，按 word4 读回 C。对照 [GEMM 格式](../../docs/CMDS.md#611-gemm矩阵引擎opcode-0x18)。描述符使用完整 DDR 地址，缩小 RAM 的测试配置需要先检查映射范围。

### Tiny 单 SM 的逐周期验证

`--backend tiny` 把 [CpPort](../../tb/harness/tinygpt_zynq.cpp) 接到
`tiny_zynq`。AXI-Lite、CP、SM、矩阵引擎和两路地址转换运行 RTL，PS 侧用测试 RAM
代替外部 DDR。默认使用 `--attention multi --ops multi --schedule batch --norm strict`，
最多 4 个 warp。该后端只有 1 个 FP 除法槽，不支持双 SM 调度。

从仓库根目录运行。训练模型使用已导出的本地权重。

```bash
make -C sw/ai check-tiny-debug
make -C sw/ai check-tiny CASE=prompt0
python3 sw/ai/infer.py --backend tiny --model sw/ai/build/run128/prompt0 \
    --prompt 'Once upon a time, a little rabbit' --tokens 16 --verify
```

`--verify` 在完整生成结束后、写出 `result.json` 前，逐位核对矩阵整数累加、
各层隐藏状态、每步完整 logits 和最终 KV 缓存，另核对采样 ID。日志中的
`Native W8A8 max logit delta` 另行比较原生浮点运算和着色器数学实现。
`device/operations.tsv` 记录每批的周期与 warp 数。周期包含仿真主机的总线事务，
与实板端到端耗时有差别。可将输出的请求目录用于[领航者裸机推理](../../fpga/zynq/ps/README.md)。

# RTL 全系统仿真(`sim/run-sim/`)

**直接运行**　[TinyGPT（Tiny-AI）推理](#tinygpt-推理) · [SG 矩阵乘法](#sg-矩阵乘法) · [SG 图形内核](#sg-图形内核) · [内核与图形示例](#快速开始) · [测试台参数](#测试台参数) · [性能日志](#软件性能日志)

这里把**整颗 GPU 的 RTL 连起来跑真实程序**:host 通过 AXI4-Lite 敲 CP 的 MMIO,
CP 从命令队列取命令、把内核镜像搬进指令 SRAM、启动 SM;两个 SM 执行
`sw/kernels/*.S` 里的内核,访存走共享内存 / 写合并缓冲 / 多主 AXI4 仲裁,
最终落到一块 DDR 模型上。

它是**软件参考模型**(`sim/simulator/`)之外的第二个实现:同一个 `.S` 内核在两
边跑,结果按位对比。参考模型用来验证算法与 ISA 语义,RTL 仿真用来验证硬件。

```
  host (C++ 测试台)
        │ AXI4-Lite
        ▼
      ┌────┐  mem_rd/mem_wr   ┌────────────────┐
      │ cp ├─────────────────►│ cp_mem_adapter │── AXI4 主口 0 ──┐
      └─┬──┘                  └────────────────┘                  │
        │ engine_cmd                                              │
        ├────────────────────►┌──────────────┐                    │
        │                     │    gfx2d     │── AXI4 64-bit ─────┼──► B
        │                     │FILL/BLIT/DRAW │                    │
        │                     └──────────────┘                    │
        ├────────────────────►  gemm_engine ─── AXI4 主口 3 ────────┤
        │ launch / sm_done                                        │
        ▼                                                         │
   ┌──────────────┐   ┌──────────────┐                           │
   │  core (SM0)  │   │  core (SM1)  │                           │
   │ fetch/decode │   │ fetch/decode │                           │
   │ exu/lsu/regs │   │ exu/lsu/regs │                           │
   │ instr_mem    │   │ instr_mem    │                           │
   │ shared_mem   │   │ shared_mem   │                           │
   └──────┬───────┘   └──────┬───────┘                           │
          │ gmem 行读写       │ gmem 行读写                        │
   ┌──────▼───────┐   ┌──────▼───────┐                           │
   │  global_mem  │   │  global_mem  │                           │
   │    + WCB     │   │    + WCB     │                           │
   └──────┬───────┘   └──────┬───────┘                           │
          └── AXI4 主口 1/2 ──┴───────────────────────────────────┤
                                                                 ▼
                                                        ┌─────────────────┐
                                                        │    axi_arb      │
                                                        │ 4 主 → 1 个 AXI4│
                                                        └────────┬────────┘
                                                                 ▼ A
                                                        ┌─────────────────┐
                                                        │ axi_ram_dual    │
                                                        │ A:32b  B:64b DDR│
                                                        └─────────────────┘
```


## TinyGPT 推理

下列命令从**仓库根目录**执行。已经在 `sim/run-sim/` 时，把 `make -C sw/ai` 换成 `make -C ../../sw/ai`。在这两个目录中运行 `make help` 都会显示适合当前目录的命令。

### 先验证 RTL，无需训练

这个目标同时构建参考程序和 Verilator 测试台，需要 Python 3、Make、cpp、C++17 编译器、[Linux Kconfig 的 conf](../../docs/CONFIG.md) 和 Verilator。

```bash
make -C sw/ai check-sm-rtl-debug
```

这一步自动构建测试台，用固定权重和 4 个输入 ID 生成 2 个新 ID。末尾应看到 `PASS 10 GEMM, 2 tokens, hidden, logits and KV` 和 `生成 ID 101 101`。这是数值校验，无需下载语料、安装分词器或输入提示词。

### 用自己的提示词续写

先运行 `make -C sw/ai help` 查看默认模型文件是否齐全。缺少权重时，按 [TinyStories 训练与导出](../../sw/ai/README.md#tinystories-实验) 准备模型，或用 `MODEL=/绝对路径/prompt0` 指定已有导出目录。只有缺少分词依赖时才需要 `make -C sw/ai setup-infer`。

```bash
# 终端贪心生成。看到提示后输入 Once 并按 Enter
make -C sw/ai infer BACKEND=rtl TOKENS=1

# 采样并逐步显示。-s 隐藏 Make 日志
make -s -C sw/ai story BACKEND=rtl STREAM=1 TOKENS=8

# SDL2 窗口。需要 pkg-config 和 SDL2 开发包，Enter 提交，Esc 取消或退出
make -C sw/ai sdl BACKEND=rtl TOKENS=2
```

`make -C sw/ai rtl` 只构建。上述推理命令会自动构建并运行独立的无波形测试台 `sim/run-sim/build/ai/run_sim`。省略 `BACKEND=rtl` 时默认用 C++ 指令模拟器。逐周期仿真要等预填充完成才会显示第一个新 token，建议先用短提示词和 `TOKENS=1`。

终端默认读取 `sw/ai/build/run/prompt0/`，SDL 优先选已导出的 `build/run128`。比较两者时可显式设相同的 `MODEL=build/run/prompt0`，路径相对于 `sw/ai/`。每次终端请求的 `result.json`、`run.log` 和 RTL 的 `perf.log` 在 `sw/ai/build/inference/rtl-*/` 下。更多用法见 [TinyGPT 快速开始](../../sw/ai/README.md#快速开始) 和 [SDL 显示](../../sw/ai/README.md#sdl-显示)。

### 直接调用 run_sim

处理文本请用上面的入口。底层测试台接收已准备好的目录，两种模式的输入不同。

| 选项 | 计算范围 | 传给 `DIR` 的内容 | 输出 |
|---|---|---|---|
| `--tinygpt-sm DIR` | 完整前向（C 级），SM 和矩阵引擎协作，KV 驻留显存 | `infer.py` 创建的请求目录，内含 `sm-request.txt`、`sm.bin`、`weights.f32` | `DIR/device/` |
| `--tinygpt DIR` | 投影对照（B 级），RTL 执行线性投影，主机执行其余算子 | 包含 `request.txt` 和 `weights.f32` 的模型目录 | `DIR/rtl/` |

要重放请求并复核中间结果，见 [SM 重放和检查](../../sw/ai/sm/README.md#重放和检查)。要单独校验投影，可运行 `make -C sw/ai check-rtl-debug`，或用 [已导出模型的联合生成](../../sw/ai/README.md#rtl-联合生成)。`make -C sw/ai help-bench` 列出各项回归和性能对照。

## SG 矩阵乘法

在仓库根目录运行。第一条使用 32×32 的内置输入，第二条用相同数据对比分块版和逐行版，第三条验证三个矩阵都按行存放的非方阵。

```bash
make -C sim/run-sim run-sg KERNEL=matmul ARGS="--warps 8 --no-perf"
make -C sim/run-sim bench-sg-matmul ARGS="--m 32 --n 32 --k 32 --compare"
make -C sim/run-sim bench-sg-matmul ARGS="--m 7 --n 13 --k 11 --row-major"
```

`bench-sg-matmul` 按矩阵尺寸分配独立缓冲区，逐字验证输出和保护区。清单的等待预算同时写入 CP。8 个 warp 的 128×128×128 分块用例实测为 2,035,783 周期，RTL 仿真需要较长时间。布局、参数和测量口径见 [SG 矩阵库](../../sw/sg/lib/README.md)。

## SG 图形内核

在仓库根目录执行 `./sg run life --backend rtl --fb 13x9 --frames 6 --ref life`，每一帧用 CPU 独立复算并检查像素。换成[自己的帧程序](../../sw/sg/README.md#用一个文件做动画)时去掉 `--ref life`。该入口默认关闭 RTL 性能日志，需要日志时用 `make -C sim/run-sim run-sg KERNEL=life ARGS="--fb 13x9 --frames 6"`。

在仓库根目录执行下面的命令。[落日示例](../../sw/sg/sunset.sg)默认使用两个 SM 的全部 8 个 warp，测试台会逐像素校验。`sunset` 是静态图，`--view` 默认渲染一次并保留窗口，按 Esc 或关闭窗口即可结束。

```bash
make -C sim/run-sim run-sg KERNEL=sunset ARGS="--fb 64x40 --warps 8 --view"
make -C sim/run-sim run-sg KERNEL=sunset ARGS="--fb 800x500 --frames 1 --fb-out build/sunset.ppm"
make -C sim/run-sim run-sg KERNEL=sunset ARGS="--fb 64x40 --frames 3 --fps 0 --no-perf"
make -C sim/run-sim run-sg KERNEL=weave ARGS="--fb 64x40 --view"
make -C sim/run-sim check-sg
```

`run-sg` 编译 [SG 源码](../../sw/sg/README.md)，然后加载 `sim/simulator/build/sg/` 下的镜像。`sunset` 和 [weave](../../sw/sg/weave.sg) 只提供 SG 版本。第二条命令无需窗口，输出到 `sim/run-sim/build/sunset.ppm`。`check-sg` 在 RTL 上校验逐帧生命游戏、内置内核、矩阵库、结构体和向量读回。语法和图形库见[语言手册](../../sw/grammer.md)。

`make -C sim/run-sim bench-sg-life` 逐帧核对 Life 的两种邻居读取方式，并检查工作周期和 SM 读取量是否同时下降。汇编、镜像、日志及汇总表保存在当前构建目录的 `perf/bench-*/` 下。参见 [Life 实测](PERF.md#life-邻居列和复用)。

画布越大，逐周期仿真耗时越长。`--fb 800x500` 自动把普通内核的等待预算调到 51,200,000 周期，主机和命令处理器使用相同设置。手动给出 `--max-cycles` 时以手动值为准。第三条命令让内核实际运行三帧，输出的主机耗时包括逐帧提交、等待和校验，窗口保持静态图的时间不计入帧率。

只想看 800×500 的窗口时，使用 `--fb 80x50 --scale 10 --view`，实际计算 4,000 个像素。想快速查看全部 400,000 个像素时，可以用 [C++ 功能模拟器](../simulator/README.md#sg-图形内核)。

## 快速开始

在仓库根目录或本目录运行 `make help` 查看目标、构建变量、运行选项和示例，无需先编译。查看各个命令行参数的详细说明可在本目录运行 `make run ARGS="--help"`。

硬件参数和 MMIO 偏移统一维护在 [defines.vh](../../hw/rtl/defines.vh)。构建时自动同步驱动头文件，接口检查可运行 `make check-config`。详见[配置指南](../../docs/CONFIG.md)。

```bash
# 1) 编译 RTL 和 C++ 测试台，首次构建需要较长时间
make -C sim/run-sim

# 2) 用 make run 跑镜像、清单或场景，测试台参数写进 ARGS
make -C sim/run-sim run ARGS="--image clear --warps 8"
make -C sim/run-sim run ARGS="--image gouraud"
make -C sim/run-sim run ARGS="--image matmul --warps 4"
make -C sim/run-sim run ARGS="--image abs --warps 4"
make -C sim/run-sim run ARGS="--manifest ../../sw/tests/gfx2d_ops/gfx2d_ops.kmeta"  # 2D 清单用例
make -C sim/run-sim run ARGS="--manifest ../../sw/tests/hybrid_frame/hybrid_frame.kmeta"  # 2D + shader 混合帧
make -C sim/run-sim run ARGS="--scene gfx2d --frames 60"       # 2D 应用场景(纯 2D, 无内核)
make -C sim/run-sim run ARGS="--image clear --fst wave.fst"   # 存波形
make -C sim/run-sim run ARGS="--help"                         # 全部选项
```

`--image` 直接写**内核名**(`clear` / `gouraud` / `matmul` / `abs` / `anim`),测试台按
"当前目录 → `sim/simulator/build/` → 可执行文件旁的 `../simulator/build/`" 的顺序
去找 `<名字>.bin`,所以在仓库根目录、在 `sim/run-sim/`、在 `sim/simulator/` 里跑
都一样,不用 `cd`,也不用写 `build/clear.bin`。给相对/绝对路径也照样能用。

**为什么参数不直接跟在 `make run` 后面**:GNU make 会先解析自己的命令行选项,
`--image` 会被它当成非法选项直接报 `unrecognized option '--image'`,所以统一走
`ARGS="..."`。

`--image` 和 `--kernel` 会互相推断,所以少写一个也行:

```bash
make run ARGS="--kernel matmul"                 # = --image matmul --kernel matmul
make run ARGS="--image anim"                    # 内核预设自动取 anim
make run ARGS="--image clear --view --frames 8" # clear 也能开 SDL 窗口
```

两个都给、但指向的不是同一个程序时,测试台会提示一句:预设里的常量区布局与期望
值是按内核写死的,拿 `anim` 的镜像跑 `clear` 的预设只会得到看起来像硬件故障的错。

想少打点字就用别名(它们只是替你写好了 `ARGS`):

```bash
make clear                     # 清屏内核, 校验帧缓冲像素
make gouraud                   # 顶点仿射变换, 逐顶点逐位校验
make matmul                    # 32×32×32 GEMM, 逐元素逐位校验
make abs                       # 逐 lane 取绝对值, 检查真实发散路径
make anim                      # anim 逐帧动画, 4 帧逐像素对拍(无窗口)
make demo                      # anim + SDL 窗口连续显示(关窗 / ESC 结束)
make demo-headless FRAMES=60   # 同 demo 但不开窗口
make check                     # 5 个内核、2D 场景和 2 个清单
make check-cli                 # 逐个选项跑真实二进制(CLI 矩阵,与模拟器共用同一份用例)
```

`make demo` 每帧提交 PARAMS 和 LAUNCH，等待 CP 空闲，再将帧缓冲送到 SDL。该目标默认 32×32、4 warp。`--image anim` 的预设为 64×64，4 warp 首帧的 `work` 为 6,354 拍，连续四帧平均 6,300 拍。仿真运行秒数受主机和波形开关影响。需要缩小画布时可运行 `make demo W=16 H=16 SCALE=16`。

### 显示、校验、波形

三种显示方式可以任选(互不冲突,也可以同时开):

| 选项 | 作用 | 说明 |
|---|---|---|
| `--view` | SDL2 窗口 | 需要 `libsdl2-dev`;启动时会打印 `SDL: video=… renderer=… 窗口 WxH` |
| `--ascii` | 终端 ANSI 真彩色 | 逐帧打印,不需要图形环境 |
| `--ppm-dir DIR` | 每帧写 `DIR/frame_0000.ppm` | 之后可以 `ffmpeg -i frame_%04d.ppm out.mp4` |

"画面"默认取 `--fb-base` 开始的 `w*h` 个 32 位字,每个字当一个 ARGB 像素看。`clear` /
`anim` 写的正是帧缓冲;`gouraud` / `matmul` 不碰帧缓冲,所以它们的默认画面指向自己的
输出区(`0x1000_1000` 的 32×6 个顶点字、`0x1000_2000` 的 32×32 个矩阵字)—— 想换就显式
给 `--fb-base` / `--w` / `--h`。

`clear` 是 memset:`N` 是**总像素数**、`stride` 是并行度(每 lane 隔 `stride` 个写一个),
所以 `--w/--h` 给多大它就填多大(`make run ARGS="--kernel clear --w 64 --h 64 --view"` 是
整幅 64×64 一个颜色)。`gouraud`/`matmul` 的输出大小是内核写死的,给 `--w/--h` 只会多展示
没被写过的内存。

`--frames N` 指定实际渲染帧数。默认无窗口时跑一帧，开窗口时持续渲染，静态的 `sunset` 和 `weave` 只渲染一帧并保持显示。`--fps N` 只限制帧率上限。

校验可以关掉(`--no-check`),用来单独看性能或看画面:默认每个内核都会与参考
模型对拍(clear 逐像素、gouraud 逐顶点、matmul 逐元素、abs 逐 lane、anim 逐帧逐像素)。

波形用 `--fst FILE`，时间轴单位为 ps，每半拍采样一次:

```bash
make run ARGS="--image clear --fst wave.fst --max-cycles 200000"
gtkwave wave.fst        # 或者 surge / verilator 自带的工具
```

波形是**逐拍全信号**的,越跑越大:只跑一个小内核(如 `clear --warps 1`)
或者用 `--max-cycles` 截断,取一段有代表性的窗口就够了。

波形功能在编译期决定,`make` 时用 `TRACE=` 切换:

| `TRACE=` | 效果 |
|---|---|
| `fst`(默认) | 支持 `--fst FILE`,FST 压缩、文件小、GtkWave/Surge 都能读 |
| `vcd` | 支持 `--vcd FILE`(纯文本,文件大得多) |
| `off` | 不编波形支持,编译与仿真都最快 |

FST 需要 lz4 的开发包(`liblz4-dev`,提供 `<lz4.h>` 与 `liblz4.so`)。没装时 `make`
会自动退回 VCD 并打印一行提示,不会编译失败。

切换 `TRACE`、`THREADS`、`EXTRA_FADD`、`DIV_SLOTS` 或编译优化参数时可直接重新执行 Make。构建脚本用 `sha256sum` 从编译参数生成目录名，将模型分别保存在 `$(BUILD)/models/<配置标识>/`，并把 `$(BUILD)/run_sim` 硬链接到当前模型。切回已有配置可复用编译产物，代价是每种配置都占用磁盘空间。并发运行不同配置时请指定不同的 `BUILD`，避免同时切换同一个入口。

`make -C sim/run-sim check-config` 用临时目录检查配置切换和缓存复用，无需编译整套 RTL。`check-sg` 通过 `SG_RTL` 将本次构建的测试台路径传给帧程序，确保自定义 `BUILD` 下的测试使用同一配置。

### 别名的参数

别名支持的变量都不写就用默认值;要传别的参数就直接用 `make run ARGS="..."`。

| 变量 | 默认值 | 作用 |
|---|---|---|
| `WARPS` | 4 | 启动几个 warp(1–8,见下) |
| `W` / `H` | 32 / 32 | anim 画布尺寸(必须是边长 2 的幂的方形) |
| `BOX` | 6 | anim 菱形块边长 |
| `SCALE` | 8 | SDL 窗口缩放倍数 |
| `FPS` | 30 | 限速 |
| `FRAMES` | 空 | 跑多少帧(`make anim` 默认 4,`demo-headless` 默认 60) |
| `ARGS` | 空 | 追加到别名后面的参数(例如 `ARGS="--no-verify --ascii"`) |

例:`make demo W=64 H=64 BOX=10 SCALE=6 FPS=30`、`make anim WARPS=1 FRAMES=20`、
`make clear WARPS=8 ARGS="--ascii"`。

`make lint` 只做 Verilator 静态检查(`--lint-only -Wall`,约 25 s,不生成 C++、
不写 `build/`),改完 RTL 先跑它比全量重编快得多。当前 `gpu_system` 全层次
**零 warning 零 error**。

### warp 数:1–8 都支持

一颗芯片有 **2 SM × 4 warp = 8 个 warp**(`WARP_SIZE=8` lane,所以 64 个 lane)。
`--warps N` 是**全系统**的 warp 数(CMDS §4.2 的放置规则):

- `N ≤ 4`:只启动 SM0,`wid` 0..N−1;
- `N ≥ 5`:SM0 拿 `wid` 0..3、SM1 拿 4..(N−1)，只启用 N−4 个槽;
- `wmov` 给出的是**全局** `wid`(SM1 的基址是 4),所以 `idx = tid + wid*8` 这类
  写法在跨 SM 时仍然连续、不重不漏;
- 带 `bar.sync` 或要求全部 warp 共享同一块存储的内核只能在一个 SM 跑（`num_warps ≤ 4`，CMDS §4.1）。`bar.sm` 可以在两个 SM 上各自同步本地组，两个 SM 之间没有屏障设施。

`gouraud` 由每个 lane 处理一个顶点。手写的 `matmul.S` 由每个 warp 处理 8 行，每个 lane 负责 `tid+8*j` 四列。测试台按实际启动量校验，完整的 32×32 矩阵需要 4 个 warp。两个后端都在常量区偏移 24 写入 `warps*8`，用于协作读取 B。自定义参数块也应写入该值。手写版填零时，warp 0 独自搬完 B。[SG 版本](#sg-矩阵乘法)将该参数用作分块循环的步长，需要填入实际线程数。

镜像(`sim/simulator/build/*.bin`)由 `sw/` 的汇编器生成:

```bash
make -C sim/run-sim images     # = make -C sim/simulator images
```

## 测试台参数

`build/run_sim` 也可以直接在 `sim/simulator/` 下跑(镜像路径相对它),全部选项见
`--help`。常用的:

| 参数 | 含义 |
|---|---|
| `--image NAME` | 内核名(`clear`/`gouraud`/`matmul`/`abs`/`anim`,自动找 `sim/simulator/build/<NAME>.bin`)或镜像路径(默认 `clear`) |
| `--tinygpt-sm DIR` | [完整前向](#直接调用-run_sim)，需要推理请求目录。`--no-check` 省略额外张量转储 |
| `--tinygpt DIR` | [投影对照](#直接调用-run_sim)，需要模型目录。主机逐笔核对 INT32 |
| `--manifest FILE` | 运行 `.kmeta` 清单，支持 2D、GEMM 与 shader 混合命令 |
| `--json FILE` | 清单模式输出机器可读报告(`commands/cycles/checks/failed/ok/exit_code`);非清单模式给 `--json` 是用法错误 |
| `--update-golden` | 清单模式把读回结果写回 `check` 行的黄金文件(重新生成基线) |
| `--kernel NAME` | `clear` / `gouraud` / `matmul` / `abs` / `anim` / `sunset` / `weave` 的预设输入与校验，省略时按镜像名推断，推断不出来就只跑不校验 |
| `--warps N` | 全系统 warp 数(1–8;>4 时 SM0 跑 `wid` 0..3、SM1 跑 4..(N−1)) |
| `--w N` / `--h N` | 画面尺寸(anim 默认 64×64;clear 默认 `warps*8` × 1,给多大就填多大;gouraud 6×顶点数、matmul 32×32) |
| `--box N` | anim 菱形块边长(默认 6) |
| `--frames N` | 渲染帧数，`0` 表示持续提交。`sunset` 和 `weave` 使用 `--view` 且省略帧数时只渲染一次 |
| `--fps N` | 限速(默认 30;`0` = 不限速) |
| `--ascii-cols N` / `--ascii-rows N` | 终端显示时的降采样尺寸(`--view/--ascii/--ppm-dir` 见上表) |
| `--scale N` | SDL 窗口放大倍数(默认 6;画面很扁时自动放大到至少 64 像素高、宽度不超过 1024) |
| `--vsync` | 让 SDL 跟显示器刷新同步(默认不跟,由 `--fps` 限速) |
| `--check` / `--no-check` | 开关参考模型校验(默认开;旧名 `--verify`/`--no-verify` 仍可用并提示) |
| `--fst FILE` / `--vcd FILE` | 导出波形(见上) |
| `--max-cycles N` | 手动指定等待上限。内核和 2D 场景默认 5,000,000 周期，指定画布尺寸时取默认值与 `128 × 宽 × 高` 的较大值。CP 寄存器上限为 `0xffffffff` |
| `--fb-base ADDR` | 显示/读回用的缓冲基址(默认 `0x1000_0000`) |
| `--dump A,L[,FILE]` | 从地址 `A` 导出 `L` 个 32 位字;不给 FILE 打到 stdout,给了就按 4 字节裸写(可重复) |
| `--fb-out FILE` | 把读回的帧缓冲写成 PPM(尺寸取 `--w/--h` 或 `--fb WxH`) |
| `--quiet` | 只留错误输出(脚本/回归用) |
| `--param OFF=VAL` | 按字节偏移覆盖常量区(可重复);`--params a,b,c,...` 是旧的字下标写法,会自动换算并提示。浮点参数必须给**位模式十六进制**(`strtoul(...,0)` 会把 `1.5` 读成 1) |
| `--trace-rtl` | 逐拍打印 CP 状态迁移与 SM 内部状态(旧名 `--trace`;波形请看 `--fst`) |
| `--perf` / `--no-perf` | 开启或关闭软件性能计数和日志，默认开启。关闭后保留原有终端摘要 |
| `--perf-log FILE` | 追加到指定日志，自动创建父目录。相对路径从运行目录起算 |

## 软件性能日志

每次仿真结束时，[C++ 测试台](perf_monitor.h) 将一次运行的统计表追加到可执行文件旁的 `perf/` 目录。按内核、场景或清单名称分文件。默认路径如 `sim/run-sim/build/perf/kernel-matmul.log`。使用 `--quiet` 仍写表，省略路径提示。写入失败会给出警告，保留仿真退出码。已有日志会在 `make clean` 时随 `build/` 清理，长期对照请指定目录外的文件。

```bash
# 在仓库根目录运行
make -C sim/run-sim check
tail -n 16 sim/run-sim/build/perf/kernel-matmul.log
sim/run-sim/build/run_sim --scene gfx2d --frames 3 --perf-log /tmp/scene.log
sim/run-sim/build/run_sim --image clear --warps 8 --no-perf
```

监视器通过 [Verilator 配置](perf.vlt) 保留少量只读信号。在低电平求值稳定后、上升沿之前采样一次。采样不访问 MMIO，不额外推进时钟，无需导出波形。修改 RTL 层级、信号名或总线宽度时，同步检查 `perf.vlt` 和 `perf_monitor.h`。

- **计时窗口**　`total` 包含复位和准备阶段。内核和场景的 `work` 与终端帧区间一致，含命令提交和轮询，跨多帧累计。清单从执行第一项准备工作开始，包含输入、镜像和命令，JSON 中的周期对应 `total`。看 `exit` 区分成功和部分执行。加载失败时单独记录 `load`，校验失败也会保留表格。
- **引擎**　`sm_any` 是至少一个 SM 存在未退休 warp 的拍数，`gfx2d` 取 2D 状态的 BUSY 位。两者同时活动记入 `overlap`，均未活动记入 `neither`。后者可能包含 GEMM、CP、驱动和写回工作，不能直接当作空闲周期。
- **SM**　`active%` 分母为 `work`。`warp_cy`、`bar_cy`、`fp_wait` 分别累计未退休、处于屏障、请求 FPU 未获准的 warp 拍数，可超过墙钟拍数。`fp_issue` 统计 FPU 接受的标量请求，`fp%` 分母是本 SM 的活动拍数。`make -C sim/run-sim EXTRA_FADD=1` 生成 `build/extra-add/run_sim`，启用第二条加减通路。两个端口每拍合计最多接受 2 个请求，因此该比例可能高于 100%。`lsu_cy` 是共享、全局或冲刷调度器忙的拍数，可能与计算重叠。`fetch_gr` 统计获得取指授权的 warp 数。`shared_extra` 和命令缓存命中、缺失取自顶层计数器的窗口差值。
- **AXI**　A 口按 CP、SM0、SM1、GEMM 分列，B 口按 2D、矩阵权重分列。`AR/AW` 计地址握手，`AR_wait/AW_wait` 计上游 valid 为高而 ready 为低的拍数。`R%/W%` 是读、写数据握手拍数各占 `work` 的比例。读字节按拍宽计算，写字节按有效字节选通统计，`strobe%` 表示写数据拍的字节利用率。无分母时显示 0。软件合计与 RTL 两口的事务数和字节数按低 32 位核对，结果见 `AXI vs RTL`。

运行 `make -C sim/run-sim bench` 可复测 21 组负载，明细日志和汇总 CSV 保存在当前构建的 `perf/bench-*/` 目录。用 `BASELINE=/path/to/summary.csv` 可与上次的 work 周期比较。实测对照和瓶颈分析见[性能分析](PERF.md)。

`schedule` 行统计 CP 启动脉冲、全部所选 SM 完成、DOORBELL 写入和 STATUS 读取次数。一次双 SM 启动计一次。`startup` 从分发计到首次 warp 活跃之前，`drain` 统计已运行过但无活跃 warp 且未全部完成的周期。`engines_idle` 是 SM、GEMM 和 2D 都未活跃的周期，包含上传和轮询。`sm_gemm` 统计至少一个 warp 活跃且 GEMM 忙的周期。各计数可能相交。

### 矩阵引擎回归

`gpu_system.sv` 默认启用[双模式 INT8 引擎](../../hw/rtl/tensor/README.md)。顶层参数 `WIDE_GEMM`、`WIDE_GEMV` 和 `PIPE_GEMV` 默认均为 1。可用 `make -C sw/ai rtl-model DIV_SLOTS=4` 构建每 SM 四个除法槽的推理配置。`make -C tb dut DUT=soc_gemm` 验证写回、故障恢复与跨引擎数据可见性。`soc_2d` 显式设 `HAS_GEMM=0`，保留 `test_unsupported_gemm`。`--image matmul` 仍只运行 SM 上的 FP32 内核。

按 [TinyStories 训练与导出步骤](../../sw/ai/README.md)生成清单，运行 `make -C sw/ai check-qkv` 对拍首层 QKV。`cmd gemm` 接收 word2–15。运行时将大于 CP 默认值的 `--max-cycles` 同步到超时寄存器。性能表的 `A/GEMM` 记录 32 位矩阵 DMA，`B/weights` 记录外积和 GEMV 的 64 位权重读。总读量为两列 read_B 之和。`A/CP` 记录命令流。`B/2D` 保持独立。清单只回放单次投影。

[TinyGPT 推理](#tinygpt-推理)中，同一 CP 和 RAM 贯穿全部投影，`--max-cycles` 是每次提交的等待上限。默认双 SM 注意力从镜像的不同入口追加 KV 和处理查询。用 `make -C sw/ai bench-attention` 查看各模式的周期差异及 SM1 活动。

`gemm` 统计 BUSY 拍数、执行乘加的拍数 `mac_cycles` 和有效 `macs`。`lane_pct` 分母是 `64 × mac_cycles`，`busy_pct_used` 分母是 `64 × busy`，后者包含装载和写回等待。`make -C sim/run-sim bench-gemm` 单独扫描阵列，输出 `build/gemm-sweep.csv`。`bench-gemv` 比较固定外积、仅合并、GEMV、装载重叠、GEMV 宽读、写回重叠和外积宽读七组配置，逐形状比较流量和周期。详见[阵列测试与成本](../../hw/rtl/tensor/README.md)。

## 跑一个内核时到底发生了什么

1. 测试台校验镜像头和 CRC，取出 `entry` 和 `flags`。通过仿真 RAM 的主机旁路每拍写入一个字，镜像只上传一次，起始地址为 `0x0200_1000`。
2. 提交 `LOAD_KERNEL`。CP 将镜像装入指令 SRAM 并再次校验。终端单列的加载周期包括主机上传与等待 CP 完成的时间。
3. 每帧将 `PARAMS → LAUNCH` 写入命令环，通过 `CMD_TAIL` 和 `DOORBELL` 发布。CP 写入常量区，按指定 warp 数启动 SM。
4. SM 到达 `bar.sync`、`bar.sm` 或 `exit` 后等待写缓冲排空。所有参与的 SM 成功完成后，CP 发出完成事件并递增 `SEM[0]`。
5. 同步启动时，测试台等 CP 回到 IDLE，检查 `CP_ERROR` 并读回结果。无需再提交队尾 `WAIT`。

**命令流约定**见 [CMDS](../../docs/CMDS.md)。

- 该测试台在 64 B 边界补齐命令。填充时使用合法 NOP，零字的 `len=0` 会触发 `CMD_ERROR`。
- `LAUNCH` 的 `flags` 必须与镜像头 word3 一致,否则 CP 按 `CMDS.md` §5 判
  `CMD_ERROR`。

**逐帧 demo 的环管理**　每帧等到 IDLE 后从当前 TAIL 继续追加，环尾按需填 NOP 并自动折回。anim 的像素数、步长和 FB 基址在首帧上传，后续从偏移 12 开始更新七个字，和 LAUNCH 共用一条 64 B 缓存行。每帧仍更新 SEM[0]，显示前等待完成。

## 与参考模型的对拍

每个内核使用 `--warps 4 --frames 1 --check`。从镜像加载完成开始计算帧周期，包含命令提交与轮询。每个上升沿计一拍。旧版全系统测试台每半拍都计一次，比较时需先将旧值除以 2。独立 cocotb 测试沿用原口径。

| 内核 | 逐位校验范围 | 帧周期 | 帧内 A 口 AR / AW |
|---|---|---:|---:|
| `clear.S` | 32 个像素 | 545 | 9 / 10 |
| `abs.S` | 32 个 FP32 元素 | 370 | 17 / 7 |
| `gouraud.S` | 32 个顶点，坐标与颜色 | 1,224 | 41 / 35 |
| `anim.S` | 64×64 像素 | 6,327 | 13 / 523 |
| `matmul.S` | 32×32 矩阵的 1,024 个元素 | 39,465 | 265 / 136 |

A 口统计 CP、两个 SM 与 GEMM 的所有事务，包含单字读写。B 口统计 2D 事务和矩阵宽读。读字节按成功握手的数据拍宽度累计，写字节按 WSTRB 中的有效位数累计。日志中的“帧区间”覆盖所有被测帧，“总计”还包含装载阶段。复位会清零计数器。

`gouraud`、`matmul` 的计算结果与 `std::fma` 单次舍入结果按位比较。`make check` 还会运行两份清单和 3 帧 2D 场景。两份清单各校验 3,072 个帧缓冲字。详细数据及主机、内核分项对照见[性能分析](PERF.md)。

### 混合帧清单(`sw/tests/hybrid_frame/`)

`schema 2` 支持 `image`、`param` 和 `launch`。`launch warps=8 async` 在命令头设置 ASYNC_LAUNCH，后续独立 GEMM 可以与 SM 并行。清单作者须确认两者没有读写或写写冲突。有依赖时使用默认同步启动。C++ 后端核对结果，实际重叠由 RTL 测量。

`hybrid_frame.kmeta` 用异步 `FILL` 填底部 36 行，`clear.bin` 负责顶部 12 行，最后用 `BLIT` 叠加精灵。两条路径写入互不相交的区域，可以并行。后续 2D 命令等待前一次异步操作完成。两个后端使用同一张黄金图。

RTL 后端把 `FILL → LOAD_KERNEL → PARAMS → LAUNCH → BLIT → FLUSH` 放在同一批。实测 2D BUSY 与 shader 重叠 1,100 拍，历史数据见[同步与异步对照](PERF.md#混合帧的异步收益)。清单复用镜像地址或在命令后追加主机写入时，两个后端都先执行完前一批。RTL 命令环空间不足时也会先提交再回卷。

### 2D 引擎清单用例(`sw/tests/gfx2d_ops/`)

`--manifest` 让 RTL 和 C++ 模拟器跑**同一份**测试描述:清单里的 `setreg/fill/blit/flush`
由 `sw/frontend/manifest.h` 解析成 2D 命令,`mem` 行把 `sprite.bin` 铺进全局内存,
`check` 行在读回后与 `gfx2d_ops.golden` 逐字比较(native 64×48 帧缓冲,3072 字)。
用例覆盖 `SET_REG`(尺寸/stride/格式)、整屏 `FILL`、带 COLKEY + FLIP_X/FLIP_Y 的两次
`BLIT`、scissor 下的裁剪 `FILL` 和 `FLUSH`;退出码、`--json` 报告与 `--update-golden`
在两个后端上完全一致。黄金图由模拟器生成并随仓库提交:`--update-golden` 只在故意改
用例时使用,改完要重新跑 `make -C sim/simulator check` 与 `make -C sim/run-sim check`。

### 2D 应用场景(`--scene gfx2d`)

同一个精灵动画在三个地方跑,几何、命令序列、参考模型只写一份,在
`sw/demo/gfx2d_scene.h`:`sw/demo/gfx2d.cpp`(C++ 全系统模拟器)、本测试台的
`--scene gfx2d`(RTL 上真实跑 2D 引擎)、以及 `gfx2d_scene::Ref`(逐像素参考模型)。
场景每帧是一条完整命令流:`SET_REG`(首帧写画布/stride/格式)、关 scissor、整屏 `FILL`
底色、横幅 `FILL`、开 scissor、两个 `BLIT`(COLKEY;一个带 FLIP_X/FLIP_Y)、最后
`FLUSH` 打信号量。测试台逐帧对照参考模型校验每个像素。

```bash
make -C sim/run-sim run ARGS="--scene gfx2d --frames 60"        # 逐帧校验
make -C sim/run-sim scene2d ARGS="--debug"                      # 带显示/单步的调试入口
make -C sim/run-sim run ARGS="--scene gfx2d --frames 3 --json r.json"
```

`--scene` 与 `--image`/`--kernel` 互斥;清单、内核镜像、场景三条路径共用同一套 CLI、
退出码和 `--json` 字段。场景模式没有镜像,所以不需要 `make images`。

**已知 RTL 问题(与本会话无关,已报给 RTL 侧)**:2D `BLIT` 在"目标起点 `x` 是 8 的倍数、
且宽度 16"时会丢每 8 像素组的第 2、5 个像素;宽度 8 或起点不对齐时不丢。最小复现在
工作区 `temp/rtl_repro/`(未入库)。场景因此把精灵 `x` 取奇数规避;bug 修好后把
`gfx2d_scene.h` 里的 `| 1` 去掉即可。

## 选项回归(CLI 矩阵)

`make check-cli` 运行 83 项（含 GEMM 清单、长度、溢出与异步标记测试），用 `sw/frontend/tests/cli_matrix.py` 把 `--help` 里的每个选项都在**真实 RTL 二进制**上跑
一遍:退出码、输出文本、产物(PPM/dump/JSON/波形)逐项断言;清单用例的相对路径、坏黄金图、
超时映射(`--max-cycles` 不够 ⇒ exit 1 且报 TIMEOUT)、`--json` 无清单等错误路径也在其中。
同一份脚本用 `--backend simu` 跑参考模型,两边的用例集合只差后端专属项。

```bash
make check-cli
# 等价于:
python3 ../../sw/frontend/tests/cli_matrix.py --bin build/run_sim --backend rtl
python3 ../../sw/frontend/tests/cli_matrix.py --bin build/run_sim --backend rtl --only dump   # 只跑名字含 dump 的
```

## 目录

```
sim/run-sim/
├── Makefile            # Verilator 编译 + make run 入口(其余目标都是它的别名)
├── tb_main.cpp         # C++ 测试台: host 侧 MMIO 驱动、命令编码、显示、校验、波形
├── perf.vlt            # Verilator 只读探针
├── perf_monitor.h      # 软件计数和日志
├── PERF.md             # 实测数据与分析
└── rtl/gpu_system.sv   # 系统顶层: CP + 2×core + gfx2d + 2×global_mem + axi_arb + DDR 模型
```

`gpu_system.sv` 里的 `loc_addr()` 把架构地址折叠到 `axi_ram_dual` 的连续存储上
(它只有一块双口内存,不是真的分段地址空间);这只是仿真便利,不影响 RTL 行为。

## 引擎支持范围

2D 引擎通过 64 位 AXI 端口执行 `SET_REG`、`FILL`、`BLIT`、`DRAW` 和 `FLUSH`。矩阵引擎与 CP、两个 SM 共用 32 位 A 口，对齐的 GEMM/GEMV 权重与 2D 共用 64 位 B 口读通道。3D 引擎仍仅有软件模型。内置 `matmul` 由 SM 运行。

`CP_RESET` 同步复位引擎和本地 RAM 的读写状态机，保留已经落盘的内容。请在复位前读取错误寄存器与故障 PC，复位后重新加载镜像。详见 [CMDS §7.3](../../docs/CMDS.md)。

## 变更记录

| 编号 | 内容 |
|---|---|
| 1 | 按编译选项隔离 RTL 模型，增加增量构建检查和 Life 访存对照。 |

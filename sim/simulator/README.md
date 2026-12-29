# simu —— SimpleGPU 功能模拟器

把 `docs/ISA.md`(65 个指令助记符，含 16 种 setp、SIMT 分歧、barrier、错误表)与 `docs/CMDS.md`(命令环、LAUNCH 前置条件、
MMIO、信号量)真正**跑起来**的 C++17 程序。它有两个用途:

1. **调试**: 单步看每一条指令怎么改 lane 掩码、SIMT 栈怎么压/弹、共享内存怎么被 8 个 lane 写。
2. **RTL 的对照物**: 分层回归金字塔里的"模块级 golden model" —— 同一份内核镜像,
   RTL 与这里的**逐元素**(而不是只看第 0 行)结果必须一致。

硬件参数与 MMIO 由 `hw/rtl/defines.vh` 导出。软件选项使用 Linux Kconfig 的 `conf`，首次构建自动采用默认值。详见[配置指南](../../docs/CONFIG.md)。

```
make config               # 可选，设置除法延迟、共享存储冲突计时、严格访存检查
make            # 编译 build/simulator(命令行前端) + demo
make run ARGS="--image clear"                # 汇编 clear.S 并运行(与 run-sim 同一套命令行)
make run ARGS="--image matmul --log m.log"
make run ARGS="--manifest ../../sw/tests/gfx2d_ops/gfx2d_ops.kmeta"   # 2D 引擎清单用例
make run ARGS="--manifest ../../sw/tests/hybrid_frame/hybrid_frame.kmeta"   # 2D + shader 混合帧
make run KERNEL=matmul ARGS="--log m.log"    # KERNEL= 是 --image 的旧糖(仍可用)
make debug KERNEL=matmul          # 直接进交互式调试器
make check                        # 跑全部内核 + 2D 清单用例
make check-cli                    # 逐个选项跑真实二进制(CLI 矩阵,见 sw/frontend/README.md §6)
make test                         # 回归测试(正例 + ISA/CMDS 错误路径 + 运行模式 + 动画)
make test-tinygpt                 # 单跑固定权重的 FP32、W8A8 与 CP 生成回归，已包含在 test 中
make anim DEMO_ARGS="--ascii"     # 动画 demo(sw/demo/anim.cpp, 见 sw/demo/README.md)
```

模拟器与 `sim/run-sim` 共用 [命令行选项表](../../sw/frontend/cli.h)，包括 `--image`、`--warps`、`--param`、`--check`、`--no-check`、`--max-cycles`、`--dump`、`--json` 和 `--manifest`。完整选项见 `--help`，后端专属选项和清单格式见 [前端说明](../../sw/frontend/README.md)。

构建产物:`build/libsimu.a`(除命令行前端外的全部源码)+ `build/simulator` + `build/anim` 等 demo 可执行文件(含 `build/gfx2d`)。
库的形式是为了让 `sw/demo/` 里的 **host 驱动**能直接链接同一套 Machine/CP API —— 也就是
host 驱动可写命令、等待引擎完成并读回结果。

## SG 矩阵乘法

在 `sim/simulator/` 下执行。`run-sg` 使用固定 32×32 输入。自选尺寸时用 `bench-sg-matmul` 自动分配矩阵缓冲区、调整等待预算并校验全部结果。

```bash
make run-sg KERNEL=matmul ARGS="--warps 8"
make bench-sg-matmul ARGS="--m 128 --n 128 --k 128 --compare"
make bench-sg-matmul ARGS="--m 67 --n 95 --k 129 --row-major"
```

`--compare` 比较逐行版和分块版的模拟周期。`--row-major` 让 A、B、C 都按行存放。其他函数和布局说明见 [SG 矩阵库](../../sw/sg/lib/README.md)。

## SG 图形内核

在本目录运行 `../../sg run life` 打开动画，或用 `../../sg run life --frames 8 --ref life --dump last.ppm` 无窗口逐帧校验并保存末帧。该入口复用 [demo 驱动](../../sw/demo/sg_frame.cpp) 连续提交。普通 `simulator` 仍只执行一帧。新建程序见[帧参数与状态](../../sw/sg/README.md#帧参数与状态)。

在 `sim/simulator/` 下运行 `make run-sg KERNEL=sunset ARGS="--fb 800x500 --view"`。落日默认使用全部 8 个 warp，主机会按画布面积调整周期预算。不打开窗口时，把 `--view` 换成 `--fb-out build/sg/sunset.ppm`。两种方式都会校验全部像素。

用 `make run-sg KERNEL=weave ARGS="--fb 96x64 --view"` 可查看二维并行循环、结构体和矩阵变换生成的编织纹理。`make sg` 编译 [SG 示例](../../sw/sg/README.md)，在 `build/sg/` 生成汇编、镜像和导入依赖。`make check-sg` 校验编译器、内核、矩阵库及向量读回。详见[语言手册](../../sw/grammer.md)。

## TinyGPT 推理

在 `sim/simulator/` 目录运行 `make -C ../../sw/ai help` 查看模型文件和常用命令。没有训练权重时可运行 `make -C ../../sw/ai test-sm`，它会检查完整前向、输入边界和显示。

已有[导出模型和分词器](../../sw/ai/README.md#快速开始)时，在本目录运行 `make -C ../../sw/ai infer`，输入英文并按 Enter。该入口自动构建 `build/tinygpt-run`。逐周期仿真请看 [RTL 启动说明](../run-sim/README.md#tinygpt-推理)。

## 1. 运行方式

| 方式 | 命令 | 说明 |
|---|---|---|
| 直接运行 | `build/simulator --image matmul` | 走完整命令流(`LOAD_KERNEL → PARAMS → LAUNCH`),打印统计与结果校验 |
| 清单运行 | `build/simulator --manifest ../../sw/tests/gfx2d_ops/gfx2d_ops.kmeta [--json r.json]` | 按 `.kmeta` 铺输入、提交命令、读回与黄金图逐字比较;`--update-golden` 重生成黄金 |
| 混合帧清单 | `build/simulator --manifest ../../sw/tests/hybrid_frame/hybrid_frame.kmeta` | `schema 2`:同一份清单里先 2D 命令、再 `image`+`param`+`launch` 跑内核、再 2D 命令,按文件顺序执行 |
| 交互调试 | `-d` / `--debug` | `si` 单步、断点、看寄存器/内存/SIMT 栈;支持管道脚本:`printf 'si 3\nc\nq\n' \| … -d` |
| 日志模式 | `--log run.log [--log-level trace]` | 结构化日志(`cycle=… warp=… pc=… level=… at=… msg=…`),可 grep;控制台输出与日志互不干扰 |

启动时先把"这次模拟的关键数据"打出来:硬件规模(SM/warp/lane/线程上限)、**周期模型的前提**、
内核镜像头(magic/entry/size/crc/flags)、CP 配置、**整条命令流**(含参数与线程数),
以及 LAUNCH 分发后每个 warp 落在哪个 SM 的哪个槽位 —— 避免"跑完了不知道跑了什么"。

## 2. 常用选项

| 选项 | 作用 |
|---|---|
| `--warps N` | 启动的 warp 数(1..8);内置内核均默认 4，使用跨 warp 共享和屏障的 matmul 最多 4 |
| `--param OFF=VALUE` | 覆盖常量区参数(`OFF` 是**字节**偏移,必须是 4 的倍数;可重复) |
| `--no-init` / `--no-check` | 不预置输入缓冲 / 不做结果校验 |
| `--direct` | 绕过命令流(`load_img + 直接写常量区 + LAUNCH`),与命令流路径互为对照 |
| `--cp-demo` | 命令流尾部追加 `SIGNAL/WAIT/READ_REG/FENCE/NOP/IRQ`,自检 CP 的依赖与寄存器通路 |
| `--max-cycles N` | 指定周期上限，超时报 TIMEOUT。普通内核默认使用硬件的 `CP_TIMEOUT_CYCLES`，显式指定画布尺寸时取默认值与 `128 × 宽 × 高` 的较大值。手动值优先，旧名 `--cycles` 仍可用 |
| `--div-cost N` | 覆盖 `SIM_DIV_COST`，出厂设置为 8 个发射模型周期 |
| `--trace` | 逐条指令日志(带 cycle/warp/pc) |
| `--dump A,L[,FILE]` | 把全局内存 `[A, A+L)` 按字导出(十六进制 + 浮点);给 FILE 就写文件,可重复 |
| `--fb-out FILE` | 导出帧缓冲为 PPM(尺寸取 `--w/--h` 或 `--fb WxH`) |
| `--quiet` | 只留错误输出(脚本/回归用) |
| `--strict-mem` | 开启未知地址检查。`SIM_STRICT_MEM=n` 时默认警告，配置为 y 后默认报 `NO_MEM_REGION` |
| `--cp-script FILE` | 用脚本定义整条命令流(`nop/load_kernel/params/launch/write_reg/read_reg/signal/wait/fence/irq/gemm/mmio/doorbell`),CP 边界与异常路径的测试入口 |
| `--write-word A=V` | 直接往全局内存写字(可重复;准备测试数据) |
| `--load-extra F@A` | 把一个文件写进全局内存地址 A(可重复;多镜像测试) |
| `--cp-fill N` | 先塞 N 条 8 字 NOP 并让 CP 处理掉,逼出命令环回绕时的 NOP 填充(§2.1) |

退出码: `0` 正常,`1` 用法/IO/命令/CP 错误,`2` SM/架构错误,`3` 结果校验不符 —— 与 `sim/run-sim` 相同,便于 CI 直接用。

## 3. 调试器命令

```
si [n] / s [n]   单步 n 条(默认 1),每条打印反汇编与 pc/mask 变化
c / continue     运行到结束 / 断点 / 错误(会自动推进 CP 命令流)
u <addr>         运行到地址;  b <addr> 设断点;  bd/bc 删/清
p [rN]           寄存器:8 个 lane 并排(或某个寄存器的 8 个 lane 值)
w [n]            切换/列出 warp(含 pc、mask、栈深、退役条数、是否卡在 bar.sync 或 bar.sm)
l / lanes        active_mask 与 p1..p3 的逐 lane 视图
st / stack       SIMT 栈(recov/fall/mask_full/mask_pending/pending)
x <addr> [n]     看全局内存(自动标注所在区域);  xs 看共享内存
dis [addr] [n]   反汇编(标出当前 PC)
state / cmd / stat / mmio / log [n]
set r5 0x10 | set r5.3 0x10 | set pc 0x40 | set mask 0x0f
trace on|off     q 退出
```

## 4. 代码结构

> **构建**: `CXXFLAGS` 带 `-MMD -MP` 并在末尾 `-include` 生成的 `.d` —— 头文件依赖被跟踪。
> 这一条是踩坑加上的: 没有它时改 `include/cp.hpp` 只重编 `src/cp.cpp`, 链出来的可执行文件是
> "新 cp.o + 旧 main.o"的**结构体布局不一致**版本, 表现为随机段错误(`make clean` 才能恢复)。

源码按**模块**分目录: `shader/`(SIMT 核) · `2D-engine/`(固定功能 2D 引擎) · `3D-engine/`(3D 引擎: 透视/深度/校正插值) · `src/`(CP、内存、前端、工具)。
模拟器接口在 `include/`，共享接口从 `../../sw/generated/gpu_config.h` 导入。本地软件配置头文件由 Kconfig 写入 `build/config/include/generated/autoconf.h`。

| 文件 | 职责 |
|---|---|
| `shader/exec.cpp` | 执行引擎: 取指/译码/执行、barrier、访存、错误、FGMT 调度 |
| `shader/inst.cpp` | ALU / FP32 / fma / setp 的 lane 级语义与掩码写回(可单独测试) |
| `shader/decode.cpp` | 模式编译式译码器(`INSTPAT`)+ 保留字段校验 |
| `shader/regfie.cpp` | 寄存器堆(每 lane 一份, 启动清零语义见 ISA §3.1) |
| `shader/trace.cpp` | 指令轨迹(调试器与 `--trace` 共用; `stack_model_check.py` 依赖它的格式) |
| `2D-engine/gfx2d.cpp` | **2D 引擎**(GFX.md): 寄存器、四条命令、定点边方程光栅化、混合、ROP 写缓冲、引擎错误码 |
| `3D-engine/gfx3d.cpp` | **3D 引擎**(GFX.md §10): 齐次顶点 → 透视除法/视口、背面剔除、深度测试、透视校正插值、三条命令 |
| `include/gfx3d.hpp` | 3D 引擎的对外契约(寄存器 0x00–0x40、`0x1A–0x1C`、错误码、状态、统计) |
| `src/cp.cpp` | 命令环、§2.4 校验表、LAUNCH 前置条件交叉核对、信号量、2D/3D 命令分发、矩阵引擎 v1(INT8→INT32) |
| `src/memory.cpp` | 稀疏全局内存、每 SM 共享内存/指令 SRAM、镜像头校验(CRC)、MMIO 边界 |
| `src/debugger.cpp` | 交互式调试器 |
| `src/log.cpp` | 分级日志(控制台/文件/环形缓冲) |
| `src/main.cpp` | 命令行、启动信息、结果校验(clear/gouraud/matmul/anim/abs 的参考模型)、PPM/内存导出、命令脚本 |
| `include/gfx2d.hpp` | 2D 引擎的对外契约(寄存器偏移、命令 opcode、错误码、状态), CP 只经它接触引擎 |

### 4.1 2D / 3D 引擎怎么用(参考模型与测试)

`--cp-script` 可以直接写 2D 命令(与 GFX.md §4 的参数顺序一致), 因而**同一条命令流可以同时喂给
C++ 引擎和 Python 参考模型**, 逐像素比较:

```
setreg 0x00 64          # FB_WIDTH     setreg/gfx 寄存器: GFX.md §3
setreg 0x04 64          # FB_HEIGHT
setreg 0x0c 0           # FB_FORMAT = RGBA8888
fill  0x10000000 0xff00ff00 0 0 64 64      # dst color x y w h        (§4.1)
mem   0x80000000 <顶点字...>                # host 写全局内存(顶点缓冲/源图)
blit  0x80000000 0x10002004 0 20 20 4 4 0x6 0xff00ff00   # §4.2
draw  0x80000000 3 1 2 1                    # vtx count flags signal wait(§4.3)
flush

# 3D(GFX.md §10): 顶点是 8×f32 的齐次坐标 {x,y,z,w,r,g,b,a}
3dsetreg 0x00 64                            # §10.3 的寄存器(深度/视口/剔除/混合)
3dsetreg 0x10 0x20000000                    # DEPTH_BASE: 打开深度测试
3dsetreg 0x14 2                             # DEPTH_TEST = LEQUAL
3dclear 0xff000000 0x3f800000               # 清屏 + 深度清 1.0
3ddraw 0x80000000 3 0                       # vtx_addr count flags(§10.4.3)
```

`tests/gfx2d_ref.py` 是 GFX.md §5/§6 的**独立 Python 实现**(定点边方程、top-left 规则、重心插值、
混合与格式转换的舍入逐条重写), `tests/gfx3d_ref.py` 是 §10 的独立实现(透视除法、视口、背面剔除、
深度测试、透视校正插值;与 C++ 模型一样按 FP32 逐运算舍入,GFX §10.10), `tests/run_tests.py` 的第 ⑪/⑭ 节把两边的帧缓冲(3D 还有深度缓冲)逐位对比 —— 这比
"看起来画对了"强得多: 舍入错一位就会红。

### 4.2 验证整数 GEMM

使用 [可直接运行的 CP 脚本](../../docs/TINYGPT.md#11-先跑一笔标量-gemm) 验证 C=15 和 DONE=1。`--cp-script` 属于软件模拟器，RTL 可通过[清单运行 INT8 矩阵引擎](../run-sim/README.md#矩阵引擎回归)。`--image matmul` 在 SM 上运行固定 32×32×32 的手写 FP32 内核。其他 FP32 尺寸可用 [SG 矩阵乘法](#sg-矩阵乘法)。

`src/cp.cpp` 同步计算 INT8 点积、累加和写回。`gemm_ops_` 每次乘加计 2 次操作，模型没有为矩阵阵列或 DMA 提供周期。后续推理实验先比较同一输入下的 INT32 张量，再比较还原后的激活和生成 ID。

## 5. 已知的规范缝隙(实现按"报错"处理)—— 均已写进 CMDS §8.1/§8.2

- **命令环尾部只剩 4 字节时无法填充**(驱动侧已按 §2 的约定 `set_submit_pad(64)` 规避, 见下): CMDS §2.1 要求驱动用 `NOP` 填到末尾再回绕,但 §6.1 规定 `NOP ≥ 2 字`,
  尾部只剩 4 字节时没有合法填充。用 `--image clear --param 20=0 --cp-fill 126` 固定 6 字参数块可复现该错误。
  `--image matmul --cp-fill 126` 的参数块为 7 字，命令恰好用完尾部空间，LAUNCH 可从队首继续。
- **`wait_id` 的比较值**: CMDS §10.2 只给了"完成计数"与 `WAIT` 的 `>= value` 两种语义,没说命令头的
  `wait_id` 比到多少。本模拟器按"该信号量至少完成过一次(`SEM[id] >= 1`)"实现,并在日志里写明。
- **SM 架构错误没有对应的 `CP_ERROR` 取值**: 已补 `CP_ERROR = 7 = SM_FAULT`(CMDS §8.1)—— §4.3 要求
  "任一 SM 出错 ⇒ 置 `CP_ERROR`",不给取值 host 只看 `CP_ERROR` 会以为一切正常; 定位仍看 `SM*_ERROR`/`SM*_FAULT_PC`(§8.3)。
- **内核访问 MMIO**: 已补 `SM*_ERROR = 6 = MMIO_ACCESS`(CMDS §8.2)。放行会让内核误写 `CP_RESET`/`DOORBELL` ——
  实测一个算错的基址会把 CP 复位掉,而 kernel 却"无错完成"、信号量永不释放; 现在直接停机报错。

## 6. 动画 demo(sw/demo)

`make anim` 跑 `sw/demo/anim.cpp`:画面由 `sw/kernels/anim.S` 逐像素算出,驱动每帧只推进
`PARAMS(帧号+调色板) → LAUNCH(signal) → WAIT`,再读回帧缓冲显示(SDL 窗口 / 终端真彩色 / PPM 序列)。
默认 64×64 约 7.8k 周期/帧(≈30 fps 墙钟),128×128 约 31k 周期/帧。细节与实测表见 `sw/demo/README.md`。

`make gfx2d` 跑 `sw/demo/gfx2d.cpp`:**纯 2D 引擎程序**,一帧里没有 `PARAMS`/`LAUNCH`,只有
`SET_REG`/`FILL`/`BLIT`(颜色键、FLIP_X/Y)/`FLUSH`,最后用 `FLUSH` 的 `sig=0` 打信号量、下一帧 `WAIT`。
每帧约 33 条 2D 命令,逐帧与 demo 内置的 CPU 参考模型逐像素比对:

```bash
make gfx2d DEMO_ARGS="--frames 120 --ppm-dir /tmp/out"
./build/gfx2d --view --frames 120
```

框架的"纯 2D 模式"由 `Spec.image` 留空触发(`sw/demo/demo.hpp`):跳过镜像加载与 `LOAD_KERNEL`,
只跑 `extra_cmds`。清单形式的 2D 验收仍走 `sw/tests/gfx2d_ops/` 与 `sw/tests/hybrid_frame/`。

## 7. 明确的边界

- **`exit` 发生在发散路径里**只记 WARN 不报错: ISA D5 已从汇编层面禁止(谓词化 `exit` 汇编不过),ISA §2.6 也没有对应错误码。
- **`ipdom` 的 recov 有效位**由"下一条**被执行**的 `br.simt`"消费(中间的普通指令不会清它)—— 这是 §5.7 "只对紧随其后的第一条 br.simt 生效"的字面实现。
- **PC 越出指令 SRAM / 未对齐**按 `ILLEGAL_INSTR` 报(取指失败没有单独的文档错误码)。
- **`wait_id` 在依赖不满足时立刻报 `TIMEOUT`**: 本模拟器的命令是顺序执行的,没有别的执行体能在等待期间推进信号量;
  真实硬件应当等到 `TIMEOUT_CYCLES` 才发现(§6.7)。

- **周期是"发射模型"不是时序仿真**: 每 SM 每周期发射 1 条(ISA §8.1)、div/rem 多周期占用、
  共享内存同 bank 异地址串行化 —— 后两条文档没给数值,是模拟器的假设(启动时打印)。
  访存的具体计费:**每条 warp 级 ld/st 只占 1 个发射槽,与它跨几行/几次请求无关**(合并度只统计在
  `访存` 一行的"32B 行请求"里,不折算成拍数);`SIM_SHARED_CONFLICTS=y` 时共享同 bank 异地址按 `Σ(非空 bank 的不同地址数 − 1)`
  加占用拍数,这条语义由 `tests/sh_conflict.S` / `sh_twobank.S` / `sh_noconflict.S` 三个用例守着
  (v0.3 修过一个 bug:空 bank 也减 1,把单个 bank 的冲突抵消成 0)。
  它回答"指令数/占用槽/是否被 barrier 卡住",不回答"综合出来多少 MHz"。
- **模型边界**　2D、3D 和 INT8 GEMM 都实际执行功能计算。未模拟对应的流水、DMA、缓存与写缓冲时序。FP16 和 GEMM 重量化仍未实现。
- **架构错误一律硬停**(ISA §2.6): 非法指令、未对齐访存、发散下的 `bar.sync` 或 `bar.sm`、缺 `ipdom` 的发散、
  队列/镜像校验失败 —— 全部报错并给出 `FAULT_PC` + 出错指令 + 现场寄存器,不静默继续。

## 8. 测试

`make test` 先运行 `check-config`，再跑 `tests/doc_consistency_check.py` + `tests/isa_ref_check.py` + `tests/stack_model_check.py` + `tests/run_tests.py`(**129 项**, 其中第 ⑪/⑭ 节是 2D/3D 引擎与参考模型的逐像素对拍):

- **文档一致性**: `tests/isa_ref_check.py` —— ISA.md §5 的指令表 ↔ 汇编器 ↔ 译码器三方对照 + 位域往返
- **正例**: clear/gouraud/matmul/abs/anim 结果校验 + 与独立参考模型逐元素比对(abs 是 §7.4 的逐 lane 条件内核,实测 4 次压栈/8 次收敛);
  7 层嵌套发散(`tests/nested7.S`)检验 SIMT 栈(LIFO、每帧一次切路径 + 一次弹栈)
- **反例**: `BAD_ALIGN` / `BAR_DIVERGENT` / `ERR_NO_RECOV` / `ILLEGAL_INSTR` / barrier 死锁 /
  `LAUNCH_REJECT` / CRC 不符 / `SIMT_OVF` 的不可达性论证
- **运行模式**: `--direct` 与命令流结果一致、调试器脚本、日志文件内容、CP 命令自检
- **CP 边界**: 命令环回绕时的 `NOP` 填充(§2.1)、尾部仅剩 4 字节时的可诊断报错
- **CP 边界(独立复核发现的问题逐条回归)**　消费到环末时两种尾指针均正确折回、 `GEMM_STATUS` 可读且 INT8 GEMM 算对、`SM*_ERROR` 可写(清错后能重新 LAUNCH)、
  §4.1 前置条件顺序、`kernel_pc=0x04` 的分发、两个 SM 装不同镜像被拒、`CMD_QUEUE_SIZE=0` 不崩、`PARAMS` 越界不中止、
  `signal_id` 保留区、内核碰 MMIO 报 `MMIO_ACCESS`
- **CLI 选项矩阵**（含 GEMM 清单、长度、溢出与异步标记测试，共 72 项） `make check-cli` 用 `sw/frontend/tests/cli_matrix.py` 把 `--help` 里的每个选项
  在真实二进制上跑一遍(退出码 + 产物 + 错误文本),与 RTL 前端共用同一份用例;
- **独立模型**: `tests/stack_model_check.py` 按 ISA §2.3.3 从零实现一遍路径推进规则(不用模拟器的代码),
  把"执行过的 PC 序列"与模拟器 `--trace` 逐条比对 —— 这是防止"参考模型与实现一起错"的那一层

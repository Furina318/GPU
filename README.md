# SimpleGPU

一个自顶向下、文档驱动的简单级 GPU:从指令集、命令处理器、着色器核,一路到 2D 引擎、3D 引擎、矩阵引擎与共享 AXI4 内存子系统;带两套可运行的参考模型(RTL 仿真 + C++ 全系统模拟器)、一套自定义着色语言的编译器,以及覆盖"正例 + 错误路径"的回归测试。

**从这里开始读**:想写内核 → [SG 入门](sw/sg/README.md) 和 [ISA 手册](docs/ISA.md);想写驱动 → [命令集手册](docs/CMDS.md);想画 2D/3D 图形 → [图形引擎手册](docs/GFX.md);想改 RTL → [系统接口规格](docs/SPEC.md) 与各模块的 `*.md` 设计说明。

## 用 SG 做动画

在仓库根目录运行 `./sg run life` 打开生命游戏窗口。空格暂停或继续，右方向键单步，Esc 退出。运行 `./sg new life mine.sg` 复制一份，改动 `evolve` 函数后执行 `./sg run mine.sg`。窗口、参数和状态双缓冲由驱动处理。另有[波纹示例与帧参数说明](sw/sg/README.md#用一个文件做动画)。

```bash
./sg run life --headless --frames 16 --ref life --dump last.ppm
./sg run life --backend rtl --fb 13x9 --frames 6 --ref life
```

## TinyGPT 推理

从仓库根目录运行 `make -C sw/ai help` 可查看默认模型目录及缺少的文件。首次使用建议先做固定权重校验。准备自己的提示词时，请先按 [TinyGPT 快速开始](sw/ai/README.md#快速开始) 配置导出模型和分词器。

```bash
# 无需训练，使用固定测试权重
make -C sw/ai test-sm              # 指令模拟器
make -C sw/ai check-sm-rtl-debug   # 完整 RTL 前向

# 已有模型后，选一条运行，输入英文并按 Enter
make -C sw/ai infer                          # 终端贪心续写
make -s -C sw/ai story STREAM=1 TOKENS=8     # 采样并逐步显示
make -C sw/ai infer BACKEND=rtl TOKENS=1     # 在 RTL 上试一个新 token
make -C sw/ai sdl                            # SDL2 窗口
```

默认用指令模拟器。Make 命令加 `BACKEND=rtl`，直接调用 `infer.py` 加 `--backend rtl`。首次输出需等待预填充完成。参见 [RTL 启动与日志](sim/run-sim/README.md#tinygpt-推理)、[提示词和文件输入](sw/ai/README.md#输入提示词)、[流式输出](sw/ai/README.md#rtl-安静流式输出) 和 [SDL 显示](sw/ai/README.md#sdl-显示)。

### 实现与性能

[TinyGPT 计划](PLAN.md)的完整前向已接通。输入 ID 后，[SM](sw/ai/sm/README.md) 计算嵌入、归一化、量化、注意力与 GELU，维护显存中的 KV。[矩阵引擎](hw/rtl/tensor/README.md)复用 64 个乘法器执行 GEMM 和单行 GEMV。注意力预填充按头和行分到两个 SM，解码从第 17 个位置开始分段。多行 LayerNorm 和激活量化按行并行，v1 单行独立量化按列分给 4 或 8 个 warp，LayerNorm 可选[同一 SM 内四个 warp 协作](sw/ai/README.md#单行-layernorm)，FFN 按行或按列分组。主机加载模型、分词、提交命令并从 logits 采样。3 组训练权重请求已通过 [C 级全系统 RTL 验收](sw/ai/PERF.md#110-流式输出和访存优化)，共 48 个新 token 与量化参考一致。[预填充宽读、GELU 融合和混合显示](sw/ai/PERF.md#115-宽读融合与混合显示)使用现有两个 SM 和每 SM 两个除法槽。

默认流水调度支持[单行 GEMV 与后处理重叠、四个 warp 协作归一化](sw/ai/PERF.md#118-单行-gemv-与四个-warp-协作)。prompt0 的 16+16 严格推理相对上一版流水调度平均每步解码周期减少 9.43%。用 `make -C sw/ai bench-decode` 单独测量 GEMV 分段收益。

v1 默认流水调度在输入达到 16 行时启用[预填充分段](sw/ai/PERF.md#119-预填充分段与单行切分点)，让 SM 后处理与下一段矩阵计算并行。在此基础上，[后处理合并和注意力流水](sw/ai/PERF.md#120-合并后处理与注意力流水)让 prompt0 的 16 行预填充从 1,957,978 拍降至 1,929,141 拍，减少 1.47%。用 `make -C sw/ai bench-stages` 逐项复测。

## 1. 系统一览

```
                    host(SDL / demo)
                          │  AXI4-Lite(MMIO)
                    ┌─────▼──────┐
   命令环 / 信号量  │     CP      │──engine_cmd──► 2D 引擎(填充/位块/三角形/混合)
   常量区 / 镜像    │ 命令处理器  │──engine_cmd──► 3D 引擎(透视/深度/透视校正, 模型)
                    │             │──engine_cmd──► INT8 矩阵引擎（8×8）
                    └──┬──────┬──┘
                sm_launch│      │dma
                    ┌───▼─┐  ┌─▼───┐        ┌──────────────┐
                    │ SM0 │  │ SM1 │◄──────►│  内存子系统   │
                    └─────┘  └─────┘  AXI4  │ 共享/指令 SRAM│
                 4 warp × 8 lane / SM       │ + AXI4 主口    │
                                             └──────────────┘
```

| 单元 | 规模 |
|---|---|
| 着色器核(SM) | 2 个;每核 4 warp × 8 lane = 32 线程;每个 lane 有 32 个 32 位通用寄存器，整数与 FP32 共用，另有谓词 p0–p3 |
| 指令集 | RV32IMF 子集 + SIMT 扩展(`br.simt` / `ipdom` / `bar.sync` / `bar.sm` / `exit` / `tmov` / `wmov` / `reduce.*` / `shfl.*`)，无字节访存、无 atomics(见 [ISA §10](docs/ISA.md#10-已知限制与扩展路线)) |
| SIMT 栈 | 每 warp 8 级,帧含 fall_pc / mask_pending |
| 存储 | 每 SM:指令 SRAM **2×16KB 双 bank**(每 bank 4096 字，可预加载下一个 kernel)+ 共享 SRAM 16KB(8 bank) |
| 命令处理器 | 环形命令队列、256 个信号量、内建 MMIO 从口，顺序分派并跟踪异步 SM 和 2D 完成事件 |
| 2D 引擎 | 5 条命令(填充 / 位块传送 / 三角形光栅化 / 设寄存器 / 冲刷);C++/Python 模型完整,RTL 已实现 **SET_REG/FILL/BLIT/DRAW/FLUSH**(ARGB8888/RGB565、字节 strobe、8 项 ROP(64-bit 相邻行 64B 合并)、AXI 读/写、目标读 + 混合 0/1/2、s32.16 光栅化、重叠拒绝、`BUS_ERROR`) |
| 3D 引擎(模型) | 3 条命令(设寄存器 / 清屏 / 绘制);齐次顶点、透视除法、深度、透视校正;FP32 确定性插值;仅模拟器 |
| [矩阵引擎](hw/rtl/tensor/README.md) | INT8 GEMM 命令 `0x18`，INT32 写回，支持两种 B 布局、非紧凑步长和 C_ACCUM |

## 2. 快速开始

硬件接口统一维护在 [defines.vh](hw/rtl/defines.vh)，软件模拟选项在 [Kconfig](sim/simulator/Kconfig)。调整方法和限制见[配置指南](docs/CONFIG.md)。

需要 Python 3、g++（C++17）和 make。C++ 模拟器还需 Linux Kconfig 的 `conf`，常见 Linux headers 或 linux-kbuild 包中已包含该工具。RTL 仿真使用 Verilator，见第 3 节。SDL2 仅用于可选的帧缓冲窗口。

```bash
# 1) C++ 全系统模拟器:汇编内核并运行
cd sim/simulator
make                      # 编译模拟器与 demo
make run ARGS="--image clear"      # 汇编 sw/kernels/clear.S 并执行,校验结果
make check                # 跑全部内核 + 2D 清单用例
make run ARGS="--manifest ../../sw/tests/gfx2d_ops/gfx2d_ops.kmeta"   # 2D 引擎清单用例
make anim                 # 动画 demo(单帧渲染)
make cube                 # 3D demo(旋转立方体)
make gfx2d                # 纯 2D 引擎 demo(精灵队列: FILL/BLIT/颜色键/翻转/scissor)
                          # 同一份场景也能跑 RTL: make -C sim/run-sim run ARGS="--scene gfx2d"
make debug KERNEL=matmul  # 单步调试

# 2) 回归测试
make test                 # 文档一致性 + ISA 参考检查 + 栈模型 + 正/负用例
make check-cli            # 逐个选项跑真实二进制(CLI 矩阵)

# 3) 自定义着色语言
make run-sg KERNEL=abs    # 编译并运行 SG 示例，用内置参考结果校验
make run-sg KERNEL=sunset ARGS="--view --fb 160x100 --warps 8"  # 用 SG 向量、函数和颜色库画落日
make run-sg KERNEL=weave ARGS="--view --fb 96x64"  # 用二维并行循环和小矩阵画编织纹理
make bench-sg-matmul ARGS="--m 128 --n 128 --k 128 --compare"  # 比较 SG 分块与逐行矩阵乘法
make sg                   # sw/sg/*.sg → build/sg/ 下的 .S 和 .bin
make check-sg             # 编译器、汇编器和 SG 内核回归

# 4) RTL 单元/子系统测试(cocotb + Verilator)
cd ../../tb && make setup       # 一次性:安装固定版本 Verilator 到 tb/.tools
make test                 # 默认: 14 个关键 DUT / 188 个用例(快速回归)
make test-all             # 全部 36 个 DUT 配置 / 335 个用例(含叶子模块)
make diff-2d              # 用 C++ 和 Python 逐像素检查 32/64 位 DRAW 输出
make dut DUT=cp           # 单个 DUT;可加 TEST=<正则> 过滤用例

cd ..
# 5) RTL 全系统仿真:整颗 GPU(CP + 2×SM + 内存子系统 + DDR)跑真实内核
make help                                             # 查看 RTL 仿真选项和示例，无需编译
make -C sim/run-sim                                   # 编译 RTL 与 C++ 测试台
make -C sim/run-sim run ARGS="--image clear --warps 8"      # 唯一入口: 参数都写进 ARGS
make -C sim/run-sim run ARGS="--image anim --view"          # SDL 窗口逐帧显示
make -C sim/run-sim run ARGS="--image matmul --fst wave.fst" # 存 FST 波形
make -C sim/run-sim check     # 5 个内核、2D 场景和 2 个清单
make -C sim/run-sim check-sg  # 同一套主机参数和校验器，运行 7 个 SG 内核
make -C sim/run-sim bench     # 21 组性能测试，含 anim 与 GEMM 串行、并行对照
make -C sim/run-sim check-cli # RTL 侧的 CLI 选项矩阵(与模拟器同一份用例)
make -C sim/run-sim run ARGS="--manifest ../../sw/tests/gfx2d_ops/gfx2d_ops.kmeta"  # 同一份清单跑在 RTL 上
make -C sim/run-sim run ARGS="--manifest ../../sw/tests/hybrid_frame/hybrid_frame.kmeta"  # 2D + shader 混合帧
make -C sim/run-sim run ARGS="--scene gfx2d --frames 60"                    # 2D 应用场景(与 demo 同一份场景)
```

`--image` 直接给内核名(`clear` / `gouraud` / `matmul` / `abs` / `anim`)或镜像路径,测试台自己到
`sim/simulator/build/` 里找对应镜像,不必 `cd`、也不必写 `build/clear.bin`;
`--kernel` 会按 `--image` 推断,反过来也成立,所以两个写一个就够。
`--view`(SDL 窗口)/ `--ascii`(终端真彩色)/ `--ppm-dir DIR`(逐帧写 ppm)
任选,`--check/--no-check` 开关校验,`--fst FILE` 存波形;`make run ARGS="--help"` 列出全部
选项。为什么参数不直接写在 `make run` 后面:GNU make 会先吃掉 `--image` 之类自己的
选项(报 `unrecognized option`),所以统一走 `ARGS="..."`。

模拟器与 RTL 两个前端共用同一套命令行、同一份 `.kmeta` 清单、同一套退出码
(0 通过 / 1 用法·IO·命令/CP / 2 SM·引擎 / 3 校验不符),实现见
[`sw/frontend/`](sw/frontend/README.md)。两边的每个选项都由
`sw/frontend/tests/cli_matrix.py` 在真实二进制上跑一遍(`make check-cli`),
新增选项必须同时加一条矩阵用例。

## 3. 目录结构

| 路径 | 内容 |
|---|---|
| `docs/` | ISA、CMDS、GFX、SPEC 四份手册，配置指南、推理计划与变更存档 |
| `hw/rtl/core/` | SM 侧 RTL:取指、译码、执行、写回、访存(LSU)与 `core.sv` 顶层 |
| `hw/rtl/cp/` | CP:命令译码、寄存器、AXI4-Lite 从口、CRC、22 态 FSM;`cp.md` 是设计说明 |
| `hw/rtl/mem/` | 指令/共享 SRAM、行读写 + 写合并、区域解码、AXI 仲裁、CP 访存适配、性能计数 |
| `hw/rtl/fpu/` | FPU(译码、FMA、除法、格式转换、仲裁) |
| [`hw/tiny-rtl/`](hw/tiny-rtl/README.md) | FPGA 单 SM 外设，含共享执行单元、INT8 矩阵引擎及精简 2D |
| [`fpga/zynq/`](fpga/zynq/README.md) | XC7Z020 参考工程，含 PS7、SmartConnect、复位、DDR 地址窗口和 Vivado 实现脚本 |
| `hw/rtl/gfx2d/` | 最小 2D 引擎:`SET_REG`/`FILL`/`BLIT`/`DRAW`/`FLUSH`、ARGB8888/RGB565、字节 strobe、8×32B ROP、AXI4 读/写;`gfx2d` 与 GEMV 共享 64-bit 读通道 |
| `sim/simulator/` | C++ 全系统模拟器:参考模型(`src/`、`shader/`、`2D-engine/`、`3D-engine/`)、内核校验、demo、调试器 |
| `sim/run-sim/` | RTL 全系统仿真:Verilator 测试台把 CP + 2×SM + GEMM + 2D 引擎 + 内存子系统连起来跑 `sw/kernels/*.S` |
| `sw/` | 汇编器 `assembly.py`、sg 语言编译器 `compiler.py`、内核 `kernels/*.S`、[TinyGPT 训练和推理](sw/ai/README.md)、demo `demo/`、语言手册 `grammer.md` |
| `tb/` | cocotb 测试平台:36 个 DUT 配置、335 个用例;默认 `make test` 跑 14 个关键 DUT,`make test-all` 跑全部;`README.md` 是测试指南 |

## 4. 文档地图

| 我想… | 读 |
|---|---|
| 写 shader 内核 | [`docs/ISA.md`](docs/ISA.md)(§2 执行模型、§4 指令格式、§5 指令参考、§7 内核示例、附录 A 汇编语法) |
| 写 host 驱动 / 管理 CP | [`docs/CMDS.md`](docs/CMDS.md)(§2 队列、§3 命令表、§6 命令格式、§7 MMIO、§8 错误码、§10 同步) |
| 用 2D/3D 引擎画图 | [`docs/GFX.md`](docs/GFX.md)(§2 格式、§3 寄存器、§4 命令编码、§5 光栅化、§6 混合、§10 3D 引擎) |
| 用 SG 写内核 | [入门与示例](sw/sg/README.md) · [FP32 矩阵库](sw/sg/lib/README.md) · [语言手册与迁移说明](sw/grammer.md) |
| 复现性能数据 | [RTL 测试台](sim/run-sim/README.md)、[性能分析](sim/run-sim/PERF.md) |
| 修改共享参数或模拟器默认值 | [配置指南](docs/CONFIG.md) |
| 开发矩阵引擎与模型推理 | [TinyGPT 推理设计与使用](docs/TINYGPT.md) |
| 实现/修改 RTL | [`docs/SPEC.md`](docs/SPEC.md)(§2 地址归属、§3 信号级接口)、[`hw/rtl/cp/cp.md`](hw/rtl/cp/cp.md)、[`hw/rtl/fpu/README.md`](hw/rtl/fpu/README.md)、[`tb/README.md`](tb/README.md) |
| 让整颗 GPU 跑起一个内核 | [`sim/run-sim/README.md`](sim/run-sim/README.md)(系统拓扑、测试台参数、命令流契约) |
| 查"为什么这么设计" | [`docs/HISTORY.md`](docs/HISTORY.md)(ADR、被否决的方案、跨文档冲突) |

权威归属:地址空间与接口契约归 SPEC;命令编码与 MMIO 归 CMDS;指令语义归 ISA;2D/3D 参数/寄存器/光栅化规则归 GFX。同一事实只在一处定义,其余引用(见 [SPEC §5](docs/SPEC.md#5-与其它文档的关系权威归属))。

## 5. 当前状态

**已实现并验证**

- 指令集与着色器核:`fetch` / `simt_stack` / `instr_mem` / `decode` / `exu` / `lsu` / `core` 全部实现并有 cocotb 覆盖;五个内核在参考模型上全部跑通(clear / gouraud / matmul / abs / anim)。
- RTL 全系统:`sim/run-sim/` 里 CP + 2×SM + 内存子系统 + 2D 引擎 + 矩阵引擎 + DDR 连起来,`clear` / `gouraud` / `matmul` / `abs` / `anim` 五个内核与参考模型**逐位一致**，帧周期见[全系统实测](sim/run-sim/README.md#与参考模型的对拍),`sw/tests/gfx2d_ops/` 与 `sw/tests/hybrid_frame/`(2D + shader 混合帧)的清单用例在两个后端逐字一致;2D 与对齐的 GEMM/GEMV 权重读取共享 64-bit AXI 读通道（CP、两个 SM 和 GEMM 共用 32 位仲裁器，双口共享 DDR）。
- FPU 覆盖双路 FDIV、带标签写回、有限数、NaN、次正规数和五种舍入模式;C++ 参考模型 `make test` 全绿(129 项)。
- CP 的 27 个 cocotb 用例覆盖镜像容量边界、环末回卷、命令分派、寄存器、异步信号量依赖、错误与复位,`--werror` 零 lint 警告。
- 内存子系统:共享内存(bank 并行 + 冲突计费)、合并器、写合并缓冲、行读写、区域解码、4 主 AXI 仲裁(CP/SM0/SM1/GEMM) + 2D 与矩阵引擎共用的 64-bit 读通道、性能计数器都有独立用例。
- 2D 引擎:填充 / 位块传送 / 三角形光栅化 / 混合,与 Python 参考模型逐像素对拍;`sw/tests/gfx2d_ops/` 用清单描述 SET_REG/FILL/BLIT(COLKEY/FLIP)/scissor/FLUSH 并由黄金图逐字校验。**RTL 最小版**已实现 `2D_SET_REG`/`2D_FILL`/`2D_BLIT`/`2D_DRAW`/`2D_FLUSH`(ARGB8888 整字、RGB565 半字 strobe、scissor 裁剪、`2D_STATUS`/`2D_ERROR`)，并作为独立 64-bit AXI master 接入 SoC;`2D_BLIT` 已实现 v1(源 AXI 读通路、ARGB↔RGB565 转换、翻转、颜色键、非紧凑 stride、scissor),FILL/BLIT 支持目标读 + `BLEND_MODE` 0/1/2;52 个 `gfx2d` + 52 个 `gfx2d64` + 9 个 `soc_2d` 集成用例覆盖引擎本体、端到端 FILL/BLIT/DRAW、SM 访存与复位;DRAW 用 s32.16 边方程 + top-left + bbox,颜色按重心插值;BLIT 源/目标重叠直接 `BAD_PARAM`,AXI 读/写错误映射 `BUS_ERROR(7)`。
- 3D 引擎(模型):透视除法/视口/背面剔除/深度/透视校正;FP32 确定性插值,C++ 与 Python 两个模型逐像素、逐深度值对拍;`cube`/`pyramid`/`blocks`/`split` demo 全覆盖;RTL 未实现。

**已知限制**(详细后果见 [ISA §10](docs/ISA.md#10-已知限制与扩展路线))

- 无字节/半字访存、无本地内存/栈、无 FP16/FP64、无 atomics/ballot、无纹理采样、无指令缓存。
- 每 kernel ≤ 8 warp（`bar.sync` 要求 ≤ 4 且同 SM，`bar.sm` 仅同步本 SM）;SIMT 栈深 8;指令 SRAM 每 bank 4096 字。[满容量镜像](hw/rtl/cp/cp.md#93-流式装载) 共 16 KiB，32 B 头下最多 4088 条指令。
- CP 顺序分派命令，支持一项异步 LAUNCH 与一项异步 2D 操作重叠。访问同一缓冲区时，驱动需安排好依赖和同步。
- 仿真 SoC 默认开启 8×8 对称 INT8 阵列，符合条件的单行矩阵自动切换 GEMV，尚未实现 REQUANT。内置 `matmul` 通过 SM 执行。
- 3D:无近平面裁剪(`w<=0` 整块丢弃)、无纹理/uv、无三角形带/索引、无 MSAA;3D 的 RTL 尚未实现;当前覆盖用 bbox(span 已在 GFX §5.6 定义,尚未启用)。

## 6. 约定

- 文档与实现必须同时改;改动摘要追加到各文档的"变更记录"表,编号唯一递增(`docs/HISTORY.md` 只存档过程,不是权威)。
- 模块设计见 [硬件目录](hw/README.md)。系统手册描述当前接口，开发安排见[项目计划](PLAN.md)，实测结果见 [TinyGPT 实验记录](sw/ai/PERF.md)。
- 每条规则引到具体章节(`§N.M`),交叉引用只指向存在的编号;`sim/simulator/tests/doc_consistency_check.py` 会机械校验这些约束,`make test` 的通过与否以它为准。
- 仓库面向学习:规模化数字(周期数、吞吐)都是设计目标或实测估算,不是签核数据。

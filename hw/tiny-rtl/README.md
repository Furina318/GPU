# Tiny GPU · 面向 FPGA 的单 SM 微架构

[tiny_gpu.sv](tiny_gpu.sv) 是可独立综合的 GPU 外设。Tiny 将双 SM 系统精简为 **1 个 SM、4 个 warp、每个 warp 8 个 lane**，保留 INT8 矩阵引擎和矩形填充、拷贝通路。板上 CPU 将命令、内核和输入写入与 GPU 共享的 DDR，通过 AXI4-Lite 提交工作。GPU 自行取命令并访问 DDR。

## 微架构

```text
CPU ── AXI4-Lite ──► CP / 命令缓存 ──┬──► SM0 (4 warp × 8 lane)
 ▲                    │             ├──► INT8 GEMM / GEMV
 └───── irq ──────────┘             └──► 2D FILL / BLIT

CP + SM0 + GEMM ────► A 口 32 位 ──┐
                                  ├──► 板级互连 / DDR ◄──► CPU
2D + GEMM 权重读取 ─► B 口 64 位 ──┘
```

[原版 SM](../rtl/core/core.sv) 为每个 warp 实例化取指、译码、执行和访存逻辑。[Tiny SM](core/tiny_core.sv) 为各 warp 分别保存执行状态，让它们轮流使用同一条流水线。

| 资源 | Tiny 的实现 | 对执行的影响 |
|---|---|---|
| 前端与写回 | 一套取指、译码逻辑和一个向量写口 | 每拍最多启动一次取指，长指令可与其他 warp 的指令重叠 |
| 执行单元 | 8 路 ALU，共享整数乘除和浮点单元，常用乘加另配一路 | 普通整数指令整组执行，乘加按相邻 lane 配对，除法逐 lane 执行 |
| 片上存储 | 指令、通用寄存器、共享内存和矩阵分块用 BRAM，SIMT 栈和写合并数据用分布式 RAM | 大数组同步读取，小数组支持按栈顶或行号直接取数 |
| 专用引擎 | 64 个 INT8 乘法器复用为外积或点积阵列，2D 只保留矩形操作 | 矩阵和像素数据直接走各自的 DMA 通路，不占用 SM 的向量写口 |

综合文件以 [sources.f](sources.f) 为准。Tiny 复用 `../rtl` 中的命令处理器、指令存储、译码器、全局访存和矩阵控制逻辑。板级互连、地址变换、DDR 控制器、时钟复位和中断控制器由[板级工程](../../fpga/zynq/README.md)提供。仿真主机、地址压缩、RAM 模型和性能探针均在综合边界外。

### 命令分发与内核装载

1. **发布命令。** CPU 更新 `CMD_TAIL` 并写门铃。[命令缓存](../rtl/cache/cmd_cache.sv)有 64 个 64 B 行，覆盖默认的 4 KiB 命令环。重新发布的行失效，缓存利用空闲的 CP 访存端口预取。[CP](../rtl/cp/cp.sv) 按队列顺序取命令并校验，再将矩阵和 2D 命令的头与载荷送往选中的引擎。
2. **装载镜像。** [指令 SRAM](../rtl/mem/instr_mem.sv) 有两个 16 KiB Bank。CP 执行 `LOAD_KERNEL` 时，交替使用两个行缓冲接收镜像并逐字写入非活动 Bank。镜像头、指令区 CRC 和 SRAM 装载完成信号均通过检查后，CP 记录可供下次启动的 Bank。异步内核运行时可以预装下一份镜像。
3. **启动 SM。** `LAUNCH` 检查入口 PC、镜像标志和目标 SM，切换取指 Bank，向 SM0 发出一拍启动脉冲。顶层设置 `SINGLE_SM=1`、`HAS_DRAW=0`。镜像掩码 1 和广播掩码 3 均装入 SM0，允许启动 1 至 4 个 warp。只选 SM1、超过 4 个 warp 或提交 DRAW 会报告 `CPERR_CMD`。
4. **等待完成。** 同步启动等到 SM 完成才推进队列。异步启动允许 CP 先推进 `CMD_HEAD`，由完成监视器跟踪 SM，完成后再处理信号量和启动完成中断。异步 2D 有独立的监视器。后续命令若依赖异步结果，可用 `FENCE` 等待两者完成。仅凭 HEAD 追上 TAIL 无法判断异步结果是否可用。

### Warp 调度与三级流水线

[tiny_core](core/tiny_core.sv) 用三组位图记录 warp 状态。[轮询调度器](core/tiny_rr.sv) 从 `active & ~waiting & ~inflight` 中选择一个仍在运行、未等待屏障且没有在途指令的 warp。读指令 SRAM 时置位 `inflight`，普通指令执行完、数学结果写回或 LSU 报告完成时清除。每个 warp 最多有一条指令在途，整个 SM 最多有四条。同一 warp 的下一条指令读寄存器时，上一条指令已完成。

下图以四个 warp 连续执行依赖前一结果的 ADDI 为例。F 为取指，D 为译码和读寄存器，X 为执行和写回。W0′ 表示 W0 的下一条指令，假设没有分支和写口冲突。

```text
Cycle    1     2     3     4     5     6     7
  F     W0    W1    W2    W3    W0′   W1′   W2′
  D      ·    W0    W1    W2    W3    W0′   W1′
  X      ·     ·    W0    W1    W2    W3    W0′
```

只有 W0 时，它最早在第 4 拍再次取指。四个 warp 交错时，流水线填满后每拍可完成一条向量 ADDI。若 W0 发出加载，执行级把地址和掩码交给 LSU，W0 等待返回，调度器继续从 W1 至 W3 中选择。实际吞吐还受共享执行单元、写口和访存反压影响，见 [SM 周期对比](#sm-周期对比)。

### 分支、谓词与寄存器堆

[tiny_front](core/tiny_front.sv) 为每个 warp 保存 PC、活动掩码、收敛点和 8 层 SIMT 栈。四个栈共用一个访问口。普通指令更新本 warp 的 PC 时，前端可以为另一个 warp 取指或处理收敛。分支执行时独占栈口一拍。指令语义见 [ISA](../../docs/ISA.md)。

- `ipdom` 记录下一处分支的收敛 PC。`br.simt` 按谓词分组，仅当两组均有活动 lane 时压栈，先执行跳转路径。栈帧保存收敛 PC、顺序路径 PC、原掩码和顺序路径掩码。
- 到达收敛点时，若还有待执行的顺序路径，前端切换 PC 和掩码，否则弹栈并恢复原掩码。每次只处理一层，共用同一收敛点的嵌套分支会重复检查。路径标志独立存放，切换路径只需改一位，栈帧可保留在分布式 RAM 中。

每个 lane 以 `{warp, 寄存器号}` 寻址 128 个 32 位字。复制三份 BRAM 提供三个同步读口，译码时并行读出三个源操作数，写回时按有效 lane 同步更新三份副本。`LAUNCH` 一拍清除有效位，未写过的寄存器读零，`r0` 禁写。谓词按 warp 和 lane 单独保存，初始值为 `p0` 真、`p1` 至 `p3` 假。带谓词的指令用活动掩码与谓词结果的交集控制参与运算的 lane。

### 执行单元与写回仲裁

[tiny_alu](core/tiny_alu.sv) 的 8 个 lane 并行处理整数运算、比较、地址生成和 shuffle。长指令在执行级分流到 [tiny_math](core/tiny_math.sv) 或 [tiny_lsu](core/tiny_lsu.sv)。核心按 warp 保存目的寄存器、有效掩码和发出指令的 PC，供结果写回和故障定位。

```text
                 ┌── tiny_math (FPU / MDU) ─────────┐
GPR (3 reads) ───┼── tiny_alu ──────────────────────┼──► GPR (1 write)
                 │       └── address ──┐            │
                 └── store data ──────►tiny_lsu ────┘
                                         ├── shared BRAM
                                         └── global_mem / WCB ◄──► AXI A
```

`tiny_math` 按 warp 缓存操作数，用 `todo` 标记尚未发射的 lane，用 `pending` 标记尚未得到结果的 lane。FPU 和 MDU 独立轮询，每次选取一个 warp 中编号最小的待发射 lane，按 `{warp, lane}` 标签收集结果。若选中偶数 lane 且紧邻的奇数 lane 也有效，支持配对的指令可同时发射这两个 lane。孤立的 lane 走主通路。

| 运算 | 主通路 | 第二条通路 |
|---|---|---|
| 整数乘除 | [MDU](core/mdu.sv) 用 DSP 计算扩展符号位后的乘积，支持高半乘积。非零除数用 32 步恢复除法 | 只计算 MUL、IMAD 的低 32 位 |
| 浮点运算 | [FPU](../rtl/fpu/fpu.v) 支持乘加、转换、除法和开方等操作 | 仅保留浮点加、减、乘和融合乘加流水线 |
| 有序归约 | 以首个有效 lane 的第二源操作数为初值，按 lane 升序逐项运算，每步等待上一步返回，最后广播结果 | 不参与归约，保留逐步舍入顺序 |

两条浮点乘加通路都用 [fma_unit](../rtl/fpu/fma_unit.v) 的 DSP 实现，将两个 24 位有效数相乘得到 48 位精确乘积，复用对齐、舍入、次正规数和特殊值处理逻辑。[逐位开方](core/fsqrt.sv)每拍消耗两位被开方数，正有限非零输入迭代 24 次后按余数舍入，省去末级试平方的乘法链。

**三个来源共用一个向量写口。** 加载结果必须当拍接收，优先级最高。数学指令在 `pending` 清零后参加写回轮询，若遇到加载返回就保留结果。普通 ALU 指令需要写通用寄存器且写口被占用时，`hold` 保持流水线各级，待写口空闲后继续。分支等无需写通用寄存器的指令可与长指令写回同拍执行。

### 共享内存与全局访存

[tiny_lsu](core/tiny_lsu.sv) 为每个 warp 保留一个请求槽，轮询选取一条访存指令。发出任何传输前，先并行检查所有有效 lane 的字对齐、地址范围和访问权限。两类访存复用同一套数据重排逻辑，地址的 `[4:2]` 位决定数据放到哪个位置。

| 地址映射与冲突 | 共享内存 | 全局内存 |
|---|---|---|
| `[4:2]` | 8 个 Bank 中的一个 | 32 B 行内的字偏移 |
| 高位 | `[13:5]` 选择 Bank 内的行 | `[31:5]` 选择全局行，按行号升序处理 |
| 多个 lane 访问同一个字 | 读广播，写取最低编号 lane | 读同一份返回数据，写取最高编号 lane |

**共享内存。** 16 KiB 分成 8 个 512×32 位 BRAM Bank。每轮每个 Bank 选择一行，不同 Bank 可并行，同 Bank 不同行分轮处理。例如，8 个 lane 从地址 0 起访问连续字，一轮即可完成。若步长为 32 B，8 个地址都落在 Bank 0，需要八轮。复位后用 8 拍并行清除各 Bank 的有效位，未初始化的字读零。再次 `LAUNCH` 时保留共享内存的内容和有效位。

**全局加载。** 单行请求被 [global_mem](../rtl/mem/global_mem.sv) 接收后，LSU 将 warp 编号和各 lane 的字偏移放入四项队列，立即转去处理其他请求。响应按序返回，队首的偏移将一行数据分发给各 lane。跨行加载要逐行拼接，和共享内存加载共用结果寄存器，两者都要先等已发出的单行加载返回。

**写合并与读转发。** 顶层启用 `GATHER_PARTIAL` 和 `MULTI_READ`，使用 [wcb](../rtl/mem/wcb.sv) 的 8 行 × 32 B 写合并缓冲。每个字有独立写使能，数据用分布式 RAM 保存，标签与有效位分开存放。

- 全局存储的所有行进入缓冲后，LSU 就可以释放该 warp。稀疏行可额外等待最多 15 拍以合并后续写入。行写满、缓冲满或收到冲刷请求时取消额外等待。写出时每行发一个 8 拍突发，靠 `WSTRB` 保护未写的字。
- 加载先按字查找缓冲和在途写，缓冲中的新值优先。需要转发时先等此前的读返回，再保存当前行的转发数据和掩码。所需字全部命中就直接返回，部分命中则发起整行读，仅用 DDR 数据补齐缺失的字。

### 屏障、退出与错误

`bar.sync` 和 `bar.sm` 共用同一套屏障逻辑。两者都要求当前 warp 的活动掩码全满且 SIMT 栈为空，否则报告 `SMERR_BAR_DIVERGENT`。到达屏障的 warp 置位 `waiting`，执行 `exit` 的 warp 清除 `active`。当 `active == waiting` 且没有在途指令时，SM 从 `RUN` 进入 `FLUSH`。此时剩余 warp 已全部到达屏障，或所有 warp 均已退出。

`global_mem` 等到写合并缓冲为空、最后一笔写响应返回后才给出 `flush_done`。若仍有活跃 warp，SM 清除等待位并恢复执行，否则回到 `IDLE` 并向 CP 报告完成。这个顺序保证存储指令释放 warp 后，屏障和内核完成仍会等待外部写入结束。

非法指令、分支发散时缺少收敛点、栈溢出或访存错误会使 SM 进入 `FAULT`。LSU 报错时使用保存的指令 PC，延迟写响应报错时故障 PC 记为 `0xffffffff`。清错只清除错误记录，退出故障态需复位，见[复位边界](#复位边界)。

### INT8 矩阵引擎

Tiny 复用 [gemm_engine](../rtl/tensor/gemm_engine.sv) 的描述符、DMA、累加和写回逻辑。`TINY_GEMM` 只替换分块存储与乘法器的实现，软件沿用[原有矩阵命令](../rtl/tensor/README.md)。

- **装载。** [8 组 Bank](tensor/tiny_gemm_bank.sv) 各存一行 A 和一列 B，每侧各 512 B。A 拆成高、低两个 32 位 RAM，独立写入、并行读出。B 用固定字节写使能，普通布局按列打包，转置布局每次写 4 或 8 B。这两种写法便于 Vivado 推断 BRAM。
- **计算。** [64 个有符号 INT8 乘法器](tensor/tiny_int8_mul.sv) 映射到 DSP，保留模块边界以免两种累加路径各复制一套乘法器。GEMM 每次沿 K 推进一步，执行 8×8 外积。M=1、B 转置、K 是 8 的倍数且 A、B 行距按字对齐时，GEMV 将同一阵列组织成 8 个八路点积，每次沿 K 推进 8 项。
- **重叠与写回。** GEMV 满 8 列时，第 8 列刚收到的数据直接送入阵列，与 A 和前 7 列的同步读出对齐。INT32 部分和跨 K 段保留，全部算完才逐字写回 C。满足[写回重叠条件](../rtl/tensor/README.md#64-位供数与写回重叠)时，A 口写上一块 C 的同时，B 口可装载下一块权重。

### 默认显示配置

[tiny_rect](gfx2d/tiny_rect.sv) 只保留 ARGB8888 的 SET_REG、FILL、BLIT 和 FLUSH，省去光栅化、插值和像素缓存。FILL 从命令载荷取色，BLIT 先读源像素，两者共用写通路。目标和所需源地址均按 8 B 对齐且行内至少剩两个像素时，一次处理两个像素。其他情况用写选通更新单个像素，每笔写收到响应后再推进。

源和目标首地址以字节为单位，按 4 B 对齐。目标地址指向矩形首像素，坐标用于边界检查，最后一行不得越出帧缓冲。支持显式行距，BLIT 源与目标范围不得重叠，标志填零。混合、裁剪与颜色键须关闭。

需要 RGB565、翻转、裁剪、混合等功能时额外定义 `TINY_FULL_2D`，选择 [gfx2d](../rtl/gfx2d/gfx2d.sv)，仍然关闭 DRAW。该配置需要单独综合核算面积。执行 `python3 tb/run.py --dut tiny_gpu_full2d --werror` 验证兼容路径。

### 两路 AXI 主口

- **A 口，32 位。** [axi_arb](../rtl/mem/axi_arb.sv) 对读、写独立仲裁，CP 优先，SM0 与 GEMM 轮询。三个请求方合计最多四笔同 ID 读和一笔写。每次 AR 握手将请求方编号入队，直到对应 RLAST 握手才出队。仲裁器按队首编号将响应送回 CP、SM 或 GEMM，LSU 再将 SM 的响应送回具体 warp 和 lane。
- **B 口，64 位。** 2D 独占写通道。矩阵引擎读取转置 B 时，若当前段首地址、行距和段长都按 8 B 对齐，就与 2D 轮流使用 B 口读通道。仲裁结果从 AR 受阻时起保持到 RLAST 握手。其余矩阵读和全部 C 写回均走 A 口。
- **写地址缓冲。** 两路各有一个 [tiny_aw_buffer](tiny_aw_buffer.sv)。内部主设备提交写地址后即可发送写数据，即使下游等到 WVALID 才拉高 AWREADY，双方也能继续握手。

## 接入 CPU 和共享内存

在已打开的 Vivado 工程中执行 `source /path/to/GPU/hw/tiny-rtl/add_sources.tcl`，然后在板级顶层实例化 `tiny_gpu`。脚本追加源文件、头文件路径和宏，板级顶层和时钟约束由调用方管理。若手动接入，按 [sources.f](sources.f) 的顺序以 SystemVerilog 读取，相对路径起点为本目录，添加 `../rtl`、`../rtl/fpu` 头文件目录，定义 `TINY_GEMM`。工程中的 `mdu` 和 `fsqrt` 只编译本目录的版本。避免递归导入整个 hw 或 sim 目录。

| 接口 | 板级连接与约束 |
|---|---|
| `clk`、`rst` | 全部接口共用时钟，高有效同步复位。异步 CPU/DDR 时钟需在外部跨域。 |
| `s_axi_*` | AXI4-Lite 从口，32 位数据，控制窗口 4 KiB。板级互连解码基址，传入低 12 位偏移。CPU 使用 4 字节对齐的整字访问。零写选通无操作，任意非零选通按整字写。 |
| `m_axi_a_*` | 32 位地址、32 位数据。CP、SM 全局访存、矩阵普通读取与结果写回。最多四笔同序读和一笔写。 |
| `m_axi_b_*` | 32 位地址、64 位数据。2D 读写及对齐的转置权重读取。读仲裁保持到 RLAST，默认 2D 同时只等待一个写响应。 |
| `irq` | 高电平有效，由 IRQ_STATUS 与 IRQ_ENABLE 按位相与后归约。先读取并处理事件，再写 IRQ_STATUS 清全部事件，结合队列和引擎状态复查完成条件。 |
| `fabric_rst` | 输出，包含硬复位和 CP 软复位，作用于 GPU 数据通路。不可直接接回 GPU 的 rst。 |

两路主口输出 AXI 突发所需的地址、长度、大小、类型、写选通和响应握手信号。外部按单 ID 顺序返回响应，按所选互连补齐 ID 和属性信号，需要时增加位宽转换。[Zynq 封装](../../fpga/zynq/tiny_zynq.v) 使用 Vivado 模块引用和地址窗口接入 PS。

### 复位边界

在真实互连上，只能在确认所有主口事务排空后单独软复位 GPU。故障时若仍有在途读写，需要平台隔离并处理残余事务，或协调复位相关端点。仿真用例会同步复位 RAM 的事务状态，不能据此推断板上忙时复位安全。

### 地址与缓存

两路主口均使用 [GPU 字节地址](../rtl/defines.vh)。默认命令环在 `0x01000000`（4 KiB），常量在 `0x02000000`，镜像在 `0x02001000`，信号量在 `0x03000000`，帧缓冲在 `0x10000000`，DDR 数据区从 `0x80000000` 开始。板级工程须为实际使用的各区预留互不重叠的物理内存，保证 A、B 口及 CPU 对相同缓冲区的映射一致。不要截断高位或沿用仿真的 `loc_addr`。

驱动可实现 [CpPort](../../sw/driver/cp_port.h) 的 `mmio_read/write` 和 `peek/poke`，分别访问设备寄存器和映射后的共享内存，硬件可沿用空的 `tick`。使用 [Gpu](../../sw/api/gpu_api.h) 时显式设置 `set_warps(4)` 或更小。使用非一致性缓存时，发布前清理命令与输入的脏缓存行，做好输出缓冲所有权转移，用内存屏障保证数据先于 TAIL 和门铃可见。完成后同步并失效输出缓存行，再由 CPU 读取。详见[队列协议](../../docs/CMDS.md)。

### 首次 CPU 联调

以下顺序对应 [test_cpu_nop](../../tb/tests/tensor/test_tiny_gpu.py)，从复位后的空队列开始。寄存器地址均为相对控制窗口的偏移。

1. 读 `CP_STATUS(0x00)` 确认 bit 0 为 1、bit 2 为 0，读取 `CMD_HEAD(0x08)` 得到默认基址 Q。
2. 在共享内存 Q 和 Q+4 写入 `0x00020000`、`0xffffffff`，即两字 NOP，无等待和信号。完成缓存维护和写屏障。
3. 向 `CMD_TAIL(0x0c)` 写 Q+8，再向 `DOORBELL(0x10)` 写 1。
4. 设置轮询超时，等待 HEAD 等于 Q+8 且状态回到 IDLE。检查 `CP_ERROR(0x04)` 为 0。然后可验证 FILL + FLUSH、矩阵 3×5 和单 SM 内核。

## 面积结果

Vivado 2024.1 在 `xc7z020clg400-1` 上实现的 [Zynq 参考工程](../../fpga/zynq/README.md#综合与布局布线)包含 PS7、三路 SmartConnect、地址窗口和复位 IP。以下版本均启用 GEMM。当前版布线后使用 **87.50% 的 LUT，满足 30 MHz 时序约束**。

| 布线后整机 | 时钟 | Slice LUT | FF | BRAM Tile | DSP | WNS | WHS |
|---|---:|---:|---:|---:|---:|---:|---:|
| 串行 Tiny | 25 MHz | 31,906 | 15,683 | 48.5 | 73 | +8.538 ns | +0.022 ns |
| 上版交错 Tiny | 25 MHz | 45,931 | 25,180 | 48.5 | 73 | +7.609 ns | +0.040 ns |
| 当前 Tiny，四笔并发读、双路乘加 | 30 MHz | 46,551 | 23,671 | 48.5 | 81 | +3.759 ns | +0.033 ns |

布线后，写合并缓冲从 3,860 个 LUT 和 2,343 个 FF 降至 1,579 个 LUT 和 292 个 FF。整机比上版增加 620 个 LUT、8 个 DSP，减少 1,509 个 FF，BRAM 用量不变。

### 历史独立综合基线

下表记录引入多 warp 交错执行前的资源取舍。各行在同一器件上独立综合，约束为 10 ns，不含板级互连。该约束用于综合优化，实际时序以布线后报告为准。

| 独立综合顶层与配置 | Slice LUT | FF | BRAM Tile | DSP |
|---|---:|---:|---:|---:|
| 独立 GEMM 参考版 | 15,251 | 4,131 | 64 | 0 |
| 独立 GEMM Tiny | 6,675 | 3,152 | 16 | 64 |
| [双 SM 完整版，开启 GEMM](../../fpga/README.md) | 348,933 | 112,927 | 136.5 | 136 |
| 第一阶段，共享执行单元 | 81,007 | 28,034 | 36.5 | 112 |
| 第二阶段，串行访存、精简 2D 和共享前端 | 33,352 | 14,959 | 36.5 | 82 |
| 第三阶段，串行 Tiny，BRAM 寄存器堆、分离栈标志和逐位开方 | **28,324** | **12,050** | **48.5** | **73** |

独立 GEMM 将乘法映射到 64 个 DSP，配合分块存储改写，BRAM 用量从 64 降至 16 个 Tile。第三阶段的寄存器堆用 24 个 RAMB18 换取三路并行读，前端栈映射为 14 个 RAM32M，逐位开方省下 9 个 DSP。各阶段同时改动了多个模块，跨层优化也会影响资源分布，面积差以顶层总量为准。

## SM 周期对比

[同一组测试](../../tb/tests/core/test_core.py)使用 Verilator，从 LAUNCH 后统计到完成，含初始化和退出排空，排除镜像上传。参考列为原版的单个 SM。各版本均使用测试行内存，隔离 AXI 和 DDR 对结果的影响。

| 工作负载 | 原版 SM | 串行 Tiny | 上版交错 Tiny | 当前 Tiny |
|---|---:|---:|---:|---:|
| 1 warp，32 条依赖 ADDI 和一次全局写 | 165 | 209 | 124 | 124 |
| 4 warp，同上 | 171 | 821 | 175 | 175 |
| 4 warp，每个 warp 288 条依赖 ADDI 和一次全局写 | 1,195 | 4,917 | 1,199 | 1,199 |
| 4 warp，读写、屏障、乘法、浮点转换和加法 | 216 | 941 | 229 | 197 |
| 1 warp，8 次共享内存求和 | 1,444 | 2,896 | 1,219 | 1,219 |
| 1 warp，8 次有序归约 | 368 | 412 | 403 | 403 |
| 4 warp，新增 128 条 MUL | 512 | — | 1,088 | 576 |
| 4 warp，新增 128 条 IMAD | 512 | — | 1,088 | 576 |
| 4 warp，新增 128 条 FMA | 1,216 | — | 1,184 | 672 |

最后三行统计每个 warp 执行 40 条与 8 条依赖指令的周期差，共 128 条 warp 指令，覆盖 1,024 个 lane 运算。结果逐 lane 对拍。串行 Tiny 未测这三项。

- **交错执行。** 每个 warp 从 32 条增加到 288 条 ADDI，扣除启动、写出和退出后，四个 warp 共增加 1,024 条向量指令。串行 Tiny 用 4,096 拍，两版交错 Tiny 和原版 SM 都用 1,024 拍。仅启用一个 warp 时，交错 Tiny 每条新增 ADDI 需要 3 拍。
- **双路乘加。** 相邻 lane 配对缩短了 MUL、IMAD 和 FMA 的执行时间。有序归约仍需逐 lane 等待前一结果，周期保持不变。

### TinyGPT GELU 单算子

[Zynq 封装回归](../../tb/tests/tensor/test_zynq.py)用四个 warp 原地处理一行 512 个 FP32 [GELU](../../sw/ai/sm/gelu.inc) 激活值。从 CP 发出 LAUNCH 到 SM_DONE，上版交错 Tiny 用 22,370 拍，当前版用 15,270 拍。两版相对双精度 tanh 公式的最大绝对误差均为 2.91 × 10⁻⁷。测试包含 AXI 地址窗口和测试 RAM，排除镜像上传与 CPU 提交、读回，无法直接推算实板 DDR 上的整层吞吐。

### Zynq 封装读写测试

[测试夹具](../../tb/harness/rtl/tiny_gpu_wrap.sv)在地址窗口外接入四项同序读队列，仅在测试页 `0x1000A000` 为每个请求增加 24 拍延迟，各项独立计时。四个 warp 分别读取不同的 32 B 行，行内反向取数，加一后写出。比较首个 AR 握手至最后一个 RLAST 握手的周期差，单笔在途时用 153 拍，四笔在途时用 60 拍。测试还覆盖队列回绕、跨行拼接和合法读后紧接非法读的响应顺序。

[顶层测试](../../tb/tests/tensor/test_tiny_gpu.py)另行统计 AXI 写地址握手。4 个 warp 各写同一 32 B 行的一个不同字，发出 1 笔 8 拍写突发，未写的 4 个字保持不变。[写合并测试](../../tb/tests/mem/test_tiny_wcb.py)覆盖缓冲占满、在途写转发、部分命中、合并超时与新写同拍到达、延迟写响应。

## 复现

从仓库根目录执行。只复测上面的 SM 周期、GELU 和封装读写行为时，运行以下两组用例。

```bash
python3 tb/run.py --dut core --dut tiny_core --werror --test 'test_warp_context_cycles|test_interleaved_workload|test_ordered_sum_cycles|test_four_warp_math_rate'
python3 tb/run.py --dut tiny_zynq --werror --test 'test_four_warp|test_read_queue_wrap|test_reject_after_legal_reads|test_gelu_row'
```

运行 Tiny 回归、原版兼容性测试和 Vivado 独立综合时，使用以下命令。

```bash
make -C hw/tiny-rtl lint lint-zynq test
python3 tb/run.py --werror --keep-going --dut fpu --dut core --dut wcb \
  --dut global_mem --dut global_mem_axi --dut axi_arb --dut axi_arb_four \
  --dut axi_arb_stall --dut cmd_cache --dut cp --dut soc_gemm --dut soc_2d --dut tiny_gpu_full2d
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
make -C hw/tiny-rtl compare
make -C hw/tiny-rtl synth
make -s -C hw/tiny-rtl report
```

`test` 需要系统的 `cpp` 预处理 TinyGPT 汇编，运行矩阵引擎、浮点单元、整数乘除、写合并、AXI 多主仲裁、SM、GPU 顶层和 PS 接口封装回归。[顶层测试夹具](../../tb/harness/rtl/tiny_gpu_wrap.sv) 只在测试时接入双口内存，并让从设备等到 WVALID 才接收写地址。B 口每四拍开放一次读地址握手，断言检查等待期间的地址与突发参数。覆盖地址和数据分拍提交、拒绝非法配置、四 warp 三读口写回、GEMV 与 BLIT 竞争、信号量、中断和复位。

Vivado 每次至多使用两个通用线程，和原版综合共用文件锁。`compare` 依次综合独立的 Tiny 和参考 GEMM，`synth` 综合完整 Tiny GPU。结果在 `build/<PART>/{gemm,gemm-ref,gpu}/` 下，包括 `utilization.rpt`、`hierarchy.rpt`、`vivado.log` 和综合检查点。可用 `PART=器件全名` 切换型号。`report` 汇总当前器件已生成的独立综合报告并显示日期。若源文件比报告新，GPU 一行仅可用作历史参考。

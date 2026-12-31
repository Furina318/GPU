# Tiny GPU · FPGA 单 SM 交错执行

[tiny_gpu.sv](tiny_gpu.sv) 是可独立综合的 GPU 外设。板上 CPU 负责准备命令、内核、模型与帧缓冲，GPU 从共享内存取命令并执行。CPU 可以是 SoC 的处理系统或独立处理器 IP。板级工程提供总线互连、地址变换、DDR 控制器、中断控制器以及时钟复位。仿真主机、地址压缩、RAM 模型和性能探针均在综合边界外。[Zynq 参考工程](../../fpga/zynq/README.md) 已接入 PS7、三路 SmartConnect 和复位 IP。

## 面积结果

在 `xc7z020clg400-1` 上，当前版布线后使用 **46,551 / 53,200 个 LUT（87.50%）**，剩余 6,649 个，满足 **30 MHz** 时序约束。下表比较启用 GEMM 的 [Zynq 整机实现](../../fpga/zynq/README.md#综合与布局布线)，包括 PS7、三路 SmartConnect、地址窗口和复位 IP。各版本的执行周期见 [SM 周期对比](#sm-周期对比)。

| 布线后整机 | 时钟 | Slice LUT | FF | BRAM Tile | DSP | WNS | WHS |
|---|---:|---:|---:|---:|---:|---:|---:|
| 串行 Tiny | 25 MHz | 31,906 | 15,683 | 48.5 | 73 | +8.538 ns | +0.022 ns |
| 上版交错 Tiny | 25 MHz | 45,931 | 25,180 | 48.5 | 73 | +7.609 ns | +0.040 ns |
| 当前 Tiny，四笔并发读、双路乘加 | 30 MHz | 46,551 | 23,671 | 48.5 | 81 | +3.759 ns | +0.033 ns |

布线后，写合并缓冲从 3,860 个 LUT 和 2,343 个 FF 降至 1,579 个 LUT 和 292 个 FF。整机比上版增加 620 个 LUT、8 个 DSP，减少 1,509 个 FF，BRAM 用量不变。

### 历史独立综合基线

下表为引入多 warp 交错执行之前的三轮面积优化。Vivado 2024.1 在 `xc7z020clg400-1` 上以 `tiny_gpu` 为顶层，保持 10 ns 约束进行 out-of-context 综合。此约束只用于综合优化。

| 单 SM 版本，均开启 GEMM | Slice LUT | FF | BRAM Tile | DSP |
|---|---:|---:|---:|---:|
| 第一阶段，共享执行单元 | 81,007 | 28,034 | 36.5 | 112 |
| 第二阶段，串行访存、精简 2D 和共享前端 | 33,352 | 14,959 | 36.5 | 82 |
| 第三阶段，串行 Tiny，BRAM 寄存器堆、分离栈标志和逐位开方 | **28,324** | **12,050** | **48.5** | **73** |
| 第三阶段相对第二阶段 | −5,028 | −2,909 | +12 | −9 |
| XC7Z020 可用 | 53,200 | 106,400 | 140 | 220 |

从第二阶段到第三阶段，SM 从 20,080 降至 15,157 个 LUT。寄存器堆的 24 个 RAMB18 占 12 个 BRAM Tile。前端栈映射为 14 个 RAM32M，前端 FF 从 2,900 降至 340。平方根单元从 1,221 个 LUT、9 个 DSP 降至 116 个 LUT、0 个 DSP。分层统计受跨模块优化影响，面积差以顶层总量为准。

## 微架构

```text
CPU ── AXI4-Lite ──► CP / 命令缓存 ──┬──► SM0 (4 warp × 8 lane)
 ▲                    │             ├──► INT8 GEMM / GEMV
 └───── irq ──────────┘             └──► 2D FILL / BLIT

CP + SM0 + GEMM ────► A 口 32 位 ──┐
                                  ├──► 板级互连 / DDR ◄──► CPU
2D + GEMM 权重读取 ─► B 口 64 位 ──┘
```

- **调度** [tiny_core](core/tiny_core.sv) 按轮询顺序从活跃、未到屏障、没有指令在途的 warp 中选择一个。每拍最多启动一次取指，最多 4 条不同 warp 的指令同时在途。普通指令经过取指、译码与读寄存器、执行与写回三级。当前 warp 等待长指令时，其他 warp 可以继续执行。每个 warp 上一条指令写回前不能再次取指，避免同一 warp 的数据依赖冲突。
- **分支** [tiny_front](core/tiny_front.sv) 保留每个 warp 的 PC、掩码和 8 层独立 SIMT 栈。普通指令更新 PC 的同时可以处理另一个 warp 的取指或收敛。分支独占栈口一拍。每次处理一层，多层共用收敛 PC 时会重复检查。
- **执行和写回** [tiny_alu](core/tiny_alu.sv) 的 8 个 lane 并行处理整数运算、比较、地址生成和 shuffle。[tiny_math](core/tiny_math.sv) 为每个 warp 保存操作数、待发射和待返回的 lane 掩码。FPU 和 MDU 分别轮询，按 `{warp,lane}` 标签接收结果。同一对相邻偶、奇 lane 均有效时，可在一拍发出两个同类的 MUL、IMAD 或浮点加、减、乘、融合乘加操作。单独活跃的 lane 由主通路处理。归约按 lane 顺序累加。单个向量写口优先服务加载结果，其次是已完成的数学指令，最后是普通 ALU。冲突时保持数学结果或暂停前端，直到能写回。
- **寄存器堆** 每个 lane 保存三份 128×32 位 BRAM，三个读口在译码同一拍读取，写回同步更新三份副本。每次 LAUNCH 一次性清除有效位，尚未写过的寄存器读为零。谓词独立按 warp 和 lane 保存。
- **访存** [tiny_lsu](core/tiny_lsu.sv) 每个 warp 可排队一条访存指令。共享 LSU 轮询取出请求，先并行校验所有有效 lane 的地址，再按升序逐行处理全局访问。共享内存分为 8 个 512×32 位 Bank，每次可处理不同 Bank 的请求，同址读广播，同 Bank 不同行分轮访问。复位后用 8 拍清除共享内存有效位。同址写时共享内存取最低 lane，全局内存取最高 lane。
- **并发读** 单行全局加载握手后释放 LSU，四项队列记录 warp 和各 lane 的字偏移。A 口同时允许最多四笔同 ID 读和一笔写。[仲裁器](../rtl/mem/axi_arb.sv)按 AR 握手顺序保存 CP、SM 或 GEMM 的响应归属，收到对应 RLAST 后出队。遇到需要写缓冲转发的读，先等较早的读完成，再对当前行做快照。跨行加载和共享内存加载共用结果寄存器，需要等待已发出的单行读返回。
- **写合并** 复用原版 [global_mem](../rtl/mem/global_mem.sv) 和 [wcb](../rtl/mem/wcb.sv)，缓冲 8 行 × 32 B。Tiny 打开 `GATHER_PARTIAL`，写通路空闲时，选中的稀疏行可额外等最多 15 拍以合并后续写入，选中行写满、缓冲满或冲刷时取消额外等待。每个字使用独立写使能和分布式 RAM，标签与有效位仍单独保存。读请求优先取缓冲和在途写中的最新字，部分命中时用 DDR 补齐其余字。屏障和全部退出均等待缓冲排空和最后的写响应。原版默认沿用立即出队策略。
- **浮点乘加** 主 FPU 和额外的乘加流水线各实例化一个 [fma_unit](../rtl/fpu/fma_unit.v)。FPGA 将两个 24 位有效数直接乘成 48 位精确乘积，保留原有对齐、舍入、次正规数与特殊值处理。第二条流水线只处理乘加类指令，浮点转换、除法、开方和有序归约仍走主 FPU。原版默认保留 Booth 编码与 Wallace 树。
- **浮点平方根** [fsqrt.sv](core/fsqrt.sv) 每拍处理两位被开方数，正有限非零输入经过 24 次迭代后用余数完成舍入。省去原先末级的试平方乘法链，保留特殊值、异常标志和写回握手。
- **整数乘除** [mdu.sv](core/mdu.sv) 逐 lane 接收请求，乘法使用扩展符号位的 DSP 乘积，非零除数用 32 步恢复除法。乘法在确认上一结果时可以接收下一 lane，MUL 和 IMAD 的第二条通路只计算低 32 位，高半乘积由主 MDU 计算。除法仍然占用共享 MDU，期间 FPU 和 ALU 可以工作。
- **矩阵引擎** 复用 [gemm_engine](../rtl/tensor/gemm_engine.sv) 的描述符、DMA、累加和写回逻辑。`TINY_GEMM` 选择 [8 组存储](tensor/tiny_gemm_bank.sv)，每组的 A 拆成高低两个 32 位 RAM，B 使用固定字节写使能。GEMV 的最后一列直接转发刚收到的数据。[64 个有符号 INT8 乘法器](tensor/tiny_int8_mul.sv) 映射到 DSP，并保留模块边界以避免为两种累加路径复制乘法器。
- **命令兼容性** 支持 SM0 镜像掩码 1 和广播掩码 3，后者归一为 1。LAUNCH 支持 1 至 4 个 warp。只选 SM1、超出容量或提交 DRAW 等不支持的图形命令会报告 `CPERR_CMD`。保留 2D SET_REG、FILL、BLIT 和 FLUSH，省去光栅化及插值。原版 CP 和 2D 的默认参数保留双 SM 和 DRAW。

### 默认显示配置

[tiny_rect](gfx2d/tiny_rect.sv) 支持 ARGB8888、显式行距、无重叠的 FILL 和 BLIT、SET_REG 与 FLUSH。源和目标首地址以字节为单位，按 4 字节对齐，BLIT 标志填零。目标地址指向矩形的首像素，坐标用于边界检查。64 位对齐时每次处理两个像素，首尾单像素使用写选通保护邻居。每笔写等到响应后再推进。只支持关闭混合、裁剪与颜色键，拒绝不支持的模式，最后一行不得越出帧缓冲区。

需要 RGB565、翻转、裁剪、混合等功能时额外定义 `TINY_FULL_2D`，选择第一阶段的 2D 实现，仍然关闭 DRAW。该配置需要单独综合核算面积。执行 `python3 tb/run.py --dut tiny_gpu_full2d --werror` 验证兼容路径。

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

两路主口输出 AXI 突发所需的地址、长度、大小、类型、写选通和响应握手信号。两路均有独立写地址缓冲，允许从设备等待 WVALID 后再接收 AW。外部按单 ID 顺序返回响应，按所选互连补齐 ID 和属性信号，需要时增加位宽转换。[Zynq 封装](../../fpga/zynq/tiny_zynq.v) 使用 Vivado 模块引用和地址窗口接入 PS。

**复位边界** 在真实互连上，只能在确认所有主口事务排空后单独软复位 GPU。故障时若仍有在途读写，需要平台隔离并处理残余事务，或协调复位相关端点。仿真用例会同步复位 RAM 的事务状态，不能据此推断板上忙时复位安全。

**地址与缓存** 两路主口均使用 [GPU 字节地址](../rtl/defines.vh)。默认命令环在 `0x01000000`（4 KiB），常量在 `0x02000000`，镜像在 `0x02001000`，信号量在 `0x03000000`，帧缓冲在 `0x10000000`，DDR 数据区从 `0x80000000` 开始。板级工程须为实际使用的各区预留互不重叠的物理内存，保证 A、B 口及 CPU 对相同缓冲区的映射一致。不要截断高位或沿用仿真的 `loc_addr`。

驱动可实现 [CpPort](../../sw/driver/cp_port.h) 的 `mmio_read/write` 和 `peek/poke`，分别访问设备寄存器和映射后的共享内存，硬件可沿用空的 `tick`。使用 [Gpu](../../sw/api/gpu_api.h) 时显式设置 `set_warps(4)` 或更小。使用非一致性缓存时，发布前清理命令与输入的脏缓存行，做好输出缓冲所有权转移，用内存屏障保证数据先于 TAIL 和门铃可见。完成后同步并失效输出缓存行，再由 CPU 读取。详见[队列协议](../../docs/CMDS.md)。

### 首次 CPU 联调

以下顺序对应 [test_cpu_nop](../../tb/tests/tensor/test_tiny_gpu.py)，从复位后的空队列开始。寄存器地址均为相对控制窗口的偏移。

1. 读 `CP_STATUS(0x00)` 确认 bit 0 为 1、bit 2 为 0，读取 `CMD_HEAD(0x08)` 得到默认基址 Q。
2. 在共享内存 Q 和 Q+4 写入 `0x00020000`、`0xffffffff`，即两字 NOP，无等待和信号。完成缓存维护和写屏障。
3. 向 `CMD_TAIL(0x0c)` 写 Q+8，再向 `DOORBELL(0x10)` 写 1。
4. 设置轮询超时，等待 HEAD 等于 Q+8 且状态回到 IDLE。检查 `CP_ERROR(0x04)` 为 0。然后可验证 FILL + FLUSH、矩阵 3×5 和单 SM 内核。

## 复现

从仓库根目录执行。Vivado 每次至多使用两个通用线程，和原版综合共用文件锁，避免在虚拟机并行运行多个综合任务。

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

此次回归共通过 244 项，其中 `make test` 覆盖 8 组 104 项，额外的原版及兼容配置覆盖 13 组 140 项。

`compare` 依次综合独立的 Tiny 和参考 GEMM，`synth` 综合完整 Tiny GPU。结果在 `build/<PART>/{gemm,gemm-ref,gpu}/` 下，包括 `utilization.rpt`、`hierarchy.rpt`、`vivado.log` 和综合检查点。可用 `PART=器件全名` 切换型号。`report` 汇总当前器件已生成的独立综合报告并显示日期。若源文件比报告新，GPU 一行仅可用作历史参考。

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

四 warp 短程序的收益包括去掉启动时的 128 拍清零。用每个 warp 的 288 条 ADDI 和 32 条 ADDI 两次运行的周期差扣除启动、写出与退出。4 个 warp 共新增 1,024 条向量加法，串行 Tiny 用 4,096 拍，两版交错 Tiny 与原版 SM 都用 1,024 拍，达到每拍 1 条 warp 指令。仅启用 1 个 warp 时，每条新增 ADDI 在交错 Tiny 上需要 3 拍。

单 warp 归约有真实的逐 lane 依赖，额外乘加流水线不会改变求和顺序。以上结果不能直接换算为 TinyGPT 端到端吞吐。

### TinyGPT GELU 单算子

[Zynq 封装回归](../../tb/tests/tensor/test_zynq.py)用 `cpp` 展开 [GELU 汇编](../../sw/ai/sm/gelu.inc)的独立入口，按 [sm_forward.hpp](../../sw/ai/sm_forward.hpp) 的布局写入参数和常量。4 个 warp 原地处理一行 512 个 FP32 激活值，输入取自 [−4, 4)，每项与双精度 tanh 公式对比。统计从 CP 发出 LAUNCH 到 SM_DONE，含两个 AXI 地址窗口所在的封装和测试 RAM，排除镜像上传、CPU 提交和读回。

| 配置 | 周期 | 最大绝对误差 |
|---|---:|---:|
| 上版交错 Tiny | 22,370 | 2.91 × 10⁻⁷ |
| 当前 Tiny | 15,270 | 2.91 × 10⁻⁷ |

周期减少 31.74%。按两版各自的约束频率折算，耗时从 894.8 µs 降到 509.0 µs。算子数据位于 `0x1000C000`，采用普通测试 RAM 延迟。该用例不含整层 FFN、模型其余算子和实板 DDR 延迟，折算值仅供估计。

### Zynq 封装读写测试

[测试夹具](../../tb/harness/rtl/tiny_gpu_wrap.sv)在地址窗口外接入四项同序读队列，仅在测试页 `0x1000A000` 为每个请求增加 24 拍延迟，各项独立计时。四个 warp 分别读取不同的 32 B 行，行内反向取数，加一后写出。比较首个 AR 握手至最后一个 RLAST 握手的周期差，旧版最多 1 笔在途，用 153 拍，当前版达到 4 笔，用 60 拍。加速比 2.55× 仅适用于此段模拟读流量。测试还覆盖队列回绕、跨行拼接和合法读后紧接非法读的响应顺序。

[顶层测试](../../tb/tests/tensor/test_tiny_gpu.py)另行统计 AXI 写地址握手。4 个 warp 各写同一 32 B 行的一个不同字，发出 1 笔 8 拍写突发，未写的 4 个字保持不变。[写合并测试](../../tb/tests/mem/test_tiny_wcb.py)覆盖缓冲占满、在途写转发、部分命中、合并超时与新写同拍到达、延迟写响应。

```bash
python3 tb/run.py --dut core --dut tiny_core --werror --test 'test_warp_context_cycles|test_interleaved_workload|test_ordered_sum_cycles|test_four_warp_math_rate'
python3 tb/run.py --dut tiny_zynq --werror --test 'test_four_warp|test_read_queue_wrap|test_reject_after_legal_reads|test_gelu_row'
```

## 第一阶段测量

Vivado 2024.1，`xc7z020clg400-1`，10 ns 约束，out-of-context 综合。独立引擎和 GPU 顶层分开比较，资源统计不含 CPU、板级互连和 DDR 控制器。尚未布局布线，10 ns 仅为约束。

| 综合顶层 | Slice LUT | FF | BRAM Tile | DSP |
|---|---:|---:|---:|---:|
| 独立 GEMM 参考版 | 15,251 | 4,131 | 64 | 0 |
| 独立 GEMM Tiny | 6,675 | 3,152 | 16 | 64 |
| [双 SM 完整版，开启 GEMM](../../fpga/README.md) | 348,933 | 112,927 | 136.5 | 136 |
| Tiny GPU，开启 GEMM | **81,007** | **28,034** | **36.5** | **112** |
| XC7Z020 可用 | 53,200 | 106,400 | 140 | 220 |
| Tiny GPU 占用率 | 152.27% | 26.35% | 26.07% | 50.91% |

独立 GEMM 减少 **56.23% LUT** 和 **75% BRAM Tile**，代价是增加 64 个 DSP。Tiny GPU 相对双 SM 完整版减少 **76.78% LUT**，这个差异同时包含单 SM、共享执行、矩阵存储与乘法映射、去除 DRAW 等变化。单独综合模块与整机内的同名实例可能因跨层优化和存储映射而有不同用量。

第一阶段超出 XC7Z020 容量 27,807 个 LUT。下表记录当时的主要开销，供比较后续改动。第三阶段相对第一阶段已减少 65.04% 的 LUT。

| Tiny 顶层内的实例 | LUT | BRAM Tile | DSP |
|---|---:|---:|---:|
| SM0 | 49,038 | 12 | 13 |
| 2D | 15,092 | 0 | 35 |
| GEMM | 6,488 | 16 | 64 |
| CP | 5,563 | 8.5 | 0 |
| SM 全局访存 | 4,765 | 0 | 0 |


# Tiny GPU 接入 Zynq-7000

可直接运行 [clear、自定义 SG 程序和板载 HDMI 输出](video/README.md)。

本目录提供 XC7Z020 的离线参考工程和[正点原子领航者 7020 裸机推理流程](ps/README.md)。用 [create.tcl](create.tcl) 生成 Vivado Block Design 和顶层 `system_wrapper`，以 [tiny_zynq.v](tiny_zynq.v) 作为 RTL 模块引用，内部实例化 [tiny_gpu](../../hw/tiny-rtl/tiny_gpu.sv)。不依赖仿真 SoC、RAM 或主机旁路。

## IP 连接

| 连接 | 用途 |
|---|---|
| Processing System 7 的 M_AXI_GP0 → control → GPU S_AXI | 32 位 AXI4-Lite，CPU 控制窗口 `0x43C00000–0x43C00FFF` |
| GPU M_AXI_A → port_a → PS S_AXI_HP0 | 32 位，CP、SM 与矩阵引擎共用，最多四笔同序读、一笔写 |
| GPU M_AXI_B → port_b → PS S_AXI_HP1 | 64 位，2D 与矩阵权重共用，最多一读一写 |
| GPU irq → PS IRQ_F2P | 高电平中断，具体中断号以导出的硬件平台为准 |
| PS FCLK_CLK0 | 30 MHz，GPU、三个 SmartConnect 和 PS 侧总线时钟共用 |
| PS FCLK_RESET0_N → Processor System Reset | 低有效输入，分别产生互连和外设复位，脚本检查极性 |
| PS DDR、FIXED_IO | 从 Block Design 引出，按目标板设置 PS 参数 |

三路互连均使用独立的 SmartConnect，处理 AXI3 和 AXI4 接口的转换。控制口使用低面积模式，CPU 需将寄存器映射为设备内存，用单次 32 位对齐读写。Vivado 提示该模式不支持 WRAP 突发，驱动不应在寄存器上发起此类请求。

## 综合与布局布线

Vivado 2024.1 在 `xc7z020clg400-1` 上以 `system_wrapper` 为顶层，使用 `RuntimeOptimized` 策略。Block Design 校验通过，综合后没有未解析的黑盒。当前版本使用 1 个 SM、4 个 warp、每 warp 8 个 lane、1 个完整 MDU、一条额外的低位整数乘加通路和两条浮点乘加流水线。各模块的用量取自综合分层报告。

| 模块 | Slice LUT | FF | BRAM Tile | DSP |
|---|---:|---:|---:|---:|
| GPU 和两路地址窗口 | 44,661 | 20,011 | 48.5 | 81 |
| 控制口 SmartConnect | 428 | 569 | 0 | 0 |
| HP0 SmartConnect | 1,900 | 1,620 | 0 | 0 |
| HP1 SmartConnect | 2,133 | 1,871 | 0 | 0 |
| PS7 接口与复位 | 43 | 29 | 0 | 0 |
| **整机综合** | **49,165** | **24,100** | **48.5** | **81** |
| **整机布线后** | **46,551** | **23,671** | **48.5** | **81** |
| 布线后占用率 | 87.50% | 22.25% | 34.64% | 36.82% |

上一版 25 MHz 交错执行设计综合使用 48,493 个 LUT、25,600 个 FF 和 73 个 DSP。此次将 FCLK0 设置为 30 MHz，生成的时钟约束为 33.333 ns。综合估计建立时间裕量 +10.526 ns。整机综合净增 672 个 LUT 和 8 个 DSP，减少 1,500 个 FF。分层资源会随综合优化和频率变化，不能直接用模块增量推算整机开销。

| 综合实例 | 上版 LUT | 当前 LUT | 上版 FF | 当前 FF |
|---|---:|---:|---:|---:|
| SM 内的数学单元 | 11,945 | 16,117 | 5,554 | 6,048 |
| SM 内的 LSU | 7,131 | 7,134 | 3,203 | 3,308 |
| 全局访存（含 WCB） | 4,263 | 1,758 | 3,215 | 1,126 |
| 其中 WCB | 3,903 | 1,618 | 2,343 | 292 |

WCB 的 8 个 8×32 位字存储组使用分布式 RAM。每条浮点乘加通路的 24×24 位乘积使用两个 DSP，额外的整数乘加通路使用四个 DSP。命令处理器直接用行号和低位非零标志计算发布范围的向上取整边界，命令缓存缩短范围比较位宽。各负载周期见 [Tiny GPU 测量](../../hw/tiny-rtl/README.md#sm-周期对比)。

**布线后满足 30 MHz 的时序约束。** 67,952 条需要布线的网络全部布通，布线错误为 0。整机剩余 6,649 个 LUT。与上版 25 MHz 交错执行设计的布线结果相比，多用 620 个 LUT 和 8 个 DSP，少用 1,509 个 FF，BRAM 保持 48.5 块。

`timing_routed.rpt` 中 70,805 个端点的建立和保持时间检查均通过，WNS 为 +3.759 ns，WHS 为 +0.033 ns，TNS 和 THS 均为 0，未约束的内部端点为 0。最长建立时间路径从 CP 的 AXI-Lite 写数据握手寄存器 `w_got_reg` 到命令缓存 BRAM 的输出寄存器使能端。数据路径延时 28.245 ns，其中布线占 20.388 ns。若继续提频，优先检查这条路径。改动时钟、复位或目标板配置后需要重新实现。

最终 `drc.rpt` 没有错误或严重警告，保留 304 条 DSP 流水线警告（DPIP-1 共 151 条、DPOP-1 共 77 条、DPOP-2 共 76 条）。这些数字来自离线实现报告。实板推理使用单独的 PS 初始化文件。

## DDR 地址约定

参考配置假设 PS 低地址空间提供 512 MiB DDR。两路主口的 [tiny_window](tiny_window.v) 使用同一映射。区间均包含首地址和末地址。

| 区域 | GPU 地址 | PS 物理地址 |
|---|---|---|
| 命令环 | `01000000–01000FFF` | 同 GPU |
| 常量和内核镜像 | `02000000–02007FFF` | 同 GPU |
| 信号量 | `03000000–03FFFFFF` | 同 GPU |
| 帧缓冲和工作区 | `10000000–17FFFFFF` | 同 GPU |
| 模型和数据 | `80000000–87FFFFFF` | `18000000–1FFFFFFF` |

地址为十六进制。窗口仅允许表内的起始地址，依赖 GPU 发出符合 AXI 要求、不跨 4 KiB 边界的突发。非法读在本地按 ARLEN 返回 DECERR，非法写消费至 WLAST 后返回 DECERR。A 口的有效读可以同时有四笔未完成。非法读会等前面所有合法读的 RLAST 握手后再接收，直到本地错误突发返回完毕才接受后续读。B 口只允许一笔读在途。两个端口各自保留一笔在途写。该逻辑不负责操作系统内存隔离。

在板上运行前，须核对 PS 的 DDR 型号、总线宽度、容量、板载晶振、MIO、电气配置和器件封装。配置文件使用通用参数，没有选择具体开发板预设。地址映射不会自动在 PS 上预留内存。驱动必须预留实际使用的缓冲，确保与系统内存分配无冲突。若移动命令环或缩放数据区，需要同步调整窗口、驱动和 PS 映射。涉及 HP 口的非一致性内存应使用适当的缓存维护和内存屏障。

## 离线复现

在仓库根目录运行。各步骤独立，按顺序执行。重新运行 `zynq-project` 会在生成目录重建工程，板级定制应保留在源脚本中或另存工程。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
make -C hw/tiny-rtl lint-zynq test
make -C fpga zynq-project
make -C fpga zynq-synth
make -s -C fpga zynq-report
make -C fpga zynq-route
make -s -C fpga zynq-routed-report
```

- 工程在 `fpga/build/zynq/tiny_soc/tiny_soc.xpr`。在 Vivado 中打开后选择 Open Block Design 查看连接和地址分配。
- [综合脚本](synth.tcl) 以 `system_wrapper` 为顶层做全局综合。查看 `fpga/build/zynq/` 下的 `utilization.rpt`、`hierarchy.rpt`、`clocks.rpt`、`timing_synth.rpt` 和 `system_synth.dcp`。
- [实现脚本](route.tcl) 从已保存的综合检查点开始，输出布局、布线检查点、DRC、布线状态、资源和时序报告。更新 RTL 或 IP 后先重新综合。
- 两个 report 目标只读本地报告。中断后先核对报告日期及设计阶段，避免误用前一次的结果。
- 仿真中的 `tiny_zynq` 用例驱动实际 GPU 和两路地址窗口，在 PS 一侧接测试 RAM。[跨页用例](../../tb/tests/tensor/test_zynq.py) 用 PS 物理地址初始化内存，再用 GPU 地址发起 GEMV。A、B 两路读取都在 4 KiB 边界拆分，误用物理地址的请求应在本地返回错误。[并发读测试](../../tb/tests/tensor/test_tiny_gpu.py)在 A 口窗口后统计外部读握手和峰值在途数量，并核对返回数据。这些仿真不覆盖 PS 硬核、SmartConnect 内部延迟、DDR 电气参数与板端软件。

综合、布局布线和分析报告均无需连接板卡。这些离线步骤不生成比特流，也不访问 JTAG。生成比特流使用 `navigator-bit`，实板下载使用 [boot.tcl](boot.tcl)。接板后先初始化 PS 和 DDR，按 [CPU 联调步骤](../../hw/tiny-rtl/README.md#首次-cpu-联调) 测 NOP，再验证中断、FILL、GEMM 和 SM。只在总线已排空时执行 GPU 软复位。

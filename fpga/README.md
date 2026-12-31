# FPGA 集成与测量准备

面向板上 CPU 的单 SM 版本使用 [tiny_gpu](../hw/tiny-rtl/README.md)，支持 AXI4-Lite 控制、双路 AXI 访存和电平中断。XC7Z020 上的 [Zynq 参考工程](zynq/README.md) 接入 PS7、三路 SmartConnect 和复位 IP。当前版支持四 warp 交错执行、四笔同序读和双路乘加，整机综合使用 49,165 个 LUT，布线后使用 **46,551 个 LUT（87.50%）**，满足 **30 MHz** 约束。与上一版 25 MHz 交错执行设计相比，布线后增加 620 个 LUT 和 8 个 DSP，减少 1,509 个 FF，BRAM 用量不变。[SM 周期对比](../hw/tiny-rtl/README.md#sm-周期对比)给出不同负载下的吞吐变化。下文保留原版双 SM 综合基线。

## Vivado 模块综合

按[安装说明](VIVADO_INSTALL.md)配置 Vivado 2024.1 后，从仓库根目录运行。综合无需连接板卡，也不会操作 Hardware Manager。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
make -C fpga synth-both
```

`synth-both` 先综合 `GEMM=0`，成功后再综合 `GEMM=1`。单独运行一组可用 `make -C fpga synth GEMM=0` 或 `make -C fpga synth GEMM=1`。为避免虚拟机内存耗尽，脚本将 Vivado 的 `general.maxThreads` 设为 2，Makefile 用 Linux 的 `flock` 让同一工作区的综合任务排队。

默认器件为 `xc7z020clg400-1`，可用 `PART=器件全名` 覆盖。JTAG 识别的 `xc7z020` 只确认芯片型号，板级实现前还要核对封装和速度等级。[时钟约束](clock.xdc)设为 10 ns，供综合优化使用。能否运行在 100 MHz 需看完整设计的布局布线后时序报告。

[综合脚本](synth.tcl)以 [gpu_system](../sim/run-sim/rtl/gpu_system.sv) 为顶层，启用 `GPU_EXTERNAL_AXI`，按 out-of-context 模式综合。两组均含 CP、两个 SM（每个 4 warp，每个 warp 8 lane）、片上存储、仲裁器和 2D 引擎。`GEMM=0` 时不实例化矩阵引擎，CP 拒绝 GEMM 命令。`GEMM=1` 与默认仿真计算配置一致。

综合版保留 AXI-Lite 主机口，外接 32 位 A 口（`m_*`）与 64 位 B 口（读请求 `b_ar*`、读握手 `b_r*`，读数据与响应、写通道用 `d_*`）。地址保留 GPU 原始地址，去掉仿真 RAM、地址压缩、主机旁路和仿真探针。`fabric_rst` 包含 CP 发起的软复位，接入外部总线时需要处理在途事务。统计不含 PS、DDR 控制器、板级互连或引脚缓冲。

每组结果位于 `fpga/build/<PART>/gemm0/` 或 `gemm1/`，包含总量表 `utilization.rpt`、分层表 `hierarchy.rpt`、日志 `vivado.log` 和综合检查点 `gpu_system.dcp`。可用 Vivado 的 **File → Checkpoint → Open** 查看检查点。生成文件不入库。

下面的命令只读取上次生成的资源报告，无需启动 Vivado。修改 RTL 或约束后，需要重新综合以更新数据。

```bash
make -s -C fpga report GEMM=0
make -s -C fpga report GEMM=1
```

### XC7Z020 资源分析

Vivado 2024.1 在 `xc7z020clg400-1` 上的两组模块综合均成功，**关闭 GEMM 后，双 SM 配置仍超出器件容量**。以下为 10 ns 时钟约束下的综合结果，未进行布局布线。

| 资源 | 可用 | GEMM=0 | GEMM=1 | 开启后的变化 |
|---|---:|---:|---:|---:|
| Slice LUT | 53,200 | 315,242 (592.56%) | 348,933 (655.89%) | +33,691 |
| 其中用于存储的 LUT | 17,400 | 4,616 (26.53%) | 22,552 (129.61%) | +17,936 |
| FF | 106,400 | 106,737 (100.32%) | 112,927 (106.13%) | +6,190 |
| BRAM Tile | 140 | 32.5 (23.21%) | 136.5 (97.50%) | +104 |
| DSP48E1 | 220 | 136 (61.82%) | 136 (61.82%) | 0 |

**矩阵引擎与存储映射。** `g_gemm.u_gemm` 自身用了 15,753 个 LUT、5,252 个 FF、256 个 RAMB18（128 个 BRAM Tile）和 0 个 DSP。Vivado 对 [A 缓冲区](../hw/rtl/tensor/gemm_engine.sv) 的写使能推断出 1 位粒度，无法利用字节写功能（`Synth 8-6841`），其中 4 个 64×64 位分块各占 64 个 RAMB18。初始 BRAM 需求超限后（`Synth 8-5835`），Vivado 将两个 SM 的指令存储和共享存储从共 24 个 BRAM Tile 改映射到 15,360 个存储 LUT。这解释了系统 BRAM 净增 104 个 Tile，以及部分额外的 LUT 开销。[Tiny GPU](../hw/tiny-rtl/README.md) 已将 A 缓冲区按高低 32 位拆分，并验证了新的 BRAM 和 DSP 映射。

**基线开销。** `u_core0` 和 `u_core1` 分别占 132,244 和 131,685 个 LUT，任一 SM 都超过整片器件的 53,200 个 LUT。2D 引擎另占 36,827 个 LUT 和 118 个 DSP。

基线中各 warp 独立实例化的主要模块如下。分层 LUT 数用于定位开销，总量以 Vivado 考虑 LUT 合并后的顶层报告为准。

| 模块 | 实例数 | LUT 合计 | FF 合计 |
|---|---:|---:|---:|
| 整数乘除单元 `u_mdu` | 8 | 69,564 | 31,816 |
| 访存单元 `u_lsu` | 8 | 63,407 | 6,455 |
| 每 lane 的寄存器堆 `u_rf` | 64 | 50,142 | 2,240 |
| SIMT 栈 `u_simt_stack` | 8 | 27,913 | 5,544 |

[单 SM 版本](../hw/tiny-rtl/README.md) 采用四 warp 交错执行、八 Bank 共享内存和八行写合并。通过共享计算和访存单元、精简 2D、BRAM 寄存器堆和逐位开方控制面积。运行 `make -s -C hw/tiny-rtl report` 可查看本地已有的 Tiny 综合报告。

## 首次上板顺序

正点原子领航者 7020 可以直接使用[裸机 TinyGPT 流程](zynq/ps/README.md)，通过 JTAG 加载，USB 串口和 DDR 回读分别验收。其他板卡需重新核对 PS 参数。

1. 记录板卡型号、器件、工具链、时钟与复位来源、DDR 控制器、数据宽度和可用容量。先保存无矩阵引擎的综合基线。
2. 实现 AXI-Lite 主机控制通路与内存访问，核对 [地址归属](../docs/SPEC.md#2-地址空间与归属)。仿真中的 `loc_addr` 只用于压缩 RAM 地址。上板要验证实际 DDR 地址、缓存维护和写响应，尤其要检查模型区与图形缓冲是否别名。
3. 先读 CP 状态，提交 NOP，再跑 clear 和 2D 填充。矩阵引擎接入后再复现 `3 × 5 = 15`、单层 QKV 与连续生成。复位和总线错误路径也要验收。
4. 固定乘法器数量、片上容量、约束和外存条件，对比 GEMM 与双模式实现。归档综合和布局布线报告、时序裕量、实际工作频率、DSP、LUT、BRAM、读写字节数和等待周期。

[bin2coe.py](../hw/scripts/bin2coe.py) 可生成初始化文件，[sv2v.sh](../hw/scripts/sv2v.sh) 用于 RTL 转换。二者均不包含板级约束。报告时分开列出 Verilator 周期、假定频率下的换算、板上时间和主机回退耗时。100 MHz 仅为带宽估算示例。

## 推理显示帧

[SDL 演示](../sw/ai/README.md#sdl-显示)验证主机侧的输入和设备帧缓冲内容。上板时可由主机或 SoC 处理输入、分词和命令提交，将显示控制器接到同一块显存。SDL 只用于本机预览。

| 参数 | 完整显示配置 |
|---|---|
| 帧首址 | `FB_BASE = 0x1000_0000` |
| 逻辑尺寸 | 480 × 270，可在扫描输出时横纵各重复 4 次得到 1920 × 1080 |
| 格式 | ARGB8888，字值 `0xAARRGGBB`，小端内存顺序为 B、G、R、A |
| 行步长 | 1,920 B，像素地址为 `FB_BASE + y × 1920 + x × 4` |
| 一帧大小 | 518,400 B，地址上界 `0x1007_E900`，不含该地址 |
| 字形暂存区 | `[0x1007_E900, 0x1007_F500)`，最多 96 × 8 个像素，不属于可见画面 |

用 `--screen` 测试时，主机先上传带提示词的画面。运行时每次只写入新增字形，2D BLIT 后用 FLUSH 确认写入可见。以相同模型和提示词生成 `device/screen.argb` 可作为板级读回比对文件。文件从左上角起逐行存放，无头部。单独测量输出矩形时使用 480 × 256 的旧布局，不能用其暂存区地址驱动完整帧扫描。

Zynq 工程提供 512 MiB DDR 的参考映射，尚需核对实际板卡的 PS 参数和内存预留。接入实际显示器还需要视频输出控制器及引脚约束，配置像素时钟、行场时序和扫描读带宽，处理 CPU 缓存一致性、跨时钟域和消隐期更新。FLUSH 保证写入完成，不保证扫描无撕裂。

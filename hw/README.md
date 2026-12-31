# SimpleGPU 硬件入口

可运行的全系统顶层是 [gpu_system.sv](../sim/run-sim/rtl/gpu_system.sv)。它将 CP、两个 SM、GEMM、2D 和仿真 RAM 连接在一起。板级工作见 [FPGA 说明](../fpga/README.md)。

面向板上 CPU 或 SoC IP 的独立外设见 [Tiny GPU 微架构、接口和综合结果](tiny-rtl/README.md)。

| 任务 | 代码与约定 |
|---|---|
| 改参数、MMIO、命令码 | [defines.vh](rtl/defines.vh) 与 [配置生成](../docs/CONFIG.md) |
| 跟踪命令从门铃到完成事件 | [CP 状态机和接线](rtl/cp/cp.md)、[命令协议](../docs/CMDS.md)、[命令缓存](rtl/cache/cmd_cache.sv) |
| 修改 SIMT 或浮点执行 | [core.sv](rtl/core/core.sv)、[FPU](rtl/fpu/README.md)、[ISA](../docs/ISA.md) |
| 检查地址归属、仲裁与可见性 | [mem_map.sv](rtl/mem/mem_map.sv)、[axi_arb.sv](rtl/mem/axi_arb.sv)、[系统规格](../docs/SPEC.md) |
| 调试图形 | [2D 顶层](rtl/gfx2d/gfx2d.sv)、[图形手册](../docs/GFX.md)。3D 仅有软件模型 |
| 调试矩阵引擎 | [GEMM/GEMV、AXI、错误处理和综合](rtl/tensor/README.md)，[TinyGPT 对拍](../sw/ai/README.md) |

## 验证

在仓库根目录执行。修改共享接口后同时更新生成头文件与独立测试向量。

```bash
make -C sim/run-sim check-config lint
make -C tb dut DUT=cp
make -C tb dut DUT=soc_2d
make -C tb dut DUT=soc_gemm
make -C sim/run-sim bench-gemm
make -C sw/ai check-rtl-debug
make -C sim/run-sim check
```

[CP 顶层接线](rtl/cp/cp.md#153-顶层接线) 中 `eng_err_clr[0]` 用于 2D，`[1]` 用于 GEMM。两组 SoC 回归验证双向清错隔离。保留无 GEMM 配置下的拒绝测试。

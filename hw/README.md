# SimpleGPU 硬件入口

可运行的全系统顶层是 [gpu_system.sv](../sim/run-sim/rtl/gpu_system.sv)。它将 CP、两个 SM、2D 和仿真 RAM 连接在一起。板级工作见 [FPGA 说明](../fpga/README.md)。

| 任务 | 代码与约定 |
|---|---|
| 改参数、MMIO、命令码 | [defines.vh](rtl/defines.vh) 与 [配置生成](../docs/CONFIG.md) |
| 跟踪命令从门铃到完成事件 | [CP 状态机和接线](rtl/cp/cp.md)、[命令协议](../docs/CMDS.md)、[命令缓存](rtl/cache/cmd_cache.sv) |
| 修改 SIMT 或浮点执行 | [core.sv](rtl/core/core.sv)、[FPU](rtl/fpu/README.md)、[ISA](../docs/ISA.md) |
| 检查地址归属、仲裁与可见性 | [mem_map.sv](rtl/mem/mem_map.sv)、[axi_arb.sv](rtl/mem/axi_arb.sv)、[系统规格](../docs/SPEC.md) |
| 调试图形 | [2D 顶层](rtl/gfx2d/gfx2d.sv)、[图形手册](../docs/GFX.md)。3D 仅有软件模型 |
| 接入矩阵引擎 | [最小写回与 DMA 计划](../docs/TINYGPT.md#5-rtl-接入与内存预算)。目前独立 CP 能分派，仿真顶层关闭 GEMM |

## 验证

在仓库根目录执行。修改共享接口后同时更新生成头文件与独立测试向量。

```bash
make -C sim/run-sim check-config lint
make -C tb dut DUT=cp
make -C tb dut DUT=soc_2d
make -C sim/run-sim check
```

[CP 顶层接线](rtl/cp/cp.md#153-顶层接线) 中 `eng_err_clr[0]` 用于 2D，`[1]` 预留给 GEMM。接入 GEMM 后要反向验证 2D 清错不影响 GEMM。保留无 GEMM 配置下的拒绝测试。

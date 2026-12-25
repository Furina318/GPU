# 测试目录

以 [DUT 注册表](../harness/duts.py) 的 `essential` 为准。`make -C tb list` 显示所有配置，`make -C tb test` 选择默认集，`make -C tb test-all` 覆盖全部配置。默认集有 14 个 DUT、188 项测试，全量有 36 个 DUT、335 项测试。

| 目录 | 默认 DUT | 全量额外覆盖 |
|---|---|---|
| [core](core/) | core、fetch、simt_stack | core_fadd、fetch_imem、simt_stack_ovf |
| [mem](mem/) | global_mem、lsu、shared_mem、axi_arb、axi_arb_stall | instr_mem、lsu_coalescer、lsu_scheduler、wcb、mem_map、cp_adapter、global_mem_axi、axi_width_up、axi_arb_four |
| [cp](cp/) | cp、cmd_cache | crc32_word |
| [fpu](fpu/) | fpu、fcvt | fpu_decoder、fpu_arbiter、fpu_arbiter_5、fpu_arbiter_6 |
| [gfx2d](gfx2d/) | gfx2d、gfx2d_rop64 | gfx2d64、gfx2d_interp、soc_2d |
| [tensor](tensor/) | — | gemm、soc_gemm |

## CP 与 SoC 边界回归

在仓库根目录执行下列命令，分别检查 [满容量镜像](../../hw/rtl/cp/cp.md#93-流式装载) 和 [2D 清错隔离](../../docs/GFX.md#72-状态寄存器)。

```bash
make -C tb dut DUT=cp TEST=test_load_kernel_size_boundary
make -C tb dut DUT=core TEST=test_instruction_bank_end
make -C tb dut DUT=soc_2d TEST=test_full_bank_launch
make -C tb dut DUT=soc_2d TEST=test_2d_error_clear_isolation
```

独立 CP 检查 16,380、16,384 和 16,388 B 三种长度。独立 SM 先验证末字 `exit` 能正常退出，再换成 `nop` 检查越界异常和 `FAULT_PC`。SoC 测试让两个 SM 的 8 个 warp 在满容量镜像尾部各写一个字，并在最后一个指令地址退出。清错测试用保留的 2D 命令触发故障，验证 GEMM 清错、2D 清错和 CP 复位的作用范围。

## TinyGPT 软件回归

`make -C sw/ai test-prompt RUN=build/run128` 检查静默流式输出、跨 token 的 UTF-8 和校验日志。`make -C sw/ai bench-attention` 在 RTL 上对照五种注意力调度。`make -C sw/ai bench-ops` 固定双 SM 注意力，对照其余四个入口的四种调度，核对并行 LayerNorm 新增的行宽转换次数。加 `PRESET=v1` 验证 8 个 warp 的奇数行分工。`make -C sw/ai test-sm` 运行[完整前向测试](transformer/test_sm.py)，用增量解码和一次预填充对比完整 KV 与末行 logits，检查概率复用、多 warp、双 SM、按行和按列的 warp 数、固定种子采样、离线续写和逐项负对数似然、零行、ID 边界、超长请求及损坏轨迹。`make -C sw/ai check-sm-rtl-debug` 将同一镜像放到完整 SoC 上运行。用 `make -C sim/run-sim bench-gemv` [对照四组阵列参数](tensor/compare_gemv.py)。

`make -C sim/simulator test-tinygpt` 运行 [C++ 逐层和命令环差分](transformer/test_tinygpt.cpp)与[独立 Python 复算](transformer/check_reference.py)。这两项使用固定测试权重，不计入 34 个 RTL DUT。数据格式见 [TinyGPT 软件参考](../../sw/ai/README.md)。

## 新增用例

按主要验证对象放置。核心回归覆盖从 4 个 warp 缩减到 1 个 warp 的连续启动。图形改动补跑 `make -C tb diff-2d`。性能断言优先检查增量或上界，复现实验用的绝对周期与配置一并保存。

保留 [CP 命令分派](cp/test_cp.py) 和 [关闭 GEMM 的 SoC](gfx2d/test_soc_2d.py) 两条路径。[独立 GEMM](tensor/test_gemm.py) 验证 64 位读和 32 位回退、读写并行故障、第八列在两个数据拍之间跨页、发射后读错误、随机反压、两种 B 布局、非整块、K 分段、跨 4 KiB、跨距和累加。[集成配置](tensor/test_soc_gemm.py) 检查 64 位权重读取、与异步 BLIT 同时读取、越界响应、写回、清错、复位、连续 65 次提交回卷和 SM 可见性。`make -C sim/run-sim bench-gemm` 另测 45 组形状。`make -C sw/ai check-rtl-debug` 以固定权重测试 SoC 联合生成。新增 DUT 的注册方法见 [测试指南](../README.md#adding-a-dut)。

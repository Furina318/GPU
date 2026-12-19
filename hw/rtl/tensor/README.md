# 单 MAC INT8 GEMM 引擎

[gemm_engine.sv](gemm_engine.sv) 是功能与时序基线。[仿真顶层](../../../sim/run-sim/rtl/gpu_system.sv) 默认启用 `HAS_GEMM=1`。CP、SM0、SM1、GEMM 分别占用 32 位 AXI 仲裁器的 0–3 号主口。2D 仍独占 64 位 B 口。在 `HAS_GEMM=0` 配置下，CP 直接拒绝 GEMM，两个引擎都不会收到这条命令。

## 传输和数据通路

1. CP 按 [CMDS §6.11](../../../docs/CMDS.md#611-gemm矩阵引擎opcode-0x18) 检查命令头、对齐、维度、步长、类型和保留位。顶层用 `eng_engine` 同时选择头、载荷和返回的 ready。引擎在接收头时清除旧 DONE，随后按握手接收 word2–15。只在 word15 接受 `cmd_wlast`。
2. `INIT` 展开默认步长。外层按行、列遍历 C，内层按 K 正序累加。三个地址指针以加法递推。每个 INT8 输入先读所在的 32 位字，再按地址低两位取小端有符号字节。每个乘积为有符号 16 位，符号扩展到 32 位后累加，结果保留低 32 位。
3. `C_ACCUM` 先读取 C 的旧值，否则从零开始。写入时 AW 和 W 分别保持到握手完成。等待 B 响应期间不接受新命令。最后一个 B 成功握手后才能置 DONE。随后 CP 发布完成 IRQ，并对指定信号量加一。
4. 跨引擎交换数据时使用完成事件和 FENCE。CP_RESET 同时复位引擎、仲裁器及 RAM 的在途状态。已提交的 DDR 写入保留，重试累加任务前需恢复原始 C。

| 矩阵 | 元素地址（按字节） | 默认行跨度（按元素） |
|---|---|---|
| A | `A + m*lda + k` | K |
| B | `B + k*ldb + n` | N |
| B_TRANSPOSED | `B + n*ldb + k` | K |
| C | `C + 4*(m*ldc + n)` | N |

分块提示暂不参与计算。首版仅支持对称量化，word10–12 必须为零。C++ 模拟器另支持非零零点。两个后端均在 CP 拒绝 REQUANT。使用者需保证地址范围有效、无 32 位回绕，C 不覆盖尚未读完的输入。仿真 RAM 的 A 口检测映射后的局部地址越界，返回 DECERR，抑制越界写入。

## 状态与故障

`GEMM_STATUS` 的 bit0–2 依次为 BUSY、DONE 和 ERROR。正常结束为 `0x2`。发生下表故障时状态为 `0x4`，CP 记录 `ENGINE_FAULT`，不发成功 IRQ、不增加信号量。写 `0x6C` 只清 2D，写 `0x64` 只清 GEMM。保存现场后用 CP_RESET 退出 CP 错误态。

| GEMM_ERROR | 原因 |
|---:|---|
| 1 | 非零零点、比例、移位，或载荷末字标志错误 |
| 2 | AXI 读响应出错或单拍读缺少 RLAST |
| 3 | AXI 写响应出错 |

## 测试与成本

```bash
make -C tb dut DUT=gemm
make -C tb dut DUT=axi_arb_four
make -C tb dut DUT=soc_gemm
make -C tb dut DUT=soc_2d TEST=test_unsupported_gemm
```

[独立引擎](../../../tb/tests/tensor/test_gemm.py)覆盖非整块 3×7×5、带符号极值、两种布局、跨距、累加、反压与延迟写响应。[SoC](../../../tb/tests/tensor/test_soc_gemm.py)覆盖读写故障、清错隔离、连续命令、复位、信号量和 SM 间的数据可见性。

每次 MAC 读取两个 32 位字，即使相邻字节位于同一字也重新请求。无反压时每次 MAC 需要 4 拍，写一个结果还需要 AW、W、B 三拍。16×128×384 的 QKV 仅乘加就需 3,145,728 拍，超过 CP 默认的 1,048,576 拍。运行 [QKV 清单](../../../sw/ai/README.md)时，RTL 前端会把较大的 `--max-cycles` 同步到 CP 超时寄存器。此基线尚未实现突发预取、片上复用或 8×8 阵列。

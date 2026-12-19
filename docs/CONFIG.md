# 硬件与模拟器配置

版本 1.1

| 要修改的内容 | 维护位置 | 生效范围 |
|---|---|---|
| SM 规模、存储容量、复位值、内存布局 | [hw/rtl/defines.vh](../hw/rtl/defines.vh) | RTL、仿真 SoC、C++ 模拟器和驱动 |
| MMIO 偏移、2D 寄存器、命令码、镜像格式、标志位、IRQ 和错误码 | 同一份 `defines.vh` | RTL 译码、驱动、模拟器、调试器和汇编器分别读取所需字段 |
| 除法延迟、共享存储冲突计时、严格访存检查 | [sim/simulator/Kconfig](../sim/simulator/Kconfig) | C++ 模拟器及链接其静态库的 demo |
| RTL 仿真性能日志 | [run-sim 命令行](../sim/run-sim/README.md#软件性能日志) | 测试台默认开启，可用 `--no-perf` 关闭，`--perf-log FILE` 指定路径 |

## 硬件接口

RTL 直接包含 `defines.vh`。[gpu_pkg.sv](../hw/rtl/gpu_pkg.sv) 也包含它。CP 通过 [cp_pkg.sv](../hw/rtl/cp/cp_pkg.sv) 保留有类型的错误码和常量。共享区由 `GPU_CONFIG_BEGIN` 和 `GPU_CONFIG_END` 标记。区内每行定义一个整数，支持十进制数和带位宽的十进制、十六进制字面量。表达式和 RTL 专用宏放在区外。

[生成器](../sw/gpu_config.py) 校验共享区后写出 [C++17 头文件](../sw/generated/gpu_config.h)，供两个后端和独立驱动使用。汇编器直接读取共享区，`lui` 支持 `CONST_BASE_HI` 和 `FB_BASE_HI`，等于对应基址右移 12 位。两个后端的 Makefile 都会按依赖更新接口。提交硬件配置时一并提交生成头文件。

```bash
# 在仓库根目录执行
python3 sw/gpu_config.py          # 主动更新头文件
make -C sim/simulator check-config  # 只检查生成结果并运行配置测试
make -C sim/simulator test check-cli
make -C sim/run-sim lint check check-cli
```

### 地址与寄存器

全局地址按字节计。MMIO 窗口为 `[MMIO_BASE, MMIO_END)`，其余定长区域使用 `[BASE, BASE + SIZE)`。默认地址和访问权限见 [CMDS §7](CMDS.md)。运行时写入的队列、信号量和帧缓冲基址仍由各自的 MMIO 寄存器管理。内核中的常量地址在汇编时确定。

- AXI-Lite 译码窗口固定在地址 0 起的 4 KiB。当前 CP 寄存器使用 8 位偏移，按 4 字节对齐。每个偏移后面的 `// R`、`// W` 或 `// R/W` 供调试器的 `mmio` 命令显示。写权限由两端的 CP 实现检查。例如 host 仅在异常恢复时写 `CMD_HEAD`，命令流不能写它。
- 若要迁移门铃，可以把 `MMIO_DOORBELL` 的值从 `8'h10` 改为未占用的 `8'h78`，重新构建并在调试器执行 `mmio` 核对。新增寄存器还需实现读写行为。3D 命令及状态寄存器目前仅由 C++ 模拟器实现。
- 架构约束仍然有效。当前全系统顶层连接两个 SM，warp ID 为 3 位，内核和掩码按每 warp 8 个 lane 设计。改变端口宽度、SM 数量或指令格式时需配套修改实现。Verilator 将全局地址转换为有限的本地 RAM 地址，扩容时需核对 [gpu_system.sv](../sim/run-sim/rtl/gpu_system.sv) 的 `loc_addr`。
- 默认 `INSTR_SRAM_SIZE` 为 16 KiB。当前 [CP 装载路径](../hw/rtl/cp/cp.md#93-流式装载) 用 13 位计字，12 位寻址。扩大 bank 时需同步调整地址、计数、行读和取指端口，并复测末字退出和越界。
- 原始二进制、写死绝对地址的清单、CP 脚本和独立测试向量保留原始数值。变更接口后相应重建或更新这些输入。

### 推理实验的配置边界

`CMD_GEMM`、`MMIO_GEMM_STATUS` 和 `MMIO_GEMM_ERROR` 定义的是协议编号。当前 [仿真顶层](../sim/run-sim/rtl/gpu_system.sv) 明确传入 `HAS_GEMM=0`，独立 CP 的参数默认值为 1。只修改参数仍缺少计算、DMA、复位和返回通路。Kconfig 的三个选项只影响功能模拟器。

[TinyGPT 的模型区、KV 和工作区](TINYGPT.md#5-rtl-接入与内存预算) 按任务从 DDR 分配。改变 `DDR_BASE` 后应按相对偏移重算地址，并复查 `loc_addr` 与 3D 示例的缓冲区范围。训练超参数、分词器和量化比例随模型导出，避免将单个模型的约束固化到 RTL。

## 模拟器选项

使用 Linux Kconfig 的 `scripts/kconfig/conf`。Makefile 搜索 PATH、`/usr/lib/linux-kbuild-*` 和 `/usr/src/linux-headers-*`，也可用 `KCONFIG_CONF=/绝对路径/scripts/kconfig/conf` 指定工具。仅汇编内核或运行 RTL 仿真不需要它。

```bash
cd sim/simulator
make config         # 终端交互配置
make                # 生成配置头文件，重编模拟器和 demo
make olddefconfig   # 保留已有选择，新选项采用默认值
make defconfig      # 将本地选择重置为 Kconfig 默认值
```

首次直接执行 `make` 自动采用默认值。选择保存在本地 `.config`，生成的头文件位于 `build/config/include/generated/autoconf.h`。两者均不提交。启动信息显示当次实际采用的设置。

| Kconfig 选项 | 默认值 | 作用 |
|---|---:|---|
| `SIM_DIV_COST` | 8 | 整数除法与求余占用周期，配置范围 1 到 1024。命令行 `--div-cost N` 可覆盖 |
| `SIM_SHARED_CONFLICTS` | y | 同一 bank 的不同地址访问计入额外周期。关闭后保留访存结果 |
| `SIM_STRICT_MEM` | n | 对未知区域默认警告，打开后报 `NO_MEM_REGION`。单次运行可用 `--strict-mem` 开启 |

可给实验单独指定配置文件和构建目录，保留常用版本。

```bash
mkdir -p build/experiment
make BUILD=build/experiment KCONFIG_CONFIG=build/experiment/.config config
make BUILD=build/experiment KCONFIG_CONFIG=build/experiment/.config all images
build/experiment/simulator --image build/experiment/abs.bin
```

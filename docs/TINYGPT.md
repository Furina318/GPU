# TinyGPT 推理设计与使用

SimpleGPU 在 GPU 上完成从 token ID 到 logits 的前向计算。主机负责分词、加载权重、提交命令和采样。训练与模型导出在主机上完成。

## 1. 运行推理

在仓库根目录运行 `make -C sw/ai help` 查看模型文件和[启动步骤](../sw/ai/README.md#快速开始)。首次联调可用固定权重，无需下载语料或训练模型。

```bash
make -C sw/ai test-sm              # 指令模拟器，检查计算结果
make -C sw/ai check-sm-rtl-debug   # Verilator，检查完整硬件路径
```

有[导出的模型和分词器](../sw/ai/README.md#tinystories-实验)后，可在终端输入提示词，或用 SDL 同屏显示输入和续写。两种入口默认使用指令模拟器，加 `BACKEND=rtl` 切换到逐周期仿真。

```bash
make -C sw/ai infer
make -C sw/ai infer BACKEND=rtl TOKENS=1
make -C sw/ai sdl
make -C sw/ai sdl BACKEND=rtl TOKENS=2
```

用 `MODEL=目录` 指定模型，相对路径从 `sw/ai/` 算起。SDL 中按 Enter 提交，Esc 取消或退出，F11 切换全屏。运行信息留在终端。更多输入方式和采样选项见[推理入口](../sw/ai/README.md#输入提示词)。两种测试台请求格式及输出位置见 [RTL 启动说明](../sim/run-sim/README.md#tinygpt-推理)。

### 1.1 先跑一笔标量 GEMM

单独调试命令处理器（CP）时，可以绕过模型，检查一笔乘法的结果和完成状态。

<details>
<summary>展开 C++ 模拟器命令脚本</summary>

```bash
make -C sim/simulator build/simulator build/clear.bin
(
  cd sim/simulator
  cat > build/tiny-gemm.cp <<'CP'
gemm 0 0 0x10000000 0x10000010 0x10000020 0x00010001 1 0 0 0 0 0 0 0 0 0
read_reg 0x60 0x10004000
doorbell
CP
  build/simulator --image clear --cp-script build/tiny-gemm.cp --no-check --quiet \
    --write-word 0x10000000=3 --write-word 0x10000010=5 \
    --dump 0x10000020,1,build/tiny-c.txt --dump 0x10004000,1,build/tiny-status.txt
  cat build/tiny-c.txt build/tiny-status.txt
)
```

结果地址 `0x10000020` 应读到 `0x0000000f`（3 × 5），状态地址 `0x10004000` 应读到 `0x00000002`（DONE）。脚本只使用 `clear` 镜像初始化前端。对应的 [SoC 回归](../tb/tests/tensor/test_soc_gemm.py)还检查中断、信号量和错误隔离。

</details>

## 2. 执行顺序与交付

1. 主机在**加载**阶段上传模型参数和 SM 镜像。常驻会话在新请求开始时重置有效上下文、采样器和显示位置，复用权重与镜像。
2. **预填充**时，SM 计算嵌入和归一化，矩阵引擎执行线性投影。SM 按头写入 K、V 缓存并计算因果注意力，再完成残差和前馈网络。词表投影只处理最后一行，主机据此采样第一个新 token。
3. **解码**时，每步输入上一步采样的 ID，追加当前位置的 K、V，只读取有效前缀。生成 `N` 个新 token 需要一次预填充和 `N−1` 次单步解码。
4. 启用**显示**时，主机准备提示词和字形。2D 引擎把新增字形写入帧缓冲，可与下一步嵌入重叠。读回前执行 `FLUSH`，最后一帧单独等待完成。

### 流水化与算子融合

默认选用 `SCHEDULE=pipeline`。启用流水融合需要 v1 模型、`OPS=columns` 和每个 SM 四个 warp 槽。其他配置沿用批量调度。

- 多行归一化与量化在一次启动中完成。双 SM 按行处理注意力时，QKV 后处理直接写入 KV 缓存。
- FFN 从 8 行起合并上投影还原、GELU 和下投影输入量化。超过 8 行时沿硬件块边界切成两段，SM 处理前段的同时，矩阵引擎计算后段。两段使用独立的输入和输出区域，CP 在更新参数前等待异步 SM 完成。
- 输入达到 16 行时，QKV、注意力输出、FFN 下投影也按行分两段。下投影可先读取打包完成的前段，同时由 SM 继续打包后段。两段残差后处理共用一次启动，FFN 可在每个 SM 内共享通道比例和偏置。
- `dual` 和 `history` 将后半段 Attention 与前半段输出投影并行。两个 SM 分别检查矩阵写回信号，读后段数据前只做本地同步。
- 单行的 QKV、FFN 上投影和词表投影按输出通道分段。SM 先处理前段，等矩阵引擎发出完成信号后再读取后段。两段共用一次 SM 启动。
- 单行 `strict` 模式把下一次归一化和打包合入嵌入或残差回写。四个 warp 分担参数预取和分块打包，由 warp 0 保持原来的浮点累加顺序。

调试时用 `SCHEDULE=batch` 对照按层提交，用 `SCHEDULE=immediate` 定位单个算子。各入口的参数和依赖见 [SM 前向](../sw/ai/sm/README.md#流水调度)。

## 3. 主机模型与输入

| 模型 | 层数 | 隐藏宽度 | 注意力头数 | FFN 宽度 | 上下文上限 |
|---|---:|---:|---:|---:|---:|
| `debug` | 1 | 32 | 2 | 128 | 16 |
| `v1` | 4 | 128 | 4 | 512 | 128 |

每次处理一条非空提示词，生成数为正，`输入 token 数 + 生成数 − 1` 不得超过上下文上限。文本输入使用与训练一致的 byte-level BPE，词表含 1,024 项。输入嵌入与无偏置的词表投影共享权重。

各层采用 Pre-LayerNorm。注意力和前馈网络分别完成残差相加。LayerNorm 使用总体方差和 `ε=1e-5`，GELU 使用 tanh 近似。终端默认贪心解码，分数相同时选较小的 ID。SDL 默认采样，传入 `SDL_ARGS=--greedy` 可改用贪心解码。

## 4. 投影和数值约定

矩阵引擎执行 `A[M,K] × W[N,K]ᵀ → C[M,N]`。M 为输入行数，K 为输入宽度，N 为输出宽度。合并投影按 Q、K、V 的顺序切分。权重按输出通道连续存放，命令设置 `B_TRANSPOSED`。描述符字段和保留位见 [GEMM 编码](CMDS.md#611-gemm矩阵引擎opcode-0x18)。

- **量化**时，权重按输出通道、激活按行取比例 `s = max(abs(x))/127`。全零时取 1，零点为 0。按最近偶数舍入，将结果限制到 `[−127, 127]`。
- **传输**时，每字按小端序打包 4 个有符号 INT8，使用 INT32 累加。先转 FP32，依次乘行比例、通道比例，再加偏置和可选的残差。沿 K 分段时复用整行比例，累加完成后只加一次偏置。
- **归约**默认使用 `NORM=strict`，按列顺序累加。`tree` 和 `fast` 使用树形归约，舍入差异可能改变生成结果。逐位对拍时保持两侧模式相同。

## 5. RTL 接入与内存预算

[仿真 SoC](../sim/run-sim/rtl/gpu_system.sv) 通过 CP 调度两个 SM、矩阵引擎和 2D 引擎。驱动按[命令环](../sw/driver/README.md)剩余空间分批提交，在采样、诊断回读或缓冲区复用前满足数据依赖。每个 SM 的指令存储为 16 KiB，镜像大小包含 SGK1 头部。

[矩阵引擎](../hw/rtl/tensor/README.md)与 2D 引擎共享权重和图形数据的读端口。两者独立清错，写 `0x64` 清 GEMM 错误，写 `0x6C` 清 2D 错误。

下表使用默认地址，区间左闭右开。DDR 内的偏移相对 `DDR_BASE`，修改基址后按[配置指南](CONFIG.md)重新检查地址映射。

| 区间 | 用途 |
|---|---|
| DDR `[+0x000000, +0x200000)` | INT8 权重、位置参数、归一化参数、偏置和比例 |
| DDR `[+0x200000, +0x280000)` | FP32 KV 缓存，按层、K/V、头、位置、头维排列 |
| DDR `[+0x280000, +0x400000)` | 量化输入、矩阵结果、残差、临时张量和 logits，逐层复用 |
| `[0x10000000, 0x1007E900)` | SDL 完整帧，480 × 270，ARGB8888，每行 1,920 B |

3D 演示也使用 DDR 起始区，切换任务前需等待前一批完成并重新装入数据。SDL 显示帧缓冲的内容。接入外部显示器还需板级 DDR 映射、视频时序和扫描控制器，见 [FPGA 显示约定](../fpga/README.md#推理显示帧)。

## 6. 验收与性能报告

| 路径 | 检查范围 | 入口 |
|---|---|---|
| A 级 | 主机参考、量化和模拟器矩阵命令 | `make -C sim/simulator test-tinygpt` |
| B 级 | RTL 执行投影，主机负责其余算子和 KV | `make -C sw/ai check-rtl-debug` |
| C 级 | GPU 从 ID 计算到 logits，KV 驻留显存 | `make -C sw/ai check-sm-rtl-debug` |

已导出模型时，运行 `make -C sw/ai check-sm-rtl CASE=prompt0`，或在 `infer.py` 中加 `--verify`，逐项检查 INT32 结果、隐藏状态、KV、logits 和生成 ID。出现差异时，固定相同输入前缀，从第一处不一致的层和算子排查。

用 `make -C sw/ai bench-pipeline` 对照批量和流水调度，或用 `make -C sw/ai bench-decode` 单独检查单行 GEMV 分段。`make -C sw/ai bench-prefill` 单独测量多行分段，`make -C sw/ai bench-stages` 逐项对照后处理合并、FFN 参数共享和注意力调度，`make -C sw/ai bench-cuts` 对照相邻的单行切分点。比较时保持模型、输入、数值模式、显示和诊断选项一致。RTL 周期、主机耗时与板上实测分别记录。详细数据见 [TinyGPT 实验记录](../sw/ai/PERF.md)。

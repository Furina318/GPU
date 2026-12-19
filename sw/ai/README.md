# TinyGPT 软件参考与回归

在仓库根目录运行。沿用[模拟器构建环境](../../sim/simulator/README.md)，需要小端主机、C++17、Python 3.10 以上和标准库。无需下载语料或安装训练框架。

```bash
make -C sim/simulator test-tinygpt
cat sim/simulator/build/tinygpt/v1/tokens.tsv
```

[样例生成器](fixtures.py) 用种子 42 生成未训练的 FP32 权重，直接把下表中字符串的 ASCII 字节作为输入 ID。模型使用 1024 项词表，输入嵌入与无偏置的词表投影共享权重。两组请求独立运行，定长贪心生成，平分时选最小 ID。

| 配置 | 层数 × 宽度，头数，上下文 | 输入 | 新 token | GEMM | 投影 MAC |
|---|---|---|---:|---:|---:|
| debug | 1 × 32，2 头，16 | `Once` | 2 | 10 | 126,976 |
| v1 | 4 × 128，4 头，128 | `Once upon a time` | 16 | 272 | 26,476,544 |

这些用例验证数值和命令路径。当前没有训练过的检查点或 BPE 分词器，无法据此判断语言质量或达到 [A级验收](../../PLAN.md)。SoC RTL 仍关闭 GEMM。

## 验证了什么

1. [C++ 前向](tinygpt.cpp)用 FP32 全前缀重算检查增量推理。逐层输出、KV 和最后一行 logits 均要求有限，容差为 `1e-4 + 1e-4 × abs(参考值)`。同时检查因果性、历史 KV 不变、最后合法位置、非法输入和清缓存后的第二个请求。[独立 Python 复算](../../tb/tests/transformer/check_reference.py)从导出的权重逐个位置计算，用双精度核对每层输出及 logits。
2. W8A8 权重按输出通道、激活按行量化，零点为 0。嵌入查表先还原共享行。主机参考直接计算 INT32 点积。[模拟器后端](sim_gemm.hpp)将 INT8 权重加载一次，经命令环逐条提交 `B_TRANSPOSED` GEMM，等队列清空且状态为 `0x2` 后读回 C。每个 INT32 元素都与主机点积比较。后续算子使用实际读回值，KV、归一化、注意力、GELU 及采样均在主机执行。
3. [回归程序](../../tb/tests/transformer/test_tinygpt.cpp)让三条路径各自使用上一步的贪心 ID。v1 预填充 16 行后已得到第一个新 ID，再解码 15 次。W8A8 主机与模拟器的 16 个 ID 一致。当前样例的 FP32 和 W8A8 在第 6 个新 ID 首次分歧，分别为 163 和 333。后续两者读取的前缀已有差异，不能直接用来估算单步量化误差。

## 复用输出

每次运行更新 `sim/simulator/build/tinygpt/{debug,v1}/`。两套结果合计约 6 MiB，均由 Git 忽略。二进制数组均为连续行主序、小端序，无文件头。

| 文件 | 含义 |
|---|---|
| `manifest.json`、`weights.f32` | 版本、种子、输入、执行命令、文件 SHA-256，以及每个 FP32 张量的字节偏移、形状与大小。主配置共 940,800 个参数 |
| `tokens.tsv`、`commands.tsv` | 从 0 开始的步号、各后端新 ID，以及每条 CP 命令的序号、权重名和 16 个无符号十进制字。词表投影使用 `embedding` |
| `{fp32,w8a8,simu}.layerL.f32` | 第 L 层所有有效位置的输出，按位置、宽度排列。v1 有 31 行，debug 有 5 行 |
| `{fp32,w8a8,simu}.kv.f32`、`*.logits.f32` | 请求结束时完整缓存，顺序为层、K/V、头、位置、头维。logits 每个生成步骤 1024 项 |
| `qkv.w.i8`、`qkv.w_scale.f32` | 首层 QKV 的 W[N,K] 与每个输出通道的比例。浮点权重和偏置在 `weights.f32` 的 `blocks.0.qkv.weight` 和 `blocks.0.qkv.bias` |
| `{prefill,decode}.cmd.u32` | 首层预填充和首次解码各一条完整描述符，v1 的 M 分别为 16 和 1，K=128、N=384 |
| 同前缀的 `input.f32`、`a.i8`、`a_scale.f32` | W8A8 路径首层归一化后的 A[M,K]、量化字节和 M 个行比例 |
| 同前缀的 `c.i32`、`output.f32` | 首层原始 INT32 输出 C[M,N] 及按 `(float(C) × sA) × sW + bias` 还原的结果 |

提取单个算例时，按描述符 word2、word3 写入 A 和 W，按 word4 读回 C。对照 [GEMM 格式](../../docs/CMDS.md#611-gemm矩阵引擎opcode-0x18)。描述符使用完整 DDR 地址，缩小 RAM 的测试配置需要先检查映射范围。

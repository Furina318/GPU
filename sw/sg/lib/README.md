# SG 的 FP32 矩阵库

在 `sw/sg/` 下的内核中导入 [matrix.sg](matrix.sg)。矩阵以连续的 `f32[]` 缓冲区传入，尺寸可以在启动时指定。所有函数都在 SM 上执行。要在单个线程里变换一个顶点，可用[小型矩阵](../../grammer.md#34-小型矩阵)。需要 INT8 输入、INT32 累加时，项目另有主机提交的 [GEMM 命令](../../../hw/rtl/tensor/README.md)。

## 运行和比较

在仓库根目录运行。`--m` 是输出行数，`--n` 是输出列数，`--k` 是内积长度。三个参数均默认为 32。

```bash
make -C sim/simulator run-sg KERNEL=matmul ARGS="--warps 8"
make -C sim/simulator bench-sg-matmul ARGS="--m 128 --n 128 --k 128 --compare"
make -C sim/simulator bench-sg-matmul ARGS="--m 67 --n 95 --k 129 --row-major --warps 5"
make -C sim/run-sim bench-sg-matmul ARGS="--m 32 --n 32 --k 32 --compare"
```

- `run-sg KERNEL=matmul` 使用项目的 32×32 预设。预设只给每个矩阵留了 4096 字节。放大矩阵时使用 `bench-sg-matmul`，直接覆盖预设尺寸会使缓冲区重叠。
- [基准脚本](../../tests/bench_sg_matmul.py)按实际尺寸生成独立的 DDR 缓冲区和临时清单，默认启用全部 warp。当前测试台映射给 DDR 的空间是 16 MiB，包括三个矩阵、对齐和输出首尾的保护区。
- 默认 A 按列存。`--row-major` 改成 A、B、C 全部按行存。`--compare` 会给逐行版和分块版提供相同的数据、布局、线程数和周期上限。每次都用 Python 独立计算的结果检查 C 的每个字，另查首尾各 8 个字。输入为固定种子生成的 −2 至 2 之间的整数，保证 FP32 可以精确表示累加结果。
- 默认周期预算是 `max(CP_TIMEOUT_CYCLES, 64 × M × N × K)`，最高为 `0xffffffff`。可用 `--max-cycles` 覆盖。功能模拟器适合快速扫尺寸。RTL 逐周期仿真，建议先跑 32×32。

## 在自己的内核中调用

下面的程序使用常见的行主序。主机依次提供三个缓冲区的字节地址、三个维度和本次启动的总线程数。项目的 [matmul.sg](../matmul.sg) 用相同签名调用 `gemm`，与现有的列主序 A 输入相容。

```sg
import "lib/matrix.sg";

kernel product(a: f32[], b: f32[], c: f32[],
               m: i32, n: i32, k: i32, stride: i32) {
    gemm_rows(a, b, c, m, n, k, stride);
}
```

`C = A × B` 中 A 的形状为 M×K，B 为 K×N，C 为 M×N。缓冲区起点需按 4 字节对齐。B 和 C 都按行存，`B[t,j]` 在 `b[t*n+j]`，`C[i,j]` 在 `c[i*n+j]`。C 必须与输入分开，所有下标和元素数量需能用非负 `i32` 表示。

| 调用 | A 中第 i 行、第 t 列的位置 |
|---|---|
| `gemm(a,b,c,m,n,k,stride)` | `a[t*m+i]`，列主序 |
| `gemm_rows(a,b,c,m,n,k,stride)` | `a[i*k+t]`，行主序 |
| `gemm_strided(a,b,c,m,n,k,stride,row_step,k_step)` | `a[i*row_step+t*k_step]`，步长以元素为单位，可用于带行尾填充的 A |

`stride` 是 `实际启动的 warp 数 × WARP_SIZE`，与矩阵行距无关。每个函数要由全部线程调用一次，函数内部负责分工。连续操作之间若要跨 SM 读取前一步的结果，分两次启动内核，并等待前一次完成。`sm_barrier()` 只能在同一个 SM 内同步。

## 其他操作

| 调用 | 输入和输出 |
|---|---|
| `gemv(a,x,y,m,k,stride)` | 行主序 M×K 的 A 与长度 K 的 x 相乘，输出长度 M 的 y。每个 warp 处理一行，按 lane 分担内积，再用 `warp_sum` 汇总。浮点舍入顺序可能和串行内积不同 |
| `transpose_f32(src,dst,m,n,stride)` | 将行主序 M×N 转为行主序 N×M。源和目标不能重叠 |
| `axpby(x,y,alpha,beta,count,stride)` | 对连续的 `count` 个元素执行 `y[i] = fma(alpha,x[i],beta*y[i])`。系数是 `f32`，y 需要先初始化 |

## 分块为什么能快

一个线程用四个 `vec2<f32>` 保存 4 行、2 列的部分和。两列之间相隔 `N / 2`，这样相邻 lane 通常会读取 B 的相邻元素。每个内积步骤读取 4 个 A 元素和 2 个 B 元素，执行 8 次 `fma`。原本逐个输出计算要读 16 个元素。循环结束后再写一次 C。奇数列最后一列、底部不足四行的部分用单独的内积补齐。无须手动填零。

两种乘法都沿 K 递增的方向执行 FP32 融合乘加。分块版在当前配置下占用 30 个寄存器，每线程有 31 个可写寄存器。若扩展内核时遇到 E001，可将其他阶段放到独立的内核，避免在调用时保留额外局部变量。

以下是上述 `--compare` 命令在 8 个 warp 下的实测值，使用[清单 JSON](../../frontend/README.md#2-统一退出码)报告的周期。RTL 计数包含清单装载等开销。加速比只比较同一后端和尺寸，较小或不规则的矩阵可能因分块开销而收益较低。

| 后端 | M×N×K | 逐行版 | 4×2 分块 | 加速比 |
|---|---|---:|---:|---:|
| 功能模拟器 | 128×128×128 | 2,114,732 | 662,884 | 3.19× |
| RTL | 32×32×32 | 146,226 | 36,038 | 4.06× |

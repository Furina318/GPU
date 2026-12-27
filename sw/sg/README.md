# 用 SG 写第一个 GPU 内核

在仓库根目录运行下面的命令。模拟器会编译 [abs.sg](abs.sg)，准备输入、执行内核并逐字校验结果。

```bash
make -C sim/simulator run-sg KERNEL=abs
```

```sg
kernel abs(data: float[], n: int):
    for i in parallel(n):
        x = data[i]
        if x < 0.0:
            data[i] = -x
```

`data` 指向一组浮点数，`n` 是元素数。每个线程取一个下标，只有下标小于 `n` 的线程才读数组。默认启动 4 个 warp，每个 warp 有 8 个线程，因此这一轮最多处理 32 个元素。负零和 NaN 都不满足 `x < 0.0`，原始位型保持不变。

## 数据比线程多时

[fill.sg](fill.sg) 用同一批线程分多轮填色。主机把本次启动的线程总数传给 `stride`。比如启动 64 个线程，线程 0 写入下标 0、64、128，依此类推。最后一轮自动跳过超出范围的下标。

```sg
kernel fill(n: int, color: int, stride: int):
    for i in parallel(n, stride):
        framebuffer[i] = color
```

`fill` 复用 `clear` 的前三个参数。下面用它的第 0 帧验证 333 个像素，用 `--param 4=...` 改变颜色。

```bash
make -C sim/simulator run-sg KERNEL=fill ARGS="--kernel clear --fb 37x9 --warps 8 --param 4=0xff3366cc"
```

## 接着读什么

| 示例 | 可以学到什么 |
|---|---|
| [clear.sg](clear.sg) | 读取帧号和速度，分别计算 RGB 三个通道 |
| [anim.sg](anim.sg) | 从像素编号得到坐标，画条纹和移动的菱形 |
| [gouraud.sg](gouraud.sg) | 传入多个缓冲区，用 `fma` 变换顶点坐标 |
| [matmul.sg](matmul.sg) | 将输出行分给线程，用 `range` 遍历列和内积 |
| [mask_low.sg](mask_low.sg) | 先检查下标再读数组，区分算术和逻辑右移 |
| [relu_swap.sg](relu_swap.sg) | 通过共享数组和两次屏障反转一块数据并取绝对值，需启动一个完整 SM |
| [rms_norm.sg](rms_norm.sg) | 用 `warp_sum`、浮点除法和开方做一行的均方根归一化 |

`abs`、`clear`、`anim`、`gouraud` 和 `matmul` 使用现有的[主机参数表](../kernels/kernel_specs.h)和[校验器](../verify/cases_builtin.h)。其余示例需要指定参数和输入，可参考[测试](../tests/test_sg.py)和[语言手册](../grammer.md)。`rms_norm` 是教学示例，TinyGPT 继续使用[手写的 SM 内核](../ai/sm/README.md)。

## 看编译结果

```bash
make -C sim/simulator sg             # 仅编译，生成 build/sg/ 下的 .S 和 .bin
python3 sw/compiler.py sw/sg/abs.sg --stats
make -C sim/simulator check-sg       # 编译器、汇编器、五个内置内核与边界用例
make -C sim/run-sim check-sg         # 在 RTL 上验证五个内置内核，需 Verilator
make -C sim/run-sim run-sg KERNEL=anim ARGS="--frames 3 --fb 32x32"
```

先对照 `sim/simulator/build/sg/abs.S` 里的源代码行，再用 `--disasm` 查看展开后的机器指令。手写内核的镜像仍放在 `sim/simulator/build/` 下。

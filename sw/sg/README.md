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

## 用矩阵库处理大数组

[matmul.sg](matmul.sg) 直接调用 [lib/matrix.sg](lib/matrix.sg) 的 `gemm`。A 按列存，B 和 C 按行存。每个线程算 4 行、2 列共 8 个输出，最后补齐边缘。第一条命令使用 32×32 预设。想改尺寸时用 `bench-sg-matmul`，它会按实际尺寸分配缓冲区并校验全部结果。

```bash
make -C sim/simulator run-sg KERNEL=matmul ARGS="--warps 8"
make -C sim/simulator bench-sg-matmul ARGS="--m 128 --n 128 --k 128 --compare"
make -C sim/simulator bench-sg-matmul ARGS="--m 67 --n 95 --k 129 --row-major"
make -C sim/run-sim bench-sg-matmul ARGS="--m 32 --n 32 --k 32 --compare"
```

`--compare` 对照一线程算一行的 SG 实现。`--row-major` 让三个矩阵都按行存放，对应 `gemm_rows`。矩阵与向量相乘、转置、线性组合和如何传入自己的数组见[矩阵库说明](lib/README.md)。

## 在二维画布上变换坐标

[weave.sg](weave.sg) 用 `parallel2d` 直接拿到当前像素的列号 `p.x` 和行号 `p.y`。`mat2` 把坐标变换为 `(x+y, y-x)`，两组色带就沿对角线交错。`Palette` 结构体集中保存经线、纬线、底色。主机按字段顺序传入颜色，第二条命令演示了如何改色。

```bash
make -C sim/simulator run-sg KERNEL=weave ARGS="--fb 96x64 --view"
make -C sim/run-sim run-sg KERNEL=weave ARGS="--fb 64x40 --param 12=0xffbc284f --view"
```

## 用向量画落日

从仓库根目录运行 [sunset.sg](sunset.sg)。主机会根据 `--fb` 和 `--warps` 自动提供画布宽度、高度和线程总数。这个示例默认使用全部 warp，当前配置为 8 个，分布在两个 SM 上。模拟器会逐像素校验，安装 SDL2 后还可以打开窗口。

```bash
make -C sim/simulator run-sg KERNEL=sunset ARGS="--fb 800x500 --view"
make -C sim/run-sim run-sg KERNEL=sunset ARGS="--fb 64x40 --view"
```

无桌面时可以导出一帧。下面的文件保存在 `sim/simulator/build/sg/sunset.ppm`。

```bash
make -C sim/simulator run-sg KERNEL=sunset ARGS="--fb 800x500 --fb-out build/sg/sunset.ppm"
```

先看一个只画单色的版本。`import` 引入[颜色函数](lib/color.sg)，`fn` 把调色方法封装起来，`vec4<f32>` 依次存红、绿、蓝和透明度。`『 』` 和 `{ }` 都可以包裹语句块。

```sg
import "lib/color.sg";

fn paint(c: vec4<f32>, brightness: f32) -> i32 {
    return pack_argb8(vec4(c.rgb * brightness, c.a));
}

kernel solid(width: i32, height: i32, stride: i32) {
    var color: vec4<f32> = vec4<f32>(1.0, 0.0, 0.0, 1.0);
    for i in parallel(width * height, stride) 『
        framebuffer[i] = paint(color, 1.0);
    』
}
```

保存为 `sw/sg/solid.sg` 后，运行 `make -C sim/simulator run-sg KERNEL=solid ARGS="--fb 64x40 --warps 4 --param 0=64 --param 4=40 --param 8=32 --no-check --view"`。自定义内核需自行传参。试试把 `color.rgb` 换成 `color.bgr`，画面会从红色变成蓝色。

### 落日如何分配工作

同一行的天空颜色相同，太阳内部的颜色也相同。`sunset.sg` 给每个 warp 分配一行，按 `warp_id()` 选择起始行，之后每次前进 `stride / WARP_SIZE` 行。`span` 把同色区间交给相邻 lane 连续写入。只有圆边的窄带需要用 `length`、`smoothstep` 和 `mix` 逐像素混合，左右对称的位置共用一次计算。`color.rgb = color.bgr * ...` 交换红蓝通道并调整亮度。修改示例配色时可加 `--no-check` 跳过原图校验。

### 大画布和实际帧率

两端显式指定 `--fb 800x500` 时都会自动扩大周期预算。需要测试超时边界时，显式的 `--max-cycles N` 会覆盖自动值。功能模拟器适合预览大图，RTL 每个时钟都要计算硬件状态，一张大图仍可能需要几十秒。

落日是静态图。`--view` 默认渲染一次，窗口保留到按 Esc 或关窗。测 RTL 的实际吞吐量时用下面的命令，每帧重新提交内核，`--fps 0` 取消人为限速。

```bash
make -C sim/run-sim run-sg KERNEL=sunset ARGS="--fb 64x40 --frames 3 --fps 0 --no-perf"
```

## 接着读什么

| 示例 | 可以学到什么 |
|---|---|
| [clear.sg](clear.sg) | 读取帧号和速度，其他内核可用 `import clear.sg;` 复用 `clear_color` |
| [sunset.sg](sunset.sg) | 用 [图形函数库](lib/) 和向量画渐变、圆形和水面倒影 |
| [weave.sg](weave.sg) | 用 `parallel2d`、`mat2` 和结构体画编织纹理 |
| [anim.sg](anim.sg) | 从像素编号得到坐标，画条纹和移动的菱形 |
| [gouraud.sg](gouraud.sg) | 传入多个缓冲区，用 `fma` 变换顶点坐标 |
| [matmul.sg](matmul.sg) | 用[矩阵库](lib/README.md)分块计算浮点矩阵乘积 |
| [mask_low.sg](mask_low.sg) | 先检查下标再读数组，区分算术和逻辑右移 |
| [relu_swap.sg](relu_swap.sg) | 通过共享数组和两次屏障反转一块数据并取绝对值，需启动一个完整 SM |
| [rms_norm.sg](rms_norm.sg) | 用 `warp_sum`、浮点除法和开方做一行的均方根归一化 |

`abs`、`clear`、`anim`、`gouraud`、`matmul`、`sunset` 和 `weave` 使用[主机参数表](../kernels/kernel_specs.h)和[校验器](../verify/cases_builtin.h)。其余示例需要指定参数和输入，可参考[测试](../tests/test_sg.py)和[语言手册](../grammer.md)。`rms_norm` 是教学示例，TinyGPT 继续使用[手写的 SM 内核](../ai/sm/README.md)。

## 看编译结果

```bash
make -C sim/simulator sg             # 仅编译，生成 build/sg/ 下的 .S 和 .bin
python3 sw/compiler.py sw/sg/abs.sg --stats
make -C sim/simulator check-sg       # 编译器、汇编器、七个内核与边界用例
make -C sim/run-sim check-sg         # 在 RTL 上验证七个内核和矩阵库，需 Verilator
make -C sim/run-sim run-sg KERNEL=anim ARGS="--frames 3 --fb 32x32"
```

先对照 `sim/simulator/build/sg/abs.S` 里的源代码行，再用 `--disasm` 查看展开后的机器指令。手写内核的镜像仍放在 `sim/simulator/build/` 下。

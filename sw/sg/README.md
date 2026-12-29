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

## 用一个文件做动画

在仓库根目录运行 `./sg run life`。窗口中金色表示新生，薄荷绿表示存活，灰蓝色表示刚消失的细胞。按空格暂停或继续，按右方向键前进一帧并暂停，按 Esc 退出。第一次运行会用 Make 构建驱动，窗口需要 SDL2。无桌面时可直接导出图像。

```bash
./sg run life --headless --frames 16 --ref life --dump last.ppm
./sg run life --backend rtl --fb 13x9 --warps 5 --frames 6 --ref life --ppm-dir frames
./sg new life mine.sg
./sg run mine.sg
```

`new` 只复制一个可独立运行的源文件，已有同名文件时会停止。省略目标名时创建 `life.sg`。裸名 `life` 和 `ripple` 指向仓库示例，运行自己的文件请带上 `.sg`。可以在任意目录保存源文件，`import` 仍相对源文件解析。驱动自动编译、装载镜像一次，再逐帧传参、启动和读回画面，无需写 C++、汇编或修改内核表。

**想改生命游戏**，打开 [life.sg](life.sg) 的副本。第 0 帧由 `seed` 确定初态，之后每帧演化一代。上下、左右边界相接，八个方向分别计数。试着让有六个邻居的空格也能出生，在 `evolve` 开头加一行 `if alive == 0 and count == 6 { return 1; }`。只改配色可编辑 `paint`。改过规则或颜色后去掉 `--ref life`，它用原版规则和配色在 CPU 上独立演化，逐帧比较全部 ARGB 字，失败时报告帧号、首个不符坐标和两边的值，退出码为 3。

**想从空白画布开始**，执行 `./sg new ripple art.sg`，替换 [ripple.sg](ripple.sg) 里的 `pixel` 函数即可。也可以把下面的完整程序保存成 `bands.sg`，用 `./sg run bands.sg` 运行。

```sg
kernel bands(width: i32, height: i32, stride: i32, frame: i32) {
    for p in parallel2d(width, height, stride) {
        var blue = (p.x + p.y + frame) & 255;
        framebuffer[p.y * width + p.x] = 0xff183200 | blue;
    }
}
```

### 帧参数与状态

`./sg run` 按顺序检查参数类型，参数名可以自选。前四个参数依次为宽、高、总线程数和从 0 开始的帧号，均为 `i32`。需要记忆上一帧时追加 `prev: i32[], next: i32[]`，也可将两个数组都换成 `f32[]`。

- 每个数组有 `width * height` 个元素。第 0 帧直接写满 `next`，之后只读 `prev`，每格写一次 `next`。任何一帧都应写满 `framebuffer`，显示格式为 `0xAARRGGBB`。
- [驱动](../kernels/sg_frame.h)把画面、状态 A、状态 B 顺序放在 `FB_BASE` 起的三个等大区域，总计每像素 12 B，最多 15 MiB。第 0 帧读 A 写 B，第 1 帧读 B 写 A。每次等所有 SM 退出再交换地址，状态始终留在显存。画面不参与交换。
- `parallel2d` 自动分配坐标并处理行尾。读取邻居时仍须处理边界。上代状态在整帧内只读，不需要在循环中插入屏障。若某个算法必须跨 SM 交换结果，将下一阶段放到下一次启动，`sm_barrier()` 只覆盖一个 SM。

[Life](life.sg) 的每个线程先把正上方、当前位置和正下方的状态相加，再用 `shuffle` 和 `shuffle_down` 取得左右两列的和。计算八邻居总数时，中间列只计上下两格。每组首尾线程从显存补读相邻列，末组未满时由行尾线程负责右侧回绕。宽度为 1 时两个方向都要计数。运行 `make -C sim/run-sim bench-sg-life` 可与[直接读取版本](../tests/life_direct.sg)对照。

### 运行选项

| 选项 | 效果 |
|---|---|
| `--backend sim` / `--backend rtl` | 默认使用功能模拟器，画布 96×64。RTL 需要 Verilator，逐周期计算，默认 24×16 |
| `--fb 37x23 --warps 5` | 画布和并行度，默认按镜像允许的最大 warp 数启动。包含 `barrier()` 时限一个 SM |
| `--view --scale 8 --fps 12` | 窗口放大和限速。0 帧/秒表示不限速。放大倍数不改变计算量 |
| `--headless --frames 8` | 不开窗跑 8 帧。无窗口默认一帧，窗口默认持续播放 |
| `--dump last.ppm` / `--ppm-dir frames` | 导出末帧或逐帧输出 `frame_0000.ppm` 等 P6 RGB 文件，省略 alpha |
| `--ascii` / `--stats` | 终端彩色预览或打印编译资源和运行统计 |

指定帧数、图像导出或终端预览时默认不开窗，可用 `--view` 同时显示。运行 `./sg run --help` 查看全部选项。普通计算内核、已有参数预设及调试器继续用下文的 `make run-sg`。功能模拟器的普通 `run-sg` 入口只执行一帧。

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

保存为 `sw/sg/solid.sg` 后，运行 `make -C sim/simulator run-sg KERNEL=solid ARGS="--fb 64x40 --warps 4 --param 0=64 --param 4=40 --param 8=32 --no-check --view"`。普通入口需自行传参。改成[帧程序](#用一个文件做动画)时，在 stride 后添加 `frame: i32`，直接运行 `./sg run sw/sg/solid.sg`。试试把 `color.rgb` 换成 `color.bgr`，画面会从红色变成蓝色。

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
| [life.sg](life.sg) | 用双缓冲读取八个方向的邻居，逐代演化，独立设置颜色 |
| [ripple.sg](ripple.sg) | 用像素位置和帧号画动态波纹 |
| [clear.sg](clear.sg) | 读取帧号和速度，其他内核可用 `import clear.sg;` 复用 `clear_color` |
| [sunset.sg](sunset.sg) | 用 [图形函数库](lib/) 和向量画渐变、圆形和水面倒影 |
| [weave.sg](weave.sg) | 用 `parallel2d`、`mat2` 和结构体画编织纹理 |
| [anim.sg](anim.sg) | 从像素编号得到坐标，画条纹和移动的菱形 |
| [gouraud.sg](gouraud.sg) | 传入多个缓冲区，用 `fma` 变换顶点坐标 |
| [matmul.sg](matmul.sg) | 用[矩阵库](lib/README.md)分块计算浮点矩阵乘积 |
| [mask_low.sg](mask_low.sg) | 先检查下标再读数组，区分算术和逻辑右移 |
| [relu_swap.sg](relu_swap.sg) | 通过共享数组和两次屏障反转一块数据并取绝对值，需启动一个完整 SM |
| [rms_norm.sg](rms_norm.sg) | 用 `warp_sum`、浮点除法和开方做一行的均方根归一化 |

`abs`、`clear`、`anim`、`gouraud`、`matmul`、`sunset`、`weave` 和 `life` 使用[主机参数表](../kernels/kernel_specs.h)和[校验器](../verify/cases_builtin.h)。`ripple` 也有参数预设。其余示例需要指定参数和输入，可参考[测试](../tests/test_sg.py)和[语言手册](../grammer.md)。`rms_norm` 是教学示例，TinyGPT 继续使用[手写的 SM 内核](../ai/sm/README.md)。

## 看编译结果

```bash
make -C sim/simulator sg             # 仅编译，生成 build/sg/ 下的 .S 和 .bin
python3 sw/compiler.py sw/sg/abs.sg --stats
make -C sim/simulator check-sg       # 编译器、汇编器、帧程序与内核边界用例
make -C sim/run-sim check-sg         # 在 RTL 上验证帧程序、内核和矩阵库，需 Verilator
make -C sim/run-sim run-sg KERNEL=anim ARGS="--frames 3 --fb 32x32"
```

先对照 `sim/simulator/build/sg/abs.S` 里的源代码行，再用 `--disasm` 查看展开后的机器指令。手写内核的镜像仍放在 `sim/simulator/build/` 下。

## 变更记录

| 编号 | 内容 |
|---|---|
| 1 | Life 改用 warp 内交换列和，覆盖行尾、单列和单行画布。 |

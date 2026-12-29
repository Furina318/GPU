# SG 着色语言手册

版本 2.2 · [入门和示例](sg/README.md) · [解析器](sg_parser.py) · [模块](sg_module.py) · [类型布局](sg_types.py) · [向量与矩阵](sg_vectors.py) · [编译器](compiler.py) · [汇编器](assembly.py)

## 1. 第一个内核

```sg
kernel abs(data: float[], n: int):
    for i in parallel(n):
        x = data[i]
        if x < 0.0:
            data[i] = -x
```

在仓库根目录执行 `make -C sim/simulator run-sg KERNEL=abs`。主机准备 32 个 FP32 数，默认启动 32 个线程。每个线程检查一个元素，只把小于零的值翻转符号。结果由现有的 `abs` 校验器逐字检查。

入口文件写一个 `kernel`。所有线程从同一处开始，各有自己的局部变量。程序到达末尾会自动退出。写下 `data[i]` 即可读写第 i 个元素，参数装载、字节地址、寄存器、谓词和分支收敛点由工具链生成。

想先画图，可以运行 `make -C sim/simulator run-sg KERNEL=sunset ARGS="--fb 160x100 --warps 8 --view"`。完整的[落日示例](sg/sunset.sg)用 `vec2` 表示像素中心，用 `vec4` 表示 RGBA 颜色，最后写入帧缓冲。

## 2. 源文件格式

- `#` 或 `//` 开始行注释。换行或分号都能结束一条语句，块的右括号前可省略分号。圆括号和方括号内可以换行。
- `kernel`、`fn`、`if`、`else`、`while` 和 `for` 可以用 `{ ... }`、`『 ... 』` 或冒号加缩进。每一对括号必须匹配。括号块内的缩进只影响排版，冒号块内需要保持一致的缩进。
- 名字以英文字母或下划线开头，后接字母、数字或下划线。双下划线前缀留给编译器。名字区分大小写。
- `i32` 和 `int` 都表示有符号 32 位整数，`f32` 和 `float` 都表示 FP32。十进制和十六进制整数可写作 `20`、`0xff`。浮点数可写作 `2.0`、`1e-5`、`2f`。`bool` 取 `true` 或 `false`，主机传参时分别写 1 或 0。
- 文件开头可定义整数常量，如 `const TILE = 16`。内置常量 `WARP_SIZE`、`WARPS_PER_SM`、`NUM_SM` 来自[共享硬件配置](../hw/rtl/defines.vh)。`SM_THREADS` 是每个 SM 的线程容量，即 `WARP_SIZE * WARPS_PER_SM`。

## 3. 参数与变量

### 3.1 主机参数

```sg
kernel scale(src: float[], dst: float[], n: int, factor: float):
    for i in parallel(n):
        dst[i] = src[i] * factor
```

签名从左到右对应常量区中连续的 32 位字，遵循 [PARAMS 命令](../docs/CMDS.md)。`float[]` 或 `int[]` 占一个地址字，数组长度需要另传。上例的主机参数为

| 字节偏移 | 名字 | 填入的值 |
|---|---|---|
| 0 | src | 输入缓冲区的字节地址 |
| 4 | dst | 输出缓冲区的字节地址 |
| 8 | n | 元素数 |
| 12 | factor | FP32 位型，2.0 对应 `0x40000000` |

用 `--stats` 查看偏移，主机用 `--param 偏移=值` 传参。地址必须按 4 字节对齐。内置内核的顺序见 [kernel_specs.h](kernels/kernel_specs.h)。编译器负责生成内核，主机负责分配和初始化缓冲区、设置参数与启动线程。

### 3.2 局部变量

`var` 声明新变量，可以写明类型或让编译器从初值推断。仍可省略 `var`，直接用第一次赋值定义变量。后续赋值必须同类型。可以使用 `+=`、`-=`、`*=`、`/=`。块内首次定义的变量只在该块和它的内层可见。若要保留分支结果，先在外层定义变量。

```sg
color = dark
if x < 10:
    color = light
pixels[i] = color
```

整数和浮点数混合运算时，整数先转为 FP32。单独的赋值和函数形参要求类型匹配。用 `float(i)` 和 `int(x)` 显式转换。FP32 转整数向零截断，溢出时饱和。整数转 FP32 按最近偶数舍入。

### 3.3 向量与分量

```sg
var color: vec4<f32> = vec4<f32>(1.0, 0.0, 0.0, 1.0);
var uv = vec2(0.25, 0.75);
var white = vec3<f32>(1.0);
uv.xy = uv.yx;
color.rgb = mix(color.bgr, white, uv.x);
var faded = vec4(color.rgb * 0.5, color.a);
```

- `vec2`、`vec3` 和 `vec4` 支持 `i32` 或 `f32` 分量。构造器可以只传一个标量来填满向量，也可以拼接同类型的标量和向量，总分量数须与目标一致。`vec2(1, 2)` 推断为 `vec2<i32>`，要得到浮点分量请写 `vec2(1.0, 2.0)`。
- 每个线程独立持有整个向量。`vec4` 占用该线程的四个寄存器，warp 的八个线程仍可各自处理一个像素。
- `xyzw` 和 `rgba` 都按第 1 到第 4 个分量排列。一次选择只能用其中一套，不能越界。读取允许重复，如 `uv.xxy`。写入不能重复，如 `uv.xx = uv` 会报错。交换分量时先读完右侧，再写回左侧。
- `+ - * /` 对相同维数的向量逐分量运算。标量可以放在任一侧，例如 `1.0 - color.rgb`。整数向量还支持取余和位运算。比较时选择标量分量，如 `if color.a > 0.0 { ... }`。
- 向量按连续 32 位字传递和存储，`vec3<f32>` 恰好占 12 字节。签名 `kernel k(p: vec3<f32>, dst: vec4<i32>[], n: i32)` 中，`p` 起于偏移 0，`dst` 的地址位于 12，`n` 位于 16。`dst[i]` 从基址加 `16 * i` 处读写四个分量，也能只写 `dst[i].xy`。

### 3.4 小型矩阵

`mat2<f32>`、`mat3<f32>`、`mat4<f32>` 是按行存放的浮点方阵，分别占 4、9、16 个字。构造时传一个浮点数生成对角阵，或传入各行向量，也可以按行列出全部分量。`f32(v)` 和 `i32(v)` 可以逐分量转换数值向量。

```sg
var m: mat2<f32> = mat2(vec2(1.0, 2.0), vec2(3.0, 4.0));
var p = vec2(1.0, 2.0);
var q = m * p;                // (5, 11)
var r = transpose(m) * p;     // (7, 10)，等价于 p * m
var identity = mat3(1.0);
identity.row0.yz = vec2(2.0, 3.0);
```

用 `.row0` 到 `.row3` 选择矩阵中存在的行，再用 `.xyzw` 读写分量。相同维度的方阵可以相加、相减、相乘。矩阵可乘浮点标量或除以浮点标量。矩阵乘法逐项使用 FP32 乘法、加法，按内积下标从小到大累加。

每个线程最多有 31 个可写寄存器。`mat4 * vec4` 适合变换一个顶点，同时保存两个完整的 `mat4` 就会超出预算。需要处理大矩阵时，把数据放在数组中，使用 [FP32 矩阵库](sg/lib/README.md)。

### 3.5 结构体

```sg
struct Vertex {
    pos: vec2<f32>,
    color: vec4<f32>,
}

fn transform(v: Vertex, m: mat2<f32>) -> Vertex {
    return Vertex(m * v.pos, v.color);
}

kernel vertices(data: Vertex[], m: mat2<f32>, n: i32) {
    for i in parallel(n) {
        data[i].pos = transform(data[i], m).pos;
        data[i].color.rb = data[i].color.br;
    }
}
```

`struct` 支持括号块和缩进块。字段之间可用换行、逗号或分号分隔。按声明顺序传入各字段构造值。字段可以是标量、向量、矩阵或另一个结构体。禁止空结构体、重复字段、递归包含和数组字段。不同名称的结构体即使布局相同也不能互相赋值。

参数区和数组内的字段顺序相同，字段间无填充。上例 `Vertex` 占 24 字节。`data` 是地址字，`m` 占偏移 4 至 19，`n` 位于偏移 20。单独读写数组元素中的字段只会访问对应的字。`data[i].color.rb = data[i].color.br` 先读两个分量再交换。

### 3.6 运算与赋值速查

| 操作数 | 规则 |
|---|---|
| `i32` 与 `f32` | 混合算术和数值比较先把整数提升为 FP32。赋值、传参和返回值要求类型相符 |
| `bool` | 用于条件、逻辑运算以及两个布尔值的相等或不等比较。整数条件写成 `i != 0`，布尔值不能直接做加法 |
| 向量与标量、同维向量 | 算术逐分量计算，标量广播，按分量提升类型。`vec3(1,2,3) + 0.5` 产生 `vec3<f32>`。向量构造器本身要求分量类型一致 |
| 同阶浮点方阵与向量 | `m * v` 将 v 当列向量，`v * m` 将 v 当行向量，结果都是同维浮点向量 |
| 结构体 | 仅同一类型可以整体复制或传递。按字段运算。不同文件定义同名类型会在导入时冲突 |

## 4. 线程和循环

| 写法 | 哪些线程执行哪些下标 |
|---|---|
| `for i in parallel(n):` | 一轮，每个线程取自己的全局编号，跳过编号 ≥ n 的线程 |
| `for i in parallel(n, stride):` | 多轮，从全局编号开始，每轮加 stride，直到达到 n |
| `for p in parallel2d(width, height, stride):` | `p` 是只读的 `vec2<i32>`。`p.x` 取列号，`p.y` 取行号，坐标从 0 开始 |
| `for i in range(n):` | 每个参与线程依次遍历 0 到 n−1 |
| `for i in range(start, stop, step):` | 每个参与线程从 start 开始，步长为正，不含 stop。省略 step 时为 1 |
| `while 条件:` | 每次进入循环体前检查条件 |

`parallel(n)` 最多覆盖本次启动的线程数。数据更长时，用 `parallel(n, stride)`，并让主机传入 `stride = 启动的 warp 数 × WARP_SIZE`。步长过大会漏元素，过小会让多个线程写同一个位置。SM 当前没有读取本次启动总线程数的指令。参考 [fill.sg](sg/fill.sg)。

`for` 在进入时计算整数边界和步长，循环变量只读。常量步长 ≤ 0 会报错，运行时传入非正步长会跳过循环。`range` 可以按线程遍历不同长度的范围，例如 `range(thread_id())`，此时循环体内不能使用屏障或退出。`parallel` 的参数和 `while` 条件必须对全部线程一致。线程编号、数组读值和它们影响的变量按可能不一致处理。编译器对变量名做保守检查，会考虑循环中对外层变量的赋值。

`parallel2d` 在循环入口保存宽、高和线程数，三者都必须对所有线程一致。`stride` 应为实际线程总数，必须是 `WARP_SIZE` 的正整数倍。常量不合法时报 E005，运行时不合法则跳过循环。每个 warp 从 `warp_id()` 行开始，跨启动的 warp 数前进。lane 从 `lane_id()` 列开始，跨 `WARP_SIZE` 列前进。宽度无需对齐或为 2 的幂。循环中禁止屏障和退出。示例见 [weave.sg](sg/weave.sg)。

### 4.1 控制流限制

先看所在函数，再看从外到内的每一层。外层已经分歧时，内层条件即使一致也不能恢复屏障或退出权限。表中的“一致”指编译器能证明所有线程的取值相同。

| 所在位置 | `barrier()`、`sm_barrier()`、`exit` | `return 值` |
|---|---|---|
| `kernel` 最外层 | 可以 | 禁止 |
| 有返回值的 `fn` | 禁止 | 必须覆盖所有路径 |
| 无返回值的 `fn` | 禁止 | 禁止 |
| 一致的 `if` 分支 | 仅限内核 | 仅限有返回值的函数，遵循 §7.1 |
| 可能分歧的 `if` 分支 | 禁止 | 同上 |
| 一致的 `while` 或 `range` | 仅限内核 | 禁止 |
| 按线程变化的 `range` | 禁止 | 禁止 |
| `parallel` 或 `parallel2d` | 禁止，即使循环范围是常量 | 禁止 |

`exit` 或 `exit()` 终止当前 warp，退出前冲刷写缓冲。到达内核末尾会自动发出退出指令。不能用它让边界外的部分线程提前结束。把条件放在读写周围，保证所有参与 warp 按相同顺序到达屏障。

## 5. 表达式和分支

- 整数支持 `+ - * / %`，结果保留低 32 位，除法向零截断。浮点支持 `+ - * /`。乘法和加法分开舍入，需要单次舍入时用 `fma(a, b, c)`。
- 整数位运算有 `& | ^ ~ << >> >>>`。右移 `>>` 补符号位，`>>>` 补零，移位量取低 5 位。
- 条件使用 `== != < <= > >=`，用 `and`、`or`、`not` 组合，也可用 `&&`、`||`、`!`。比较结果是 `bool`，可以写 `var inside = x < width; if inside 『 ... 』`。在新语法中，位运算优先于比较，比较优先于 `not`，`!` 则是高优先级的一元运算。混用时建议加括号，如 `(i & 1) == 0`。
- `if` 和可选的 `else` 按线程分别执行。逻辑与、或从左到右短路，跳过右式的线程不会发出右式中的访存请求。

```sg
if i < n and data[i] != 0:
    value = data[i]
    if (i & 1) == 0:
        data[i] = (value & 255) | 128
    else:
        data[i] = value >>> 1
```

## 6. 数组和同步

| 写法 | 位置与用途 |
|---|---|
| 参数 `data: float[]` | 主机提供的全局缓冲区 |
| `framebuffer[i]` | 从硬件配置中的 `FB_BASE` 开始的整型像素数组。使用其他基址时显式传入数组参数 |
| `shared tile: float[SM_THREADS]` | 每个 SM 一份，同 SM 的 warp 可以交换数据 |
| `per_warp tmp: int[WARP_SIZE]` | 每个 warp 独占一份，按本 SM 内的槽号分区 |
| `global buf: int[256]` | 按声明顺序从 `DDR_BASE` 分配静态地址，`--global-base` 可改起点。主机需保留该地址范围 |

数组在内核最外层声明，长度必须是正整数常量表达式。每个标量占 4 字节，向量占 `4 × 分量数` 字节。静态数组的常量下标会检查范围，动态下标需自行保证有效。共享区总量按每个 SM 计算，`per_warp` 的容量乘 `WARPS_PER_SM`。

`barrier()` 等待整个内核，要求所有 warp 在同一个 SM。多 SM 各自独立时可用 `sm_barrier()`，只等待本 SM 的参与 warp。两者都要放在所有参与者能执行相同次数的位置。禁止把屏障或 `exit` 放在 `parallel` 或按线程分歧的分支里。声明 `shared` 时编译器要求至少有一个屏障，具体读写顺序仍由程序保证。

[relu_swap.sg](sg/relu_swap.sg) 演示了两次屏障。第一次保证所有线程写完本块后再读，第二次保证大家都读完才覆盖下一块。最后一块只反转有效元素，所有线程仍会到达两处屏障。

两个屏障都会挂起抵达的 warp，最后一个参与 warp 到达后才能继续。硬件要求满活跃掩码、空 SIMT 栈，并在屏障处冲刷写缓冲。默认配置下 `barrier()` 限制整个内核最多启动 4 个 warp。`sm_barrier()` 可让两个 SM 各自完成同步，不能保证另一 SM 的写入已经可见。详见 [ISA §2.4](../docs/ISA.md)。

例如每个线程写一个共享元素时，下面的屏障必须在分歧条件外，并且在第一次跨 warp 读取之前。若只在读完后放一个屏障，编译器的“至少一次”检查仍会通过，但另一个 warp 可能读到旧数据。

```sg
# 在一个完整 SM 上运行
kernel reverse(dst: i32[]) {
    shared tile: i32[SM_THREADS];
    var i = thread_id();
    tile[i] = i;
    barrier();
    dst[i] = tile[SM_THREADS - 1 - i];
}
```

[生命游戏](sg/life.sg)的每一代要读取整张旧网格。把状态分成两页，每帧完成后再交换地址，能让相邻像素落到不同 SM。运行 `./sg run life --frames 8 --ref life` 可验证。具体的[帧参数和内存布局](sg/README.md#帧参数与状态)由主机约定。

## 7. 常用函数

| 调用 | 返回值或效果 |
|---|---|
| `thread_id()` | 本次启动中的全局线程编号，从 0 开始 |
| `lane_id()`、`warp_id()` | warp 内编号、全局 warp 编号 |
| `float(i)`、`int(x)` | INT32 与 FP32 互转 |
| `ceildiv(a, b)` | 非负整数向上取整除法，要求 b > 0 且 a + b − 1 在无符号 32 位范围内 |
| `sqrt(x)`、`min(x, y)`、`max(x, y)` | FP32 开方、最小值、最大值 |
| `fma(a, b, c)` | FP32 融合乘加 |
| `warp_sum(x)`、`warp_max(x)` | 按 lane 顺序归约活跃线程的 FP32 值，再广播给参与者。默认初值为 +0、负无穷，可用第二个浮点参数指定初值 |
| `shuffle(x, lane)` | 读取指定 lane 的整数或浮点值 |
| `shuffle_down(x, delta)`、`shuffle_xor(x, mask)` | 读取编号为当前 lane 加 delta 或异或 mask 的值。交换源越界或未参与时取自己的值 |
| `barrier()`、`sm_barrier()` | 对应 `bar.sync`、`bar.sm` |

归约和交换仅在当前 warp 的活跃 lane 之间传递寄存器值。分歧时只有当前路径上的参与者有效，不会等待其他 warp 或替代共享内存屏障。掩码及初值见 [ISA §5.11](../docs/ISA.md#511-warp-归约与交换-r-型funct3010)。示例 [rms_norm.sg](sg/rms_norm.sg) 将每个 warp 的一行浮点数除以该行均方值加 epsilon 后的平方根。

### 7.1 自定义函数和模块

把这段程序保存在 `sw/sg/tint.sg`，运行 `make -C sim/simulator run-sg KERNEL=tint ARGS="--kernel clear --fb 32x32 --no-check --view"`。它借用 `clear` 的参数，把第 0 帧的绿色与白色混合。

```sg
import clear.sg;
import "lib/color.sg";

fn tint_color(pixel: i32, amount: f32) -> vec4<f32> {
    var c = unpack_argb8(pixel);
    return vec4(mix(c.rgb, vec3(1.0), amount), c.a);
}

kernel tint(n: i32, base: i32, stride: i32, frame: i32, speed: i32) {
    var pixel = clear_color(base, frame, speed);
    var color = pack_argb8(tint_color(pixel, 0.25));
    for i in parallel(n, stride) {
        framebuffer[i] = color;
    }
}
```

`fn` 的形参必须标注类型。标量、向量、矩阵和结构体形参只读，实参从左到右各求值一次。函数可使用局部变量、常量和 `framebuffer`。需要修改值形参时，先用 `var` 复制到局部变量。调用者的局部变量和数组形参不会自动进入函数作用域。

`fn put(dst: f32[], i: i32, x: f32) { dst[i] = x; }` 接收整个数组，如 `put(out, i, 1.0)`。数组形参引用原来的存储，可以读写元素，不能重新绑定。实参需是元素类型一致的数组名。内核数组参数、`global`、`shared`、`per_warp` 都保留原来的地址空间和已有长度检查。同步仍由调用者负责。

有返回值的函数用 `-> 类型` 标明结果，所有路径都必须返回同类型的值。可以在末尾写 `return`，也可以写两个分支都返回的 `if/else`，或在 `if` 中提前返回，最后再返回另一种结果。循环内不支持 `return`。省略返回类型的函数直接作为语句调用，如 `fn put(i: i32, pixel: i32) { framebuffer[i] = pixel; }`。屏障、`exit` 和内联汇编只能写在内核里。

导入路径相对于写下 `import` 的文件。同目录可用 `import clear.sg;`，子目录用引号。每个文件只加载一次，导入的常量、结构体和函数共享名字，重名或循环导入会报错。可以导入带 `kernel` 的文件，只有入口文件中的内核会启动。上例调用的是 [clear.sg](sg/clear.sg) 中的 `clear_color` 函数。导入只在文件顶层生效，不搜索其他目录，也不支持按名字选择或重命名。路径解析到同一文件时会去重。被导入内核里的数组和局部变量不可见，不会为其分配存储。库文件放到 `sw/sg/lib/`，方便 `make sg` 单独编译 `sw/sg/*.sg` 下的入口。

### 7.2 图形函数

| 来源 | 可用函数 |
|---|---|
| 编译器内置 | `dot(a,b)` 点积、`length(v)` 长度、`distance(a,b)` 距离、`normalize(v)` 归一化、`reflect(i,n)` 反射，均使用浮点向量。零向量归一化得到零，反射需要单位法线 |
| 编译器内置 | `mix(a,b,t)` 计算 `a + (b - a) * t`，浮点权重可以是标量或同维向量。`sqrt`、`min`、`max` 和 `fma` 也支持浮点向量 |
| [lib/math.sg](sg/lib/math.sg) | 浮点标量 `abs(x)`、`clamp(x,low,high)`、`step(edge,x)`、`smoothstep(low,high,x)`，平滑过渡要求 `low < high` |
| [lib/vector.sg](sg/lib/vector.sg) | `cross(a,b)` 求三维叉积，`perpendicular(v)` 返回二维垂直向量 |
| [lib/geometry.sg](sg/lib/geometry.sg) | `rotate(p,cs)` 用预先算好的 `(cos θ, sin θ)` 旋转二维坐标，`circle(p,center,radius)` 返回带一像素过渡的圆形遮罩 |
| [lib/color.sg](sg/lib/color.sg) | `rgb(r,g,b)` 返回不透明颜色，`rgba(r,g,b,a)` 指定透明度，`pack_argb8(c)`、`unpack_argb8(pixel)` 在 RGBA 向量和 ARGB8888 整数之间转换 |

`framebuffer[i]` 接收 32 位整数。`pack_argb8` 先将每个分量限制在 `[0,1]`，乘 255 后加 0.5 再向零取整，最后按 `0xAARRGGBB` 打包。比如 `pack_argb8(vec4(1.0, 0.0, 0.0, 1.0))` 得到 `0xffff0000`。格式见[图形手册](../docs/GFX.md)。

### 7.3 大矩阵函数

从 `sw/sg/` 下的内核导入 `import "lib/matrix.sg";`。`gemm`、`gemm_rows`、`gemm_strided` 计算矩阵乘积，`gemv` 计算矩阵与向量的乘积，`transpose_f32` 转置数组，`axpby` 做线性组合。布局、调用约定和性能测试见[矩阵库说明](sg/lib/README.md)。直接运行 `make -C sim/simulator bench-sg-matmul ARGS="--m 128 --n 128 --k 128 --compare"` 可以校验分块算法并比较周期。

## 8. 编译和汇编

```text
.sg → sg_parser.py + sg_module.py + sg_types.py → compiler.py + sg_vectors.py → .S → assembly.py → SGK1 .bin
```

编译器保留源码行注释。每次调用都在调用处展开函数体，因此不支持递归。向量计算展开成逐分量标量指令。局部变量在各自块内占用寄存器，表达式临时值用完即归还。只做整数常量折叠、选择立即数指令、直接写目标寄存器和省去多余复制。没有常量常驻策略、自动浮点融合、循环展开或指令调度。

汇编器展开 `li` 等伪指令，为可能发散的分支补齐 `ipdom`，再解析标签、编码、推导镜像标志并计算 CRC。它保留指令顺序。SG 编译器在展开后检查镜像总大小，包含 32 字节镜像头。硬件限制来自 [defines.vh](../hw/rtl/defines.vh)，默认每个线程 31 个可写通用寄存器、每 SM 16 KiB 共享内存、每个指令 bank 最多 4088 条指令。

### 8.1 旧代码迁移

仍可编译无参数括号、用 `end` 收尾的旧式内核。两个语法共用代码生成器。新文件建议直接使用缩进和参数签名。旧代码若依赖隐式乘加融合，需显式改用 `fma` 保持单次舍入。

| 旧写法 | 现在可以写 |
|---|---|
| `param base : int @const[0]` 和 `param n : int @const[4]` | `kernel abs(data: float[], n: int):` |
| `tid() + wid() * 8` | `thread_id()` |
| `ldx(base + i * 4)`、`stx(base + i * 4, x)` | `data[i]`、`data[i] = x` |
| `when i >= n goto done` | `for i in parallel(n):` 或 `if i < n:` |
| `__shared__ tile : float[32] shared`、`bar()` | `shared tile: float[SM_THREADS]`、`barrier()` |

旧式 `ass 指令` 可插入一行汇编。寄存器占用、控制流和同步由作者负责，插入的指令要能独立汇编。教学示例均可只用 SG 完成。

### 8.2 从 SG 查找汇编指令

| 源码 | 常见指令或生成方式 |
|---|---|
| `lane_id()`、`warp_id()`、`thread_id()` | `tmov` 读 tid，`wmov` 读 wid，`imad` 计算 wid × WARP_SIZE + tid |
| `if`、短路、`while` | `setp.*` 设置 p1，`br.simt` 按谓词分支，汇编器按需要插入 `ipdom` 指定收敛点 |
| `range`、`parallel` | 比较下标、跳过空区间。多轮时累加步长并回跳。`parallel` 用全局线程编号起步 |
| `parallel2d` | `wmov` 选起始行，`tmov` 选起始列，行列分别按 warp 数和 WARP_SIZE 递增 |
| 参数、全局数组、`framebuffer` | 参数从常量区用 `ld.g` 读取。全局元素地址按字节计算，用 `ld.g`、`st.g` 访问 |
| `shared`、`per_warp` | 都用 `ld.s`、`st.s`，后者加本 SM 内的 warp 分区偏移 |
| `barrier()`、`sm_barrier()`、`exit` | `bar.sync`、`bar.sm`、`exit` |
| `warp_sum`、`warp_max`、`shuffle` 系列 | `reduce.add.f32`、`reduce.max.f32`、`shfl.idx/down/xor` |

用 `python3 sw/compiler.py sw/sg/life.sg --stats --disasm` 对照源码、寄存器峰值和展开后的指令。局部变量占用的寄存器超出预算会报 E001，编译器不会自动把它们移到内存。优先缩小中间变量的作用域，拆开长表达式，或把临时结果放到显式数组。SG 没有 `print` 或 `assert`。可以把中间值写到数组，再用[模拟器](../sim/simulator/README.md)的 `--dump` 读回。

## 9. 诊断

编译错误以纯文本给出文件、行号和出错语句。语法错误可能没有 E 编号。先检查参数顺序、类型和缩进，再检查资源预算。

| 代码 | 含义 |
|---|---|
| E001 | 通用寄存器用尽，尝试缩小变量作用域 |
| E002 | 谓词溢出，保留。当前条件复用 p1 |
| E003 | 函数未知、参数个数有误或返回值未使用 |
| E004 | 类型不匹配、标量和数组混用、条件错误或改写循环变量 |
| E005 | `parallel` 参数或 `while` 条件依赖线程，或常量步长非法。检查 `parallel2d` 的 stride 是否为 WARP_SIZE 的正整数倍 |
| E006 | 分歧路径中执行屏障或退出，或在函数中使用屏障、退出或内联汇编。移到内核的一致路径 |
| E007 | 旧式跳转的目标不存在 |
| E008 | 重复定义或使用保留名称 |
| E009 | 未声明符号，或变量已离开作用域 |
| E010 | 地址、常量偏移、数组长度或下标非法 |
| E011 | 每 SM 共享内存不足 |
| E012 | 浮点取余不受支持 |
| E013 | 声明了跨 warp 共享数组却没有屏障 |
| E014 | 插入的汇编指令非法 |
| E015 | 展开后的 SGK1 镜像超过指令 bank 容量 |
| E016 | 导入文件缺失、路径不符合要求或出现循环导入 |
| E017 | 函数递归、返回路径缺失、返回位置有误或在内核里写了 `return` |

## 10. 命令行与验证

在仓库根目录执行

```bash
python3 sw/compiler.py sw/sg/abs.sg --stats
python3 sw/compiler.py sw/sg/sunset.sg --stats -o sw/build/sunset.S --depfile sw/build/sunset.d
python3 sw/compiler.py sw/sg/abs.sg -o sw/build/abs.S --image sw/build/abs.bin
python3 sw/compiler.py sw/sg/abs.sg --disasm
python3 sw/compiler.py sw/sg/*.sg --asm-dir sw/build --image-dir sw/build
python3 sw/assembly.py sw/build/abs.S --format image -o sw/build/rebuilt.bin
make -C sim/simulator sg
make -C sim/simulator run-sg KERNEL=abs
make -C sim/simulator check-sg
make -C sim/run-sim check-sg
```

`--no-comments` 去掉源码注释，`-q` 隐藏编译摘要。`--depfile` 为单个入口生成 Make 依赖，包含间接导入。通过 Python 调用 `compile_source(src, path=...)` 或 `compile_kernel(src, path=...)` 时传入源文件路径，以便定位相对导入。

`check-sg` 在两个后端校验内置内核、逐帧程序，以及向量、结构体、矩阵库、分量交换、布尔控制流和颜色函数的结果。模拟器还会检查归约、共享区分配、短路、末块和乘法周期。完整的 `make -C sim/simulator test` 包含手写内核逐字对照、旧式源文件诊断与指令数量检查。

## 附录 A 变更记录

| # | 版本 | 变更摘要 |
|---|---|---|
| 1 | v0.3 及以前 | 确定原有词法、类型、声明、控制流、内置函数和 E001 至 E014。 |
| 2 | v0.4 | 补充变更记录。 |
| 3 | v0.5 | 区分 SG 表达式和汇编指令能力，记录构建时地址与回归范围。 |
| 4 | v1.0 | 引入带类型的内核签名、缩进块、数组形参、变量推断与并行循环，接入共享配置、FP32、warp 操作和 SM 屏障。补充迁移说明和双后端验证。 |
| 5 | v2.0 | 增加括号块、`var` 初始化、`bool`、数值向量、函数、模块、图形库和落日示例。 |
| 6 | v2.1 | 增加小型矩阵、结构体、数组形参、向量转换、`parallel2d`、分块矩阵库和编织纹理示例。 |
| 7 | v2.2 | 补充帧内核约定、类型兼容、控制流限制、同步示例和指令映射。 |

# SG 着色语言手册

版本 1.0 · [入门和示例](sg/README.md) · [解析器](sg_parser.py) · [编译器](compiler.py) · [汇编器](assembly.py)

## 1. 第一个内核

```sg
kernel abs(data: float[], n: int):
    for i in parallel(n):
        x = data[i]
        if x < 0.0:
            data[i] = -x
```

在仓库根目录执行 `make -C sim/simulator run-sg KERNEL=abs`。主机准备 32 个 FP32 数，默认启动 32 个线程。每个线程检查一个元素，只把小于零的值翻转符号。结果由现有的 `abs` 校验器逐字检查。

一个文件写一个 `kernel`。所有线程从同一处开始，各有自己的局部变量。程序到达末尾会自动退出。写下 `data[i]` 即可读写第 i 个元素，参数装载、字节地址、寄存器、谓词和分支收敛点由工具链生成。

## 2. 源文件格式

- `#` 开始行注释。每行一条语句，圆括号和方括号内可以换行。
- `kernel`、`if`、`else`、`while` 和 `for` 的头部以冒号结束。用一致的缩进表示块，建议四个空格。
- 名字以英文字母或下划线开头，后接字母、数字或下划线。双下划线前缀留给编译器。名字区分大小写。
- 类型有 `int`（有符号 32 位）和 `float`（FP32）。十进制和十六进制整数可写作 `20`、`0xff`。浮点数可写作 `2.0`、`1e-5`、`2f`。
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

第一次赋值确定类型，后续赋值必须同类型。可以使用 `+=`、`-=`、`*=`、`/=`。块内首次定义的变量只在该块和它的内层可见。若要保留分支结果，先在外层定义变量。

```sg
color = dark
if x < 10:
    color = light
pixels[i] = color
```

整数和浮点数混合运算时，整数先转为 FP32。单独的赋值和函数形参要求类型匹配。用 `float(i)` 和 `int(x)` 显式转换。FP32 转整数向零截断，溢出时饱和。整数转 FP32 按最近偶数舍入。

## 4. 线程和循环

| 写法 | 哪些线程执行哪些下标 |
|---|---|
| `for i in parallel(n):` | 一轮，每个线程取自己的全局编号，跳过编号 ≥ n 的线程 |
| `for i in parallel(n, stride):` | 多轮，从全局编号开始，每轮加 stride，直到达到 n |
| `for i in range(n):` | 每个参与线程依次遍历 0 到 n−1 |
| `for i in range(start, stop, step):` | 每个参与线程从 start 开始，步长为正，不含 stop。省略 step 时为 1 |
| `while 条件:` | 每次进入循环体前检查条件 |

`parallel(n)` 最多覆盖本次启动的线程数。数据更长时，用 `parallel(n, stride)`，并让主机传入 `stride = 启动的 warp 数 × WARP_SIZE`。步长过大会漏元素，过小会让多个线程写同一个位置。SM 当前没有读取本次启动总线程数的指令。参考 [fill.sg](sg/fill.sg)。

`for` 在进入时计算整数边界和步长，循环变量只读。常量步长 ≤ 0 会报错，运行时传入非正步长会跳过循环。`range` 可以按线程遍历不同长度的范围，例如 `range(thread_id())`，此时循环体内不能使用屏障或退出。`parallel` 的参数和 `while` 条件必须对全部线程一致。线程编号、数组读值和它们影响的变量按可能不一致处理。编译器对变量名做保守检查，会考虑循环中对外层变量的赋值。

## 5. 表达式和分支

- 整数支持 `+ - * / %`，结果保留低 32 位，除法向零截断。浮点支持 `+ - * /`。乘法和加法分开舍入，需要单次舍入时用 `fma(a, b, c)`。
- 整数位运算有 `& | ^ ~ << >> >>>`。右移 `>>` 补符号位，`>>>` 补零，移位量取低 5 位。
- 条件使用 `== != < <= > >=`，用 `and`、`or`、`not` 组合，也可用 `&&`、`||`、`!`。比较结果只能用于条件。在新语法中，位运算优先于比较，比较优先于 `not`，`!` 则是高优先级的一元运算。混用时建议加括号，如 `(i & 1) == 0`。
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

数组在内核最外层声明，长度必须是正整数常量表达式。元素大小为 4 字节。静态数组的常量下标会检查范围，动态下标需自行保证有效。共享区总量按每个 SM 计算，`per_warp` 的容量乘 `WARPS_PER_SM`。

`barrier()` 等待整个内核，要求所有 warp 在同一个 SM。多 SM 各自独立时可用 `sm_barrier()`，只等待本 SM 的参与 warp。两者都要放在所有参与者能执行相同次数的位置。禁止把屏障或 `exit` 放在 `parallel` 或按线程分歧的分支里。声明 `shared` 时编译器要求至少有一个屏障，具体读写顺序仍由程序保证。

[relu_swap.sg](sg/relu_swap.sg) 演示了两次屏障。第一次保证所有线程写完本块后再读，第二次保证大家都读完才覆盖下一块。最后一块只反转有效元素，所有线程仍会到达两处屏障。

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

归约和交换的掩码及初值见 [ISA §5.11](../docs/ISA.md#511-warp-归约与交换-r-型funct3010)。示例 [rms_norm.sg](sg/rms_norm.sg) 将每个 warp 的一行浮点数除以该行均方值加 epsilon 后的平方根。

## 8. 编译和汇编

```text
.sg → sg_parser.py → compiler.py → .S → assembly.py → SGK1 .bin
```

编译器保留源码行注释。局部变量在各自块内占用寄存器，表达式临时值用完即归还。只做整数常量折叠、选择立即数指令、直接写目标寄存器和省去多余复制。没有常量常驻策略、自动浮点融合、循环展开或指令调度。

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

## 9. 诊断

编译错误给出文件、行号和出错语句。先检查参数顺序、类型和缩进，再检查资源预算。

| 代码 | 含义 |
|---|---|
| E001 | 通用寄存器用尽，尝试缩小变量作用域 |
| E002 | 谓词溢出，保留。当前条件复用 p1 |
| E003 | 函数未知、参数个数有误或返回值未使用 |
| E004 | 类型不匹配、标量和数组混用、条件错误或改写循环变量 |
| E005 | `parallel` 参数或 `while` 条件依赖线程，或循环常量步长非正 |
| E006 | 分歧路径中执行屏障或退出 |
| E007 | 旧式跳转的目标不存在 |
| E008 | 重复定义或使用保留名称 |
| E009 | 未声明符号，或变量已离开作用域 |
| E010 | 地址、常量偏移、数组长度或下标非法 |
| E011 | 每 SM 共享内存不足 |
| E012 | 浮点取余不受支持 |
| E013 | 声明了跨 warp 共享数组却没有屏障 |
| E014 | 插入的汇编指令非法 |
| E015 | 展开后的 SGK1 镜像超过指令 bank 容量 |

## 10. 命令行与验证

在仓库根目录执行

```bash
python3 sw/compiler.py sw/sg/abs.sg --stats
python3 sw/compiler.py sw/sg/abs.sg -o sw/build/abs.S --image sw/build/abs.bin
python3 sw/compiler.py sw/sg/abs.sg --disasm
python3 sw/compiler.py sw/sg/*.sg --asm-dir sw/build --image-dir sw/build
python3 sw/assembly.py sw/build/abs.S --format image -o sw/build/rebuilt.bin
make -C sim/simulator sg
make -C sim/simulator run-sg KERNEL=abs
make -C sim/simulator check-sg
make -C sim/run-sim check-sg
```

`--no-comments` 去掉源码注释，`-q` 隐藏编译摘要。`check-sg` 通过五个内置内核的主机参数与校验器对照编译结果。模拟器还会检查归约、共享区分配、短路和末块。完整的 `make -C sim/simulator test` 包含手写内核逐字对照、旧式源文件诊断与指令数量检查。

## 附录 A 变更记录

| # | 版本 | 变更摘要 |
|---|---|---|
| 1 | v0.3 及以前 | 确定原有词法、类型、声明、控制流、内置函数和 E001 至 E014。 |
| 2 | v0.4 | 补充变更记录。 |
| 3 | v0.5 | 区分 SG 表达式和汇编指令能力，记录构建时地址与回归范围。 |
| 4 | v1.0 | 引入带类型的内核签名、缩进块、数组形参、变量推断与并行循环，接入共享配置、FP32、warp 操作和 SM 屏障。补充迁移说明和双后端验证。 |

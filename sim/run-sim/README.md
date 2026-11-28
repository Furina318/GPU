# RTL 全系统仿真(`sim/run-sim/`)

这里把**整颗 GPU 的 RTL 连起来跑真实程序**:host 通过 AXI4-Lite 敲 CP 的 MMIO,
CP 从命令队列取命令、把内核镜像搬进指令 SRAM、启动 SM;两个 SM 执行
`sw/kernels/*.S` 里的内核,访存走共享内存 / 写合并缓冲 / 多主 AXI4 仲裁,
最终落到一块 DDR 模型上。

它是**软件参考模型**(`sim/simulator/`)之外的第二个实现:同一个 `.S` 内核在两
边跑,结果按位对比。参考模型用来验证算法与 ISA 语义,RTL 仿真用来验证硬件。

```
  host (C++ 测试台)
        │ AXI4-Lite
        ▼
      ┌────┐  mem_rd/mem_wr   ┌────────────────┐
      │ cp ├─────────────────►│ cp_mem_adapter │── AXI4 主口 0 ──┐
      └─┬──┘                  └────────────────┘                  │
        │ engine_cmd                                              │
        ├────────────────────►┌──────────────┐                    │
        │                     │    gfx2d     │── AXI4 64-bit ─────┼──► B
        │                     │FILL/BLIT/DRAW │                    │
        │                     └──────────────┘                    │
        │ launch / sm_done                                        │
        ▼                                                         │
   ┌──────────────┐   ┌──────────────┐                           │
   │  core (SM0)  │   │  core (SM1)  │                           │
   │ fetch/decode │   │ fetch/decode │                           │
   │ exu/lsu/regs │   │ exu/lsu/regs │                           │
   │ instr_mem    │   │ instr_mem    │                           │
   │ shared_mem   │   │ shared_mem   │                           │
   └──────┬───────┘   └──────┬───────┘                           │
          │ gmem 行读写       │ gmem 行读写                        │
   ┌──────▼───────┐   ┌──────▼───────┐                           │
   │  global_mem  │   │  global_mem  │                           │
   │    + WCB     │   │    + WCB     │                           │
   └──────┬───────┘   └──────┬───────┘                           │
          └── AXI4 主口 1/2 ──┴───────────────────────────────────┤
                                                                 ▼
                                                        ┌─────────────────┐
                                                        │    axi_arb      │
                                                        │ 3 主 → 1 个 AXI4│
                                                        └────────┬────────┘
                                                                 ▼ A
                                                        ┌─────────────────┐
                                                        │ axi_ram_dual    │
                                                        │ A:32b  B:64b DDR│
                                                        └─────────────────┘
```


## 快速开始

```bash
# 1) 编译测试台(Verilator 全量 C++ 编译;只有 RTL 变了才需要重来)
make -C sim/run-sim

# 2) 跑内核。运行只有一个入口: make run,参数写进 ARGS
make -C sim/run-sim run ARGS="--image clear --warps 8"
make -C sim/run-sim run ARGS="--image gouraud"
make -C sim/run-sim run ARGS="--image matmul --warps 8"
make -C sim/run-sim run ARGS="--image abs --warps 4"
make -C sim/run-sim run ARGS="--manifest sw/tests/gfx2d_ops/gfx2d_ops.kmeta"  # 2D 清单用例
make -C sim/run-sim run ARGS="--manifest sw/tests/hybrid_frame/hybrid_frame.kmeta"  # 2D + shader 混合帧
make -C sim/run-sim run ARGS="--scene gfx2d --frames 60"       # 2D 应用场景(纯 2D, 无内核)
make -C sim/run-sim run ARGS="--image clear --fst wave.fst"   # 存波形
make -C sim/run-sim run ARGS="--help"                         # 全部选项
```

`--image` 直接写**内核名**(`clear` / `gouraud` / `matmul` / `abs` / `anim`),测试台按
"当前目录 → `sim/simulator/build/` → 可执行文件旁的 `../simulator/build/`" 的顺序
去找 `<名字>.bin`,所以在仓库根目录、在 `sim/run-sim/`、在 `sim/simulator/` 里跑
都一样,不用 `cd`,也不用写 `build/clear.bin`。给相对/绝对路径也照样能用。

**为什么参数不直接跟在 `make run` 后面**:GNU make 会先解析自己的命令行选项,
`--image` 会被它当成非法选项直接报 `unrecognized option '--image'`,所以统一走
`ARGS="..."`。

`--image` 和 `--kernel` 会互相推断,所以少写一个也行:

```bash
make run ARGS="--kernel matmul"                 # = --image matmul --kernel matmul
make run ARGS="--image anim"                    # 内核预设自动取 anim
make run ARGS="--image clear --view --frames 8" # clear 也能开 SDL 窗口
```

两个都给、但指向的不是同一个程序时,测试台会提示一句:预设里的常量区布局与期望
值是按内核写死的,拿 `anim` 的镜像跑 `clear` 的预设只会得到看起来像硬件故障的错。

想少打点字就用别名(它们只是替你写好了 `ARGS`):

```bash
make clear                     # 清屏内核, 校验帧缓冲像素
make gouraud                   # 顶点仿射变换, 逐顶点逐位校验
make matmul                    # 32×32×32 GEMM, 逐元素逐位校验
make abs                       # 逐 lane 取绝对值, 检查真实发散路径
make anim                      # anim 逐帧动画, 4 帧逐像素对拍(无窗口)
make demo                      # anim + SDL 窗口连续显示(关窗 / ESC 结束)
make demo-headless FRAMES=60   # 同 demo 但不开窗口
make check                     # clear / gouraud / abs / anim / matmul + 2D 清单用例
make check-cli                 # 逐个选项跑真实二进制(CLI 矩阵,与模拟器共用同一份用例)
```

`make demo` 每帧都是真的在 RTL 上跑一遍内核:host 写一帧参数(PARAMS)、LAUNCH、
等信号量、把帧缓冲读回推进 SDL 纹理。RTL 仿真约 2 万拍/秒,一帧 32×32 约 1.8 万
拍(≈1 秒)、64×64 约 6.5 万拍(≈3 秒),所以演示的是"逐帧推进"而不是实时动画;
想更快就缩小画布(`make demo W=16 H=16 SCALE=16`)。

### 显示、校验、波形

三种显示方式可以任选(互不冲突,也可以同时开):

| 选项 | 作用 | 说明 |
|---|---|---|
| `--view` | SDL2 窗口 | 需要 `libsdl2-dev`;启动时会打印 `SDL: video=… renderer=… 窗口 WxH` |
| `--ascii` | 终端 ANSI 真彩色 | 逐帧打印,不需要图形环境 |
| `--ppm-dir DIR` | 每帧写 `DIR/frame_0000.ppm` | 之后可以 `ffmpeg -i frame_%04d.ppm out.mp4` |

"画面"默认取 `--fb-base` 开始的 `w*h` 个 32 位字,每个字当一个 ARGB 像素看。`clear` /
`anim` 写的正是帧缓冲;`gouraud` / `matmul` 不碰帧缓冲,所以它们的默认画面指向自己的
输出区(`0x1000_1000` 的 32×6 个顶点字、`0x1000_2000` 的 32×32 个矩阵字)—— 想换就显式
给 `--fb-base` / `--w` / `--h`。

`clear` 是 memset:`N` 是**总像素数**、`stride` 是并行度(每 lane 隔 `stride` 个写一个),
所以 `--w/--h` 给多大它就填多大(`make run ARGS="--kernel clear --w 64 --h 64 --view"` 是
整幅 64×64 一个颜色)。`gouraud`/`matmul` 的输出大小是内核写死的,给 `--w/--h` 只会多展示
没被写过的内存。

`--frames N` 决定跑多少帧(默认:`--view` 时 `0` = 一直跑到关窗,否则 1 帧);
`--fps N` 只对"仿真跑得比人眼快"的情况限速。

校验可以关掉(`--no-check`),用来单独看性能或看画面:默认每个内核都会与参考
模型对拍(clear 逐像素、gouraud 逐顶点、matmul 逐元素、abs 逐 lane、anim 逐帧逐像素)。

波形用 `--fst FILE`(单位是拍,文件按需截断):

```bash
make run ARGS="--image clear --fst wave.fst --max-cycles 200000"
gtkwave wave.fst        # 或者 surge / verilator 自带的工具
```

波形是**逐拍全信号**的,越跑越大:只跑一个小内核(`clear --warps 1` 约 1300 拍)
或者用 `--max-cycles` 截断,取一段有代表性的窗口就够了。

波形功能在编译期决定,`make` 时用 `TRACE=` 切换:

| `TRACE=` | 效果 |
|---|---|
| `fst`(默认) | 支持 `--fst FILE`,FST 压缩、文件小、GtkWave/Surge 都能读 |
| `vcd` | 支持 `--vcd FILE`(纯文本,文件大得多) |
| `off` | 不编波形支持,编译与仿真都最快 |

FST 需要 lz4 的开发包(`liblz4-dev`,提供 `<lz4.h>` 与 `liblz4.so`)。没装时 `make`
会自动退回 VCD 并打印一行提示,不会编译失败。

### 别名的参数

别名支持的变量都不写就用默认值;要传别的参数就直接用 `make run ARGS="..."`。

| 变量 | 默认值 | 作用 |
|---|---|---|
| `WARPS` | 4 | 启动几个 warp(1–8,见下) |
| `W` / `H` | 32 / 32 | anim 画布尺寸(必须是边长 2 的幂的方形) |
| `BOX` | 6 | anim 菱形块边长 |
| `SCALE` | 8 | SDL 窗口缩放倍数 |
| `FPS` | 30 | 限速 |
| `FRAMES` | 空 | 跑多少帧(`make anim` 默认 4,`demo-headless` 默认 60) |
| `ARGS` | 空 | 追加到别名后面的参数(例如 `ARGS="--no-verify --ascii"`) |

例:`make demo W=64 H=64 BOX=10 SCALE=6 FPS=30`、`make anim WARPS=1 FRAMES=20`、
`make clear WARPS=8 ARGS="--ascii"`。

`make lint` 只做 Verilator 静态检查(`--lint-only -Wall`,约 25 s,不生成 C++、
不写 `build/`),改完 RTL 先跑它比全量重编快得多。当前 `gpu_system` 全层次
**零 warning 零 error**。

### warp 数:1–8 都支持

一颗芯片有 **2 SM × 4 warp = 8 个 warp**(`WARP_SIZE=8` lane,所以 64 个 lane)。
`--warps N` 是**全系统**的 warp 数(CMDS §4.2 的放置规则):

- `N ≤ 4`:只启动 SM0,`wid` 0..N−1;
- `N ≥ 5`:SM0 拿 `wid` 0..3、SM1 拿 4..7,每个 SM 都是 4 个 warp;
- `wmov` 给出的是**全局** `wid`(SM1 的基址是 4),所以 `idx = tid + wid*8` 这类
  写法在跨 SM 时仍然连续、不重不漏;
- 带 `bar.sync` / 跨 warp 共享内存的内核只能单 SM 跑(`num_warps ≤ 4`,CMDS §4.1
  第 7 条)—— 两个 SM 之间没有屏障设施。

内核的分工是 `idx = tid + wid*8`,也就是**只有前 `warps*8` 个元素会有人算**。所以
`--warps 1` 时 gouraud 只处理前 8 个顶点、matmul 只算前 8 行 —— 这不是硬件错误,
而是驱动契约(内核头注释写着"N ≤ num_warps*8")。测试台就按这个契约**自动缩放
工作量**:gouraud 的顶点数、matmul 校验的行数、clear 的像素数都取
`min(内核上限, warps*8)`,于是 `--warps 1/2/3` 也能通过校验(以前是拿满额的
期望值去比,于是报"顶点不符")。

镜像(`sim/simulator/build/*.bin`)由 `sw/` 的汇编器生成:

```bash
make -C sim/run-sim images     # = make -C sim/simulator images
```

## 测试台参数

`build/run_sim` 也可以直接在 `sim/simulator/` 下跑(镜像路径相对它),全部选项见
`--help`。常用的:

| 参数 | 含义 |
|---|---|
| `--image NAME` | 内核名(`clear`/`gouraud`/`matmul`/`abs`/`anim`,自动找 `sim/simulator/build/<NAME>.bin`)或镜像路径(默认 `clear`) |
| `--manifest FILE` | 跑 `.kmeta` 清单用例(纯命令测试:2D/3D 引擎、错误路径),不读内核镜像 |
| `--json FILE` | 清单模式输出机器可读报告(`commands/cycles/checks/failed/ok/exit_code`);非清单模式给 `--json` 是用法错误 |
| `--update-golden` | 清单模式把读回结果写回 `check` 行的黄金文件(重新生成基线) |
| `--kernel NAME` | `clear` / `gouraud` / `matmul` / `abs` / `anim` 的预设输入与校验;省略时按镜像名推断,推断不出来就只跑不校验 |
| `--warps N` | 全系统 warp 数(1–8;>4 时 SM0 跑 `wid` 0..3、SM1 跑 4..7) |
| `--w N` / `--h N` | 画面尺寸(anim 默认 32×32;clear 默认 `warps*8` × 1,给多大就填多大;gouraud 6×顶点数、matmul 32×32) |
| `--box N` | anim 菱形块边长(默认 6) |
| `--frames N` | 跑多少帧;`0` = 一直跑到关窗(`--view` 时的默认值) |
| `--fps N` | 限速(默认 30;`0` = 不限速) |
| `--ascii-cols N` / `--ascii-rows N` | 终端显示时的降采样尺寸(`--view/--ascii/--ppm-dir` 见上表) |
| `--scale N` | SDL 窗口放大倍数(默认 6;画面很扁时自动放大到至少 64 像素高、宽度不超过 1024) |
| `--vsync` | 让 SDL 跟显示器刷新同步(默认不跟,由 `--fps` 限速) |
| `--check` / `--no-check` | 开关参考模型校验(默认开;旧名 `--verify`/`--no-verify` 仍可用并提示) |
| `--fst FILE` / `--vcd FILE` | 导出波形(见上) |
| `--max-cycles N` | 单条命令的超时拍数(默认 5 000 000;旧名 `--cycles`) |
| `--fb-base ADDR` | 显示/读回用的缓冲基址(默认 `0x1000_0000`) |
| `--dump A,L[,FILE]` | 从地址 `A` 导出 `L` 个 32 位字;不给 FILE 打到 stdout,给了就按 4 字节裸写(可重复) |
| `--fb-out FILE` | 把读回的帧缓冲写成 PPM(尺寸取 `--w/--h` 或 `--fb WxH`) |
| `--quiet` | 只留错误输出(脚本/回归用) |
| `--param OFF=VAL` | 按字节偏移覆盖常量区(可重复);`--params a,b,c,...` 是旧的字下标写法,会自动换算并提示。浮点参数必须给**位模式十六进制**(`strtoul(...,0)` 会把 `1.5` 读成 1) |
| `--trace-rtl` | 逐拍打印 CP 状态迁移与 SM 内部状态(旧名 `--trace`;波形请看 `--fst`) |

## 跑一个内核时到底发生了什么

1. 测试台把镜像逐字写进 DDR 的 `0x0200_1000`(`KERNEL_IMG_BASE`),并从镜像头
   取 `entry` 与 `flags`。
2. 一次性铺好命令流:`LOAD_KERNEL → PARAMS → LAUNCH → WAIT`,每条命令按
   **64B 边界**补齐(见下),然后写 `CMD_TAIL` 与 `DOORBELL`。
3. CP 校验镜像 CRC、把代码搬进 SM 的指令 SRAM、把 `PARAMS` 写进常量区,再启动 SM。
4. SM 跑内核,`bar.sync` 触发写合并缓冲冲刷,`exit` 汇总成 `SM_DONE`;
   CP 置信号量,`WAIT` 命令满足后置 `LAUNCH_DONE` 中断。
5. 测试台回到 IDLE 后读回结果并校验。

**两个容易踩的契约**(都写在 `docs/CMDS.md`):

- 命令必须补齐到 64B 边界,而且**补齐物必须是一条 NOP**,不能是一串 0 ——
  `len=0` 的命令会被 CP 判成 `CMD_ERROR`。
- `LAUNCH` 的 `flags` 必须与镜像头 word3 一致,否则 CP 按 `CMDS.md` §5 判
  `CMD_ERROR`。

**逐帧 demo 的环管理**:每帧开始前测试台把 `CMD_HEAD`/`CMD_TAIL` 都写回队列基址
(`CMDS.md` §7 允许 host 直写 `CMD_HEAD`),再写这一帧的三条命令。不这么做的话,
环绕满一圈后 CP 会先把基址残留的旧命令再读一遍(相当于重放整段历史),而测试台
同时在同一个位置写新帧 —— 命令与参数就错配了,表现为内核跑到一半卡死。

## 与参考模型的对拍

| 内核 | 参考模型 | RTL 全系统(`--warps 4`) |
|---|---|---|
| `clear.S` | `make test` → `clear` | 1862 拍,行请求 50,32 个像素逐位一致(第 0 帧 `0xFF00FF00`,之后逐帧变色;`--frames 60 --view` 可看动画) |
| `gouraud.S` | `make test` → `gouraud` | 5706 拍,行请求 337,32 个顶点逐位一致 |
| `matmul.S` | `make test` → `matmul` | 115480 拍,行请求 1893,1024 个元素逐位一致 |
| `abs.S` | `make test` → `abs` | 1044 拍,行请求 33,32 个 FP32 元素逐 lane 条件一致(含 -0.0/NaN) |
| `anim.S` | `make anim` | 每帧约 14855 拍(32×32),逐帧逐像素一致 |
| `gfx2d_ops`(清单) | `make check` 的清单项 | 13 条命令,3072 字帧缓冲与黄金图逐位一致;7168 拍 |
| `hybrid_frame`(清单) | `make check` 的清单项 | 7 条命令 + 1 次内核,2D 异步底 + shader 着色带 + 2D 精灵,9100 拍 |
| `--scene gfx2d` | `sw/demo/gfx2d.cpp` 同源的 `gfx2d_scene::Ref` | 64×48,每帧约 33 条 2D 命令,约 10173 拍/帧,逐帧逐像素一致(60 帧) |

(上面的周期数是 4 warp、带 CP 命令缓存 `hw/rtl/cache/cmd_cache.sv` 的实测值;
命令环的 64B 行在缓存里,取指不再每条命令都等一次行读。)

`gouraud`/`matmul` 的期望值在测试台里用 `std::fma` 重算一遍(单次舍入,与内核的
`fma.f32` 同语义),按位比较;`clear` 直接比较像素颜色;`anim` 按 `anim.S` 的公式
重算整幅画面。

`--warps` 只改"谁来算":`warps 8` 时 clear 1394 拍、gouraud 6280 拍(`matmul` 有
共享内存/屏障,按 `CMDS.md` §4.1 只能 ≤4 warp,给 8 会被 CP 判 `LAUNCH_REJECT`)。

### 混合帧清单(`sw/tests/hybrid_frame/`)

`schema 2` 的清单除了 2D 命令,还能写 `image`/`param`/`launch` 来描述内核调用,并**按文件
顺序**执行:`sw/tests/hybrid_frame/hybrid_frame.kmeta` 先用 `FILL` 铺底、再加载 `clear.bin`
把顶部 12 行染成随时间变化的颜色、最后用 `BLIT` 把精灵盖上去,一次 `check` 校验整帧。
它同时验证三件事:①清单 v2 的 `image/param/launch` 语义;②2D 命令与内核命令在**同一条
CP 命令流**里提交；2D 可异步执行，与后续内核命令重叠，下一条 2D/WAIT/FENCE 等完成;③同一份清单在 simu 与 RTL 上产出
同一张黄金图。RTL 上 9100 拍:底部 36 行 2D `FILL` 异步执行,与 `LOAD_KERNEL`/顶部 12 行 shader 重叠,最后 `BLIT` + `FLUSH`;相比最初同步全屏 FILL 版本 14112 拍约 -35.5%，相比 Stage1 32-bit 的 12922 拍约 -29.6%，相比上一版 9422 拍约 -3.4%。

### 2D 引擎清单用例(`sw/tests/gfx2d_ops/`)

`--manifest` 让 RTL 和 C++ 模拟器跑**同一份**测试描述:清单里的 `setreg/fill/blit/flush`
由 `sw/frontend/manifest.h` 解析成 2D 命令,`mem` 行把 `sprite.bin` 铺进全局内存,
`check` 行在读回后与 `gfx2d_ops.golden` 逐字比较(native 64×48 帧缓冲,3072 字)。
用例覆盖 `SET_REG`(尺寸/stride/格式)、整屏 `FILL`、带 COLKEY + FLIP_X/FLIP_Y 的两次
`BLIT`、scissor 下的裁剪 `FILL` 和 `FLUSH`;退出码、`--json` 报告与 `--update-golden`
在两个后端上完全一致。黄金图由模拟器生成并随仓库提交:`--update-golden` 只在故意改
用例时使用,改完要重新跑 `make -C sim/simulator check` 与 `make -C sim/run-sim check`。

### 2D 应用场景(`--scene gfx2d`)

同一个精灵动画在三个地方跑,几何、命令序列、参考模型只写一份,在
`sw/demo/gfx2d_scene.h`:`sw/demo/gfx2d.cpp`(C++ 全系统模拟器)、本测试台的
`--scene gfx2d`(RTL 上真实跑 2D 引擎)、以及 `gfx2d_scene::Ref`(逐像素参考模型)。
场景每帧是一条完整命令流:`SET_REG`(首帧写画布/stride/格式)、关 scissor、整屏 `FILL`
底色、横幅 `FILL`、开 scissor、两个 `BLIT`(COLKEY;一个带 FLIP_X/FLIP_Y)、最后
`FLUSH` 打信号量。60 帧在 RTL 上约 61.0 万拍(10173 拍/帧),逐帧与参考模型逐像素一致。

```bash
make -C sim/run-sim run ARGS="--scene gfx2d --frames 60"        # 逐帧校验
make -C sim/run-sim scene2d ARGS="--debug"                      # 带显示/单步的调试入口
make -C sim/run-sim run ARGS="--scene gfx2d --frames 3 --json r.json"
```

`--scene` 与 `--image`/`--kernel` 互斥;清单、内核镜像、场景三条路径共用同一套 CLI、
退出码和 `--json` 字段。场景模式没有镜像,所以不需要 `make images`。

**已知 RTL 问题(与本会话无关,已报给 RTL 侧)**:2D `BLIT` 在"目标起点 `x` 是 8 的倍数、
且宽度 16"时会丢每 8 像素组的第 2、5 个像素;宽度 8 或起点不对齐时不丢。最小复现在
工作区 `temp/rtl_repro/`(未入库)。场景因此把精灵 `x` 取奇数规避;bug 修好后把
`gfx2d_scene.h` 里的 `| 1` 去掉即可。

## 选项回归(CLI 矩阵)

`make check-cli` 用 `sw/frontend/tests/cli_matrix.py` 把 `--help` 里的每个选项都在**真实 RTL 二进制**上跑
一遍:退出码、输出文本、产物(PPM/dump/JSON/波形)逐项断言;清单用例的相对路径、坏黄金图、
超时映射(`--max-cycles` 不够 ⇒ exit 1 且报 TIMEOUT)、`--json` 无清单等错误路径也在其中。
同一份脚本用 `--backend simu` 跑参考模型,两边的用例集合只差后端专属项。

```bash
make check-cli
# 等价于:
python3 $(ROOT)/sw/frontend/tests/cli_matrix.py --bin build/run_sim --backend rtl
python3 sw/frontend/tests/cli_matrix.py --bin ... --backend rtl --only dump   # 只跑名字含 dump 的
```

## 目录

```
sim/run-sim/
├── Makefile            # Verilator 编译 + make run 入口(其余目标都是它的别名)
├── tb_main.cpp         # C++ 测试台: host 侧 MMIO 驱动、命令编码、显示、校验、波形
└── rtl/gpu_system.sv   # 系统顶层: CP + 2×core + gfx2d + 2×global_mem + axi_arb + DDR 模型
```

`gpu_system.sv` 里的 `loc_addr()` 把架构地址折叠到 `axi_ram_model` 的连续存储上
(它只有一块双口内存,不是真的分段地址空间);这只是仿真便利,不影响 RTL 行为。

## 还没接的部件

2D 引擎的**最小 RTL** 已接入(`hw/rtl/gfx2d/`，`SET_REG`/`FILL`/`BLIT`/`DRAW`/`FLUSH`，独立 64-bit AXI 通道、读/写各一套)；CP→2D 真实 FILL/BLIT/DRAW 由 `tb/tests/gfx2d/test_soc_2d.py` 的 `soc_2d` smoke 覆盖；
矩阵引擎与 3D 引擎尚未有独立 RTL，系统顶层只把它们的**状态**接 0；CP 的 engine 命令口目前接 2D，非 2D 的 engine opcode 会由 2D 收完 payload 后报 `BAD_PARAM`。2D 的 FILL/BLIT/DRAW 均已在 RTL 中执行（DRAW 为 s32.16 光栅化，FILL/BLIT/DRAW 支持目标读 + 混合 0/1/2）；矩阵/3D 仍只能在参考模型上跑。

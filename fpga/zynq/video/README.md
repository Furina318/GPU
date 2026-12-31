# 领航者 7020 上运行自己的图形内核

要在外接屏幕显示 TinyGPT 输入与逐 token 续写，请使用 [HDMI 图形续写](../ps/README.md#hdmi-图形续写)。

## 直接运行

使用 JTAG 启动的专用测试板。下载会复位 ARM 和 FPGA 并占用 DDR，断电后需要重新下载。请连接 JTAG、P5 选择 PS 的 USB UART 和板载 HDMI。显示器单独供电，选择对应 HDMI 输入。板卡的 USB_SLAVE 接 PS USB 2.0，HDMI 差分对接 PL，见[领航者 FPGA 开发指南第三章](https://www.openedv.com/forum.php?action=printable&mod=viewthread&tid=331198)。串口消失时见 [CH340 排障](../ps/README.md#usb-串口排障)。

已有构建产物时在仓库根目录执行。以下命令使用本机下载器 `C305B665ABCD` 和 `/dev/ttyUSB0`，可用 `--cable`、`--port` 更换。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
python3 fpga/zynq/ps/run_kernel.py sw/kernels/clear.S --hdmi --frames 180
```

第一次开始会重新配置板卡，锁定信号后应看到颜色变化，最后停在最后一帧。刚复位时若显示器锁定得足够快，还能看到内置彩条。看到 `PASS clear` 表示 ARM 读回的每帧 76,800 个像素均符合公式。请另外观察屏幕确认实际视频输出。

保持上电，等待上一条命令完成，之后用 `--reuse` 保留比特流和 ARM 程序，只通过串口传新内核。下列示例依次画纯蓝色、双色编织纹理和连续水波纹。

```bash
python3 fpga/zynq/ps/run_kernel.py sw/sg/fill.sg --reuse --params 76800 0xff1e90ff 32 --frames 1
python3 fpga/zynq/ps/run_kernel.py sw/sg/weave.sg --reuse --params 320 240 32 0xff147fe4 0xffff902a 0xff102038 --frames 1
python3 fpga/zynq/ps/run_kernel.py sw/sg/ripple.sg --reuse --params 320 240 32 0 --frame-word 3
```

断电、复位、切换 TinyGPT 程序或串口中途断开后，再用 `--hdmi` 建立新会话。每次执行会新建 `fpga/build/navigator7020/kernel-*/`，内含镜像、计划和日志。请勿同时运行多个串口程序。

| 选项 | 用途 |
|---|---|
| `--hdmi` | 下载带显示的比特流和 `kernel.elf` |
| `--reuse` | 不用 JTAG，复用上次图形会话，沿用该会话的显示能力 |
| `--frames N` 或 `--frame N` | 运行 1 到 4096 帧。省略时持续运行，按 Ctrl+C 在帧边界停止。停止后屏幕保留最后一帧 |
| `--rtl` | 只在 Verilator 运行同一个计划，不接触板卡 |
| 以上三个都不加 | 下载原版无显示比特流，在实板计算并通过串口报告结果 |
| `--verify` | 上板前先做一次同计划 RTL 仿真，随后逐帧核对像素统计和校验值。长动画会等待很久，推荐先试一帧 |
| `--dump` | 回读最后一帧，校验后保存 RGB `frame.ppm`。连续模式收到 Ctrl+C 后额外绘制并回读一帧。复杂纹理在 115200 波特率下可能需要几分钟 |

连续模式需要新版 `kernel-pack` 和 `kernel.elf`。从旧版升级时重新构建这两项，首次用 `--hdmi` 载入，已有 HDMI 比特流可沿用。ARM 只加载一次内核，逐帧重放参数和启动命令。每帧结束后 PC 通过串口回复继续或停止，请保持终端和串口连接。使用 Ctrl+C 后等到执行结束再运行下一条命令。强行关闭进程或拔掉串口后用 `--hdmi` 重载。

## 如何确定参数

先看 [ripple.sg](../../../sw/sg/ripple.sg) 的入口 `kernel ripple(width: i32, height: i32, stride: i32, frame: i32)`。按声明顺序把四个 32 位字传给 `--params`（也可写成 `--param`）。

| 字下标 | 常量区字节偏移 | 参数 | 示例值 | 依据 |
|---|---|---|---|---|
| 0 | 0 | width | 320 | 帧缓冲每行像素数，HDMI 扫描电路负责放大 |
| 1 | 4 | height | 240 | 帧缓冲行数 |
| 2 | 8 | stride | 32 | `parallel2d` 的线程步长，默认 4 个 warp × 8 条 lane。改用 `--warps 2` 时填 16 |
| 3 | 12 | frame | 0 | 波纹的起始帧，可自行选择 |

`--frame-word 3` 指定第 4 个字每次绘制后加 1，按 32 位回绕。传入的参数依次为 `320 240 32 0`、`320 240 32 1`、`320 240 32 2`。内核用 `(radius - frame) & 31` 计算波纹相位，因此每 32 帧重复。省略 `--frame-word` 时自定义参数保持不变，重复绘制同一幅图。帧数和帧率都不由这个下标控制。

可用两组 warp 画三帧，观察传入的帧参数 31、32、33 分别对应相位 31、0、1。串口每次运行都从序号 0 开始计数。

```bash
python3 fpga/zynq/ps/run_kernel.py sw/sg/ripple.sg --reuse --warps 2 --params 320 240 16 31 --frame-word 3 --frames 3
```

其他内核要看各自的声明。[fill.sg](../../../sw/sg/fill.sg) 接收像素总数、颜色和步长。[weave.sg](../../../sw/sg/weave.sg) 的最后一个参数是 `Palette`，按字段顺序展开为三个颜色字。编译 `.sg` 后也可打开脚本打印的本轮目录中的 `kernel.S`，查看参数加载指令的名称和字节偏移。汇编内核看常量区读取偏移，例如 [clear.S](../../../sw/kernels/clear.S) 的偏移 12 对应字下标 3。对裸 `.bin` 要查生成它的源码或调用约定。

## 黑屏时先区分供电、信号和绘制

1. 显示器没有开机标志，按键也调不出菜单时，首先用屏幕配套电源接到显示器供电口，检查开关和电源指示。HDMI 信号线不能替代便携屏的独立供电。保持屏幕供电，单独拔下 HDMI 检查能否唤出菜单或无信号提示。部分屏会自动休眠。需要时用已知正常的电脑 HDMI 输出交叉验证。
2. 屏幕有电时选 HDMI 输入。在仓库根目录执行只读检测，不需要停止 GPU 或串口程序。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
xsdb fpga/zynq/video/probe.tcl C305B665ABCD 3
```

脚本按 XC7Z020 CLG400 的 BSDL 定义从 JTAG SAMPLE 读取 HPD、DDC 和 TMDS 引脚。每轮采 12 次。`HPD=0/12` 表示 L19 没采到显示端就绪的高电平，优先交叉检查供电、信号源、连接线和显示器。HPD 高只说明检测到连接，采样变化也不能证明显示器已锁定时序。检测结果不能用来测量高速差分信号的质量或频率。

3. 如果菜单可见但 GPU 画面仍黑，可单独测试板上的 640×480p60 彩条。下面的命令会重置板卡并重载 HDMI 比特流，不运行任何 GPU 内核，保持 ARM 停止。彩条由 PL 自行产生。仅用于这块专用 JTAG 测试板。

```bash
(cd fpga/build/navigator7020 && xsdb ../../zynq/boot.tcl C305B665ABCD bars)
```

测试后用 `--hdmi` 重新建立运行环境。彩条期间、断电后或使用原版无显示比特流时，`--reuse` 不能开启 HDMI。若只有彩条可见，检查 GPU 写入的地址、端口和字节使能。

## 在板上运行 anim.S

从仓库根目录运行 [anim_hdmi.S](anim_hdmi.S) 可在 320×240 帧缓冲中绘制移动斜条纹和沿对角线移动的色块。首次启动或复位后执行

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
python3 fpga/zynq/ps/run_kernel.py fpga/zynq/video/anim_hdmi.S \
    --hdmi --params 76800 32 0x10000000 0 320 240 40 \
    0xff142044 0xff2878ba 0xffffce40 --frame-word 3
```

已有 HDMI 图形会话时把 `--hdmi` 换为 `--reuse`。按 Ctrl+C 停止，或加 `--frames 5` 只运行五帧。参数依次为像素数、线程步长、帧缓冲基址、起始帧号、宽、高、色块大小、两种背景色和色块颜色。颜色使用 ARGB8888。第四个字是帧号，因此指定 `--frame-word 3`。调色板在这条命令中保持固定。

仓库的[原版 anim.S](../../../sw/kernels/anim.S) 使用方形画布，边长为 2 的幂。下面的原版示例将第 5、6 个字设为 255 和 8，分别表示宽度掩码和右移位数。它按 256×256 连续写入前 65,536 个像素。HDMI 固定按每行 320 个像素扫描，因此会错行，末尾还会保留旧画面。用此命令可单独检查原版的执行状态。

```bash
python3 fpga/zynq/ps/run_kernel.py sw/kernels/anim.S \
    --reuse --params 65536 32 0x10000000 0 255 8 40 \
    0xff142044 0xff2878ba 0xffffce40 --frame-word 3 --frames 3
```

## 改写内核

把 [fill.sg](../../../sw/sg/fill.sg) 复制为自己的文件，例如 `/tmp/my_fill.sg`。入口名可自定义。下面的内核按像素编号每 16 像素切换颜色。

```text
kernel my_fill(n: i32, color: i32, stride: i32) {
    for i in parallel(n, stride) {
        framebuffer[i] = color ^ ((i & 16) << 19);
    }
}
```

```bash
python3 fpga/zynq/ps/run_kernel.py /tmp/my_fill.sg --reuse --params 76800 0xff2060ff 32 --frames 1
```

- 支持 `.sg`、`.S` 和已带 SGK1 头的 `.bin`。自行编写时只运行可信内核，裸机没有进程隔离。
- `--params` 按内核签名给出 32 位常量字，可用十进制或十六进制。这里只提供常量传递，不会为指针参数自动分配和初始化输入数组。浮点常量传位模式。默认四个 warp，每个八条 lane，使用 `parallel` 或 `parallel2d` 的程序应传步长 32。改变 `--warps` 后要同步修改步长。
- 只有文件名为 `clear.S`、`clear.sg` 或 `clear.bin` 且省略 `--params` 时，脚本会自动传入像素数、ARGB 基色、步长、帧号和速度，并启用逐像素清屏验收。可传 `--color 0xffff0000 --speed 2`。其他程序可用 `--frame-word 3` 让第 4 个参数每帧自增。
- 默认输出是 `FRAME 帧号 首像素 与首像素不同的像素数 整帧校验值`，字段为十六进制。`RESULT 00000000` 表示 ARM 执行计划成功。若输出与预期不符，先使用 `--rtl --dump --frames 1` 检查程序，再用 `--hdmi --verify --dump --frames 1` 比对板卡。串口成功但无画面时，检查是否下载了 HDMI 版本、屏幕信号源和对 640×480p60 的支持。

## 硬件路径与限制

[打包程序](../ps/kernel.cpp) 通过仓库驱动生成单 SM 的 LOAD_KERNEL、PARAMS 和 LAUNCH。ARM 将镜像和命令写到 DDR，启动 GPU 并等待 CP 完成。每帧结束读取 `0x10000000` 开始的连续 320×240 个 ARGB8888 字。扫描电路在 [tiny_zynq.v](../tiny_zynq.v) 内监听 A 口接受的完整 32 位写入，不反压 GPU。写入的低 24 位进入双时钟 BRAM，忽略 alpha。ARM 直接写 DDR、2D 引擎的 B 口写入和部分字写入不会进入显示副本。每个程序应覆盖整幅画面。单缓冲可能撕裂。

PL 用 30 MHz FCLK0 产生 25.2 MHz 像素时钟和 126 MHz DDR 串行时钟。按 800×525 总时序、2 倍最近邻放大输出 640×480p60。使用 DVI 兼容 TMDS 视频，不传音频、不读取 EDID。数据通道 0、1、2 和时钟的 P 端分别接 G19、K19、J20 和 J18，差分 N 端由 Vivado 配对。

## 从源码构建

需要 Vivado 2024.1、ARM 裸机编译器和 C++17。未安装 ARM GCC 时，按[裸机编译说明](../ps/README.md#构建)设置 ARM_CC 和 ARM_LD，将目标换成 `kernel`。本工作区已配置的替代命令为 `bash fpga/build/arm-tools/compile.sh kernel`。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
make -C fpga/zynq/ps kernel
make -C hw/tiny-rtl tinygpt
make -C fpga video-test video-serial-test
make -C fpga video
python3 -m unittest discover -s fpga/zynq/ps
```

`video` 依次创建工程、综合、布局布线、核对时序并写出 `fpga/build/navigator-hdmi/tiny_gpu.bit`。板级初始化脚本也从该目录读取。图形的 ARM 程序和打包器放在 `fpga/build/navigator7020/`，原版比特流和 TinyGPT ELF 保持独立。修改内核不需要重新综合 FPGA。

## 本机验证记录

领航者 7020，Vivado 2024.1，GPU 使用 30 MHz。布局布线后 46,956 / 53,200 个 LUT，120.5 / 140 块 BRAM，81 / 220 个 DSP。时序余量 WNS +5.831 ns、WHS +0.031 ns。68,637 条网络全部布通。设计规则检查没有错误，剩余警告为 DSP 输入和输出流水线建议。

- [implement.tcl](implement.tcl) 在布局前合并同一对级联 BRAM 的写地址高位驱动。仅针对 Vivado 复制的同一位寄存器，保留 REQP-1962 检查。首级同步器使用 10 ns 的数据路径约束，后一级照常检查同步时序。
- 本次从已布线的检查点将 8 个 OSERDESE2 未使用的三态端设为 BUF 和宽度 1，再次执行 DRC、时序检查并生成比特流。[hdmi.v](hdmi.v) 已同步这两个参数，使用器件模型重跑串行仿真通过。显示版本的检查点和报告位于 `fpga/build/navigator-hdmi/`。
- RTL 验证覆盖两整帧的同步、消隐、颜色、TMDS 码流与运行偏差，XSim 通过四对差分输出复核一行 800 个符号。
- 实板 `kernel-6bm4bug2` 执行 `clear.S --hdmi --frames 180 --dump`，每帧检查 76,800 个像素，末帧为 `0xff329c96`。复用同一比特流的 `kernel-0odnc3_x` 运行上面的 `weave.sg` 参数，串口与 Verilator 返回的帧校验值均为 `79f91495`。这些数值覆盖 DDR 中的帧缓冲，显示器锁定信号和实际画面需要现场观察。
- 便携屏接独立电源后现场确认 HDMI 有画面。`kernel-g_dm9yz9` 连续运行 `ripple.sg` 127 帧，每隔 32 帧校验值一致。Ctrl+C 后 `kernel-7s5x1ms5` 使用 `--reuse` 固定帧参数为 1，两帧均为 `87eb1770`。`kernel-ozt47fcw` 的连续 `clear.S --reuse --verify` 通过 8 帧 RTL 比对。

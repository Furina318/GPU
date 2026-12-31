# 领航者 7020 的裸机 TinyGPT 推理

图形程序请参阅 [实板运行 clear 与自定义内核](../video/README.md)。

板卡采用 JTAG 启动，初始状态下没有板上操作系统。下载会复位 PS、重配 PL 并覆盖本次使用的 DDR 区域，不写入 Flash、SD 或 eMMC。仅在专用测试板上运行。

- 根据[领航者的嵌入式实验配置](https://openvela.csdn.net/694c9def5b9f5f31781a83f7.html)，[工程脚本](../create.tcl)设置 33.333333 MHz 输入、32 位 DDR3L、MT41K256M16 RE-125 兼容参数、UART0 MIO14/15 和 115200 8N1。GPU 使用低 512 MiB 地址窗口。核对自己的核心板和[资料版本](https://www.openedv.com/docs/boards/fpga/zdyz_linhanz%28V2%29.html)。
- PL 只连接 PS7，板外接口全是 PS DDR 和 FIXED_IO。此次复用 30 MHz 布线检查点，板级 DDR 和 UART 由单独生成的 `ps7_init.tcl` 配置。不要使用通用工程的初始化文件。若更改 PL 接口、互连或时钟，需针对实际配置重新综合和实现。
- PC 完成分词和权重打包。[pack.cpp](pack.cpp) 复用 `sm::Forward`，为固定长度的贪心请求编译出 DDR 写入、提交和采样序列，不读取参考输出。脚本只接受本机可信的工程、镜像和任务文件。
- Cortex-A9 在复位后的无数据缓存环境运行 [main.c](main.c)，加载权重、内核、输入 token 和命令环。它在写屏障后通过 GP0 发布队尾、敲门、轮询完成。GPU 经 HP0/HP1 访问 DDR，在硬件执行各层和词表投影。ARM 从每步 1024 个 logits 中选出最大值，将 ID 写回下一步输入。UART 按步发送十六进制序号、ID 和 32 位校验值。PC 回读每步完整 logits 逐位核对。
- 裸机独占地址包括 ELF `0x00100000`、栈顶 `0x00400000`、状态和 ID `0x00500000`、logits 副本 `0x00600000`、命令环 `0x01000000`、常量和内核 `0x02000000`、计划 `0x04000000` 及模型工作区 `0x18000000–0x183FFFFF`。GPU 侧模型区从 `0x80000000` 开始。

## USB 串口排障

Linux 上 USB UART 用于 PC 与 ARM 之间的命令和结果传输。JTAG 独立下载，`USB_SLAVE` 和 HDMI 也是另外的接口。能正常打开串口时，跳过本节。

本机 Ubuntu 自带的 BRLTTY 盲文设备规则也匹配 CH340 的 USB ID `1a86:7523`，有时在插入时会占用接口，使 `ttyUSB0` 消失。先检查实际设备、端口和驱动。

```bash
lsusb -d 1a86:7523
ls -l /dev/serial/by-id/
lsusb -t
systemctl is-active brltty-udev.service
journalctl -k -b | grep -Ei 'ch341|brltty|ttyUSB' | tail -20
```

若接口已由 `ch341` 绑定，使用实际端口即可。权限不足时检查 `id` 与串口的用户组，串口被占用时用 `fuser /dev/ttyUSB0` 定位程序。若确认是 BRLTTY 抢占，且没有正在使用的盲文设备，才执行下面的临时恢复。本机这次的接口为 `1-2.2:1.0`，换 USB 口或虚拟机重连后可能变化。

```bash
grep -Hi '^PRODUCT=1a86/7523/' /sys/bus/usb/devices/*:*/uevent
# 核对上面列出的接口路径，多个设备时先确认对应板卡
iface=1-2.2:1.0
if grep -qi '^PRODUCT=1a86/7523/' "/sys/bus/usb/devices/$iface/uevent" &&
   [ ! -L "/sys/bus/usb/devices/$iface/driver" ]; then
    sudo systemctl stop brltty-udev.service &&
    printf '%s' "$iface" | sudo tee /sys/bus/usb/drivers/ch341/bind
fi
ls -l /dev/serial/by-id/
```

`stop` 只停止当前服务，可能中断盲文设备，未禁用开机启动。`&&` 要求前一步成功。`printf` 输出接口编号，`sudo tee` 用管理员权限把它写给内核的 ch341 驱动以重新绑定。若服务原本运行且需要恢复，串口工作完成后执行 `sudo systemctl start brltty-udev.service`。脚本不自动停止服务。

## 在板上交互续写

使用已构建的工程、训练权重和新版 `tiny_uart.elf`。在仓库根目录运行，示例使用本机下载器和串口。接线和 JTAG 模式见下文。请关闭占用串口的终端。第一次提交输入时会复位板卡。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
python3 fpga/zynq/ps/chat.py C305B665ABCD /dev/ttyUSB0
```

输入 `A boy named Tom` 后按回车。收到续写后，可以输入 `He saw a little fox` 追加一行，或使用以下命令。

| 命令 | 行为 |
|---|---|
| `/continue` | 从上次的最后一个 token 继续，不追加新文字 |
| `/new` | 清空上下文，开始独立的故事，保留板上会话 |
| `/tokens 8` | 之后每轮生成 8 个 token，默认 16 |
| `/quit` 或 Ctrl+D | 关闭会话并释放串口 |

指定 `--prompt 'The wind blew'` 只跑一轮。默认模型目录 `sw/ai/build/run128/prompt0` 提供训练权重和分词器，可以通过 `--model` 更换。模型做英文故事贪心续写，未做指令或问答微调。输入长度加生成长度减一最多为 128。多轮拼接时优先保留最新输入，超过窗口会提示并丢弃最旧的历史。如果单条新输入已超长，会保留历史并等待重新输入。

[chat.py](chat.py) 直接从输入编译计划，首次通过 XSDB 下载，后续经串口发送 `NEXT`。ARM 在 GPU 空闲后执行软复位并重置命令环指针。每轮重算保留的上下文，串口只传变化的计划块。PC 收到成功标志、正确步数及合法 ID 后解码实板输出。每轮计划、明文输入与生成记录、串口日志保存在 `fpga/build/navigator7020/chat-*/0001/` 等目录。`/new` 不删除日志。终端显示整轮耗时，包含上传和可选复核。

加 `--verify` 会额外运行 Verilator 比对各步 ID 和 logits 校验值，需提前运行 `make -C hw/tiny-rtl tinygpt`。需要逐位回读完整 logits 时，使用下方的 `run_board.sh` 验收流程。主机端自测命令为 `python3 -m unittest discover -s fpga/zynq/ps`。

## HDMI 图形续写

用电脑键盘在终端输入英文，按 Enter 提交。板卡 HDMI 显示与 [SDL 窗口](../../../sw/ai/README.md#sdl-显示) 共用字库和配色的 INPUT、OUTPUT 两区。无需在裸机上安装 SDL。保持显示器独立供电并选中 HDMI，接好 JTAG 和 PS USB UART。已有构建产物时在仓库根目录运行以下命令。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
python3 fpga/zynq/ps/chat.py C305B665ABCD /dev/ttyUSB0 --hdmi
```

第一次提交会复位测试板并加载 HDMI 比特流、`kernel.elf`，先显示输入再传输模型。首次可能等几分钟。之后每轮复用 DDR 中未变化的数据。提交前的键盘编辑只在终端可见。每轮清屏显示新输入和逐 token 输出。可输入 `/continue`、`/new`、`/tokens 32` 或 `/quit`。模型适合英文故事续写，采用贪心采样。

已正常退出 HDMI 会话且板卡保持上电时，可用以下命令免去 JTAG 重载。新进程从空的对话上下文开始。若曾断电、强制中断或切换到无显示版，请去掉 `--reuse` 重新启动。

```bash
python3 fpga/zynq/ps/chat.py C305B665ABCD /dev/ttyUSB0 --hdmi --reuse
```

加 `--prompt 'Once upon a time, a little rabbit' --tokens 16` 可自动运行一轮。加 `--verify` 还会用同一计划在 Verilator 中对照 token、logits 校验值和画面记录，耗时另计。

- [chat.S](../video/chat.S) 将 40×30 个 8×8 字符格绘制到 320×240 帧缓冲，HDMI 放大到 640×480。输入区最多显示 288 字符，较长时保留尾部并加省略号。输出区每行 36 字符，每 504 字符翻页。空白按空格处理，字库之外的字符显示为问号。
- [hdmi_chat.py](hdmi_chat.py) 从分词器构造 1024 个 token 的文本表。GPU 地址 `0x80380000`、`0x80381000`、`0x80383000`、`0x80390000` 分别放置字库、初始画面、光标和文本表。ARM 每次选出 token 后，单 SM 暂时切换到绘制内核，读取该 ID 并追加字形，随后恢复 TinyGPT 内核。两个内核分时运行。
- ARM 在本轮末尾读回 DDR 帧缓冲并计算统计值。主机用生成的 ID 独立绘制参考画面，比较首像素、异色像素数和整帧校验值。显示器锁定和画面可见性仍需现场确认。

从源码构建时，先按[图形程序说明](../video/README.md#从源码构建)准备 HDMI 比特流、`kernel.elf` 和模型目录，再执行

```bash
make -C sw/ai build/sm.bin
make -C fpga/zynq/ps chat-hdmi
python3 -m unittest discover -s fpga/zynq/ps
```

## 构建

在仓库根目录执行。需要 Vivado、XSDB、Verilator、C++17 编译器和 ARM 裸机工具链。先完成[离线实现](../README.md)，再运行下面的命令。把 REQUEST 设为本次推理打印的目录。使用绝对路径，避免 make 切换目录时指向其他文件。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
make -C fpga navigator-project navigator-bit
python3 sw/ai/infer.py --backend tiny --model sw/ai/build/run128/prompt0 \
    --prompt 'Once upon a time, a little rabbit' --tokens 16 --verify
make -C fpga/zynq/ps all uart plan REQUEST="$REQUEST"
OUT="$PWD/fpga/build/navigator7020"
hw/tiny-rtl/build/tinygpt/tinygpt-zynq plan "$OUT/plan.bin" > "$OUT/rehearsal.log"
python3 fpga/zynq/ps/check.py "$REQUEST" --uart "$OUT/rehearsal.log"
```

最后两行在 RTL 上验证与 ARM 共用的 [run_plan](run.h) 控制循环，不访问板卡。
默认使用 `arm-none-eabi-gcc` 和 `arm-none-eabi-ld`，可用 `ARM_CC`、`ARM_LD` 指定独立编译器和链接器。此程序无 BSP 或 C 标准库依赖。

本次构建在没有完整 Vitis 的主机上使用 Vitis HLS 2024.1 自带的 Clang 和项目内解包的 ARM binutils。以下命令可替代上面的裸机构建步骤。

```bash
HLS="$HOME/Xilinx/Vitis_HLS/2024.1"
CLANG="$HLS/lnx64/tools/clang-3.9-csynth"
LD_LIBRARY_PATH="$CLANG/lib:$HLS/lib/lnx64.o:$HOME/Xilinx/Vivado/2024.1/lib/lnx64.o" \
make -C fpga/zynq/ps all uart plan REQUEST="$REQUEST" \
    ARM_CC="$CLANG/bin/clang --target=arm-none-eabi" \
    ARM_LD="$PWD/fpga/build/arm-tools/usr/bin/arm-none-eabi-ld"
```

## 运行和验收

默认通过 JTAG 加载 `tiny_gpu.bit` 和 `tiny_uart.elf`，使用 USB 串口双向传输。ARM 发送 `TINYGPU READY 2` 后，PC 将相邻地址的写入合并成连续段。协议按小端 32 位字编码。PC 先发任务的原始字数和校验值。新版对计划的小端字节流计算 CRC-32。字数最高位为 1 表示多轮会话，此时 ARM 会先用 `PAGE` 查询 65,536 个字的校验值，相同则整页跳过。ARM 对每块 512 个字发送一行 `BLOCK`，包括字偏移和 DDR 当前校验值。PC 在匹配时回复 0，否则回复 1 并传输该块，每个连续段为首地址、数据字数和数据。ARM 每次写完都重新报告校验值，最后还要验证整个任务才会启动 GPU。返回的每行 `TOKEN` 依次为步号、ID 和对 1024 个原始 logits 字计算的校验值。串口原始记录保留握手，解析记录从 `TINYGPU START` 开始。也可用 `tiny.elf` 和不带 `uart` 参数的 `boot.tcl` 让 XSDB 通过 JTAG 传输计划，串口只输出结果。

按[硬件手册 3.2.10 节](https://www.openedv.com/forum.php?extra=page%3D1&mod=viewthread&ordertype=1&tid=331198)在断电时核对跳帽。P5 使用 PS 串口时短接 1–3 和 2–4，实际排针编号以底板版本为准。

接入 JTAG 和 USB UART，执行 `vivado -mode batch -source fpga/zynq/probe.tcl` 读取下载器序列号，设为 CABLE。使用 `ls -l /dev/serial/by-id/` 确认 CH340 对应的 PORT。启动脚本要求仅连接一个匹配的 XC7Z020 目标和 ARM DAP。[run_board.sh](run_board.sh) 重新打包已验证的请求，先开启监听再调用 XSDB，结果保存在独立的 run 目录。

```bash
fpga/zynq/ps/run_board.sh "$REQUEST" "$CABLE" "$PORT"
```

如果需要单独复核输出，设置 RUN_DIR 为板端运行目录，执行以下命令。

```bash
python3 fpga/zynq/ps/check.py "$REQUEST" --dump "$RUN_DIR/board" --uart "$RUN_DIR/board.uart"
```

`check.py` 对比 `.tokens`、`.logits` 和串口记录。成功时 ARM 返回 0，CP 状态为 1、错误码为 0。若串口无输出，单独运行 `--dump` 可定位计算与传输问题。若出现 `RESULT 00000007`，ARM 拦截了不符合对齐或可写范围的地址。查看 `BAD_ADDRESS` 的字偏移、地址及再次读取的值，保留该轮日志。检查 `.uart.raw`、串口权限和内核日志；部分系统会由 BRLTTY 接管 CH340。


## 联调记录

2026-12-30，单 SM、4 warp，运行 `run128/prompt0` 训练权重。输入 `Once upon a time, a little rabbit`，实板返回 16 个贪心 token。两个独立请求的 JTAG 数据如下。

| 请求 | 输入 | 新 token | 完整 logits | ARM 返回值 | CP 错误 |
|---|---:|---:|---:|---:|---:|
| debug | 4 | 2 | 2,048 逐位一致 | 0 | 0 |
| 训练模型 | 10 | 16 | 16,384 逐位一致 | 0 | 0 |

完整推理在 RTL 上另行核对各层隐藏状态、矩阵结果和 KV 缓存。实板比对覆盖每步 ID 和 logits。在这台虚拟机上，JTAG 大块传输曾出现 DAP 错误和无报错的读回差异。脚本采用 64 KiB 分块上传，读回时逐步与 ARM 计算的校验值核对，不一致便重读，最后由 PC 比较原始字节。串口数据另行验收。

### 2026-12-31 双向 USB 串口验收

切换 P5 至 PS 后，CH340 在 115200 8N1 下完成握手。首次整包上传校验失败，GPU 未执行该请求。保留 DDR 并重新加载分块校验版 ARM 程序后，1,130 个块中 92 个直接复用，970 个传输一次，68 个传输两次。整包校验通过，再执行同一条训练模型请求。串口返回 16 组 ID 和 logits 校验值，结束行是 `RESULT 00000000`。JTAG 额外重读 28 次，最终 65,536 字节 logits 与 RTL 和上一轮实板结果均逐位相同。本次覆盖断点恢复，未单独测量冷启动时延。

输入为 `Once upon a time, a little rabbit`。16 个 token 的续写为 ` was very sad. He had never seen a big, strange co`，最后停在子词边界。

使用保存在本工作区的记录重新验收，不需要连接板卡。

```bash
REQUEST="$PWD/sw/ai/build/tiny-check/text/tiny-u1fffibc"
OUT="$PWD/fpga/build/navigator7020"
python3 fpga/zynq/ps/check.py "$REQUEST" --dump "$OUT/final_uart" --uart "$OUT/final_uart.uart"
```

要复跑实板，保持 JTAG 启动模式，按上面的运行步骤调用 `run_board.sh`。本次使用的下载器序列号为 `C305B665ABCD`，端口为 `/dev/ttyUSB0`。每次重连需重新确认设备号。脚本会重新初始化 PS 和 PL，自动生成本次计划及独立的输出目录。

### 2026-12-31 多轮实板测试

复测此前报错 7 的原始任务，重新初始化板卡、显式复位 CPU 并使用新版传输校验。实板返回 0，16 个 ID 和 16,384 个 logits 均与已验证的 RTL 请求逐位一致。原始失败记录没有异常地址，无法区分复位状态、传输或存储问题。

实板会话 `chat-5518l0lq` 使用同一块领航者，首轮通过 JTAG 加载一次，之后保持 ARM 程序驻留。以下耗时包括分词、打包、通信和板端计算。首轮复用了 DDR 中部分数据，完全断电后的首次运行可能更久。

| 输入或命令 | 输入 token | 生成 token | 实板续写 | 传输块数 | 秒 |
|---|---:|---:|---|---:|---:|
| A boy named Tom | 4 | 4 | . He was very | 381 | 89.9 |
| He saw a little fox | 15 | 4 | on the ground. | 29 | 5.8 |
| `/tokens 2` 后 `/continue` | 19 | 2 | He wanted | 15 | 4.3 |
| `/new` 后 The children went to the park | 9 | 2 | . They | 15 | 4.2 |

四轮均返回 `RESULT 00000000`。单独运行指令模拟器和 Verilator 复核，12 个 ID 和逐步 logits 校验值均与串口一致。

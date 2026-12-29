# sw/frontend —— 两个仿真前端共用的启动/清单层

`sim/simulator`(C++ 参考模型)与 `sim/run-sim`(Verilator RTL)是同一颗 GPU 的两个实现。
它们**必须能用同一行命令、同一份测试描述、同一套退出码**跑起来,否则"在模型上过了、
在 RTL 上没过"就只是两份互不相干的测试。共用接口放在本目录，只有窗口控制需要 SDL2。

| 文件 | 职责 |
|---|---|
| `cli.h` | **唯一的选项表**:规范名、短名、是否带值、适用后端、帮助文本、分组、旧名(`alias_of`) |
| `frame_output.h` | 逐帧和末帧 PPM 导出，按 RGB 写入 |
| `frame_controls.h` | 可选 SDL2 窗口的退出、暂停和单步控制 |
| `image_path.h` | 镜像名 → 路径:按"当前目录 → `sim/simulator/build/` → 可执行文件旁 `../simulator/build/`"查找,先 `<名>.bin` 再裸名 |
| `manifest.h` | `.kmeta` 清单解析，支持纯 2D 与 2D、shader 混合帧 |
| `runner.h` | 清单执行器 + JSON 报告:`fe::Backend` 抽象、`fe::run_manifest`、`fe::write_json` |
| `README.md` | 本文件:命令行/清单/退出码的权威说明 |

两个 `main` 只负责"把后端能力接到 `fe::Backend` 上",不再自己解析参数、不再自己定义退出码。

[SG 帧程序](../sg/README.md#用一个文件做动画)另有 `./sg run` 启动命令。这里的 `--dump` 是按地址读内存，`./sg run --dump FILE` 会转成驱动的 `--fb-out FILE`，用于保存末帧。

## 1. 统一命令行

```bash
# 两个后端同一条命令(只是二进制不同)
sim/simulator/build/simulator --image clear --warps 8
sim/run-sim/build/run_sim     --image clear --warps 8

# 清单用例
sim/simulator/build/simulator --manifest sw/tests/gfx2d_ops/gfx2d_ops.kmeta --json simu.json
sim/run-sim/build/run_sim     --manifest sw/tests/gfx2d_ops/gfx2d_ops.kmeta --json rtl.json
```

选项分组(完整列表见 `--help`,由 `cli.h` 的同一张表生成):

| 组 | 选项 |
|---|---|
| 运行 | `--image FILE\|NAME`(默认 `clear`)、`--kernel NAME`、`--warps N`、`--frames N`、`--fps N`、`--view` |
| 参数与校验 | `--param OFF=VAL`(可重复)、`--check` / `--no-check`、`--init` / `--no-init`、`--max-cycles N` |
| 输出 | `--dump A,L[,FILE]`(可重复)、`--fb-out FILE`(PPM)、`--fb-base ADDR`、`--w N --h N`、`--scale N`、`--ascii[--ascii-cols/rows]`、`--ppm-dir DIR`、`--quiet`、`--log FILE` |
| 清单测试 | `--manifest FILE`、`--json FILE`、`--update-golden` |
| [TinyGPT 推理](../../sim/run-sim/README.md#tinygpt-推理)（仅 RTL） | `--tinygpt-sm DIR` 接收完整前向的请求目录，`--tinygpt DIR` 接收投影对照的模型目录 |
| 后端专属 | simu:`--debug/-d`、`--direct`、`--cp-script FILE`、`--cp-fill`、`--write-word`、`--load-extra`、`--strict-mem`、`--div-cost`、`--dump-regs`;**rtl**:`--fst FILE`、`--vcd FILE`、`--trace-rtl`、[`--perf`（默认开启）、`--no-perf`、`--perf-log FILE`](../../sim/run-sim/README.md#软件性能日志) |

约定:

- 显式指定 `--fb WxH`、`--w` 或 `--h` 时，普通内核的默认周期预算取后端初始值和 `128 × 宽 × 高` 的较大值。功能模拟器初始值来自 `CP_TIMEOUT_CYCLES`，RTL 测试台初始值为 5,000,000。`--max-cycles N` 优先，CP 超时寄存器最大为 `0xffffffff`。例如 `--fb 800x500` 自动给出 51,200,000 周期。
- [SG 落日](../sg/README.md#用向量画落日)和[编织纹理](../sg/README.md#在二维画布上变换坐标)的 `--view` 默认保留静帧。在 RTL 上显式加 `--frames N --fps 0` 可连续执行 N 次并查看实际帧率。
- 清单模式也会将周期预算写入 CP 的超时寄存器。[SG 矩阵基准](../sg/lib/README.md)根据运算量估算等待周期，`--max-cycles` 可以覆盖估算值。
- **字节偏移优先**:`--param OFF=VAL` 的 `OFF` 是常量区字节偏移(可重复)。旧写法
  `--params a,b,c` 是字下标列表,解析器会换算成字节偏移并打印一行提示。
- **旧名保留但告警**:`--verify`→`--check`、`--no-verify`→`--no-check`、
  `--cycles`→`--max-cycles`、`--trace`→`--trace-rtl`。告警只打一次,不改变退出码。
- **短选项归一化**:`-d` 与 `--debug` 等价(`fe::parse` 把短名映射回规范名)。
- **默认镜像统一为 `clear`**:不再有"simulator 默认 clear、run-sim 默认 anim"的分叉。
- **`--param` 的偏移必须是 4 的倍数**,否则是用法错误(exit 1)——常量区是按字寻址的。
- **`KERNEL=` 只是 `--image` 的糖**:`make run KERNEL=clear` 等价于
  `make run ARGS="--image clear"`;新写法请直接用 `ARGS`。

## 2. 统一退出码

| 码 | 含义 | 典型来源 |
|---|---|---|
| `0` | 通过 | 内核跑完且校验通过;清单所有 `check` 项一致 |
| `1` | 用法 / 配置 / IO / 命令 / CP 错误 | 未知选项、镜像找不到、`LOAD_KERNEL` 失败、`TIMEOUT`、`LAUNCH_REJECT`、黄金文件读不到 |
| `2` | SM / 引擎架构错误 | SM 报错、引擎 `ENGINE_FAULT`(命令本身合法,是执行单元坏了) |
| `3` | 结果校验不符 | 参考模型/黄金图与读回结果不一致 |

`--json` 报告的 `exit_code` 字段就是上表,`ok` 等价于 `exit_code == 0`。字段固定为
`schema/backend/name/commands/cycles/checks/failed/ok/exit_code`;`cycles` 是命令跑完消耗的
机器周期(rtl 后端是 RTL 拍数;simu 的 2D 模型不计时,清单模式下为 0)。

## 3. `.kmeta` 清单格式

一行一个字段,`#` 之后是注释;文件名(输入/黄金/镜像)**相对清单所在目录**解析。

- `schema 1`:**纯命令测试**,只驱动 2D 引擎(不支持 `image`/`param`/`launch`);
- `schema 2`:在 1 的基础上增加 `image`/`param`/`launch`,可以在一份清单里**混合
  shader 内核与 2D 命令**——这就是"混合帧"的表达方式。

```text
schema 2
name   hybrid_frame
desc   2D 背景 FILL + shader 着色带 + 2D 精灵 BLIT
view   fb_base=0x10000000 w=64 h=48
mem    0x80000000 file=sprite.bin
# ① 2D: 整屏底色
cmd    setreg 0x00 64
cmd    setreg 0x04 48
cmd    setreg 0x08 256
cmd    setreg 0x0c 0
cmd    fill 0x10000000 0xff101820 0 0x00300040
# ② shader: clear 内核填顶部 12 行
image  ../../../sim/simulator/build/clear.bin
param  0 768
param  4 0xff00a0ff
param  8 64
param  12 7
launch warps=4
# ③ 2D: 精灵盖在着色带之上
cmd    blit 0x80000000 0x10000820 32 0x00080008 0x00080008 1 0xffff00ff
cmd    flush
check  0x10000000 words=3072 file=hybrid_frame.golden
```

| 行 | 语法 | 说明 |
|---|---|---|
| `schema` | `schema 1` 或 `schema 2` | 2 才允许内核相关行 |
| `name` / `desc` | `name NAME` / `desc 任意文本` | 报告与日志里的名字 |
| `view` | `view fb_base=ADDR w=N h=N` | 设置帧缓冲基址(CP 的 `FB_BASE`)与画布尺寸 |
| `mem` | `mem ADDR file=PATH` | 把文件原样铺进全局内存(host 写内存,不经命令环) |
| `image` | `image PATH` | 内核镜像;**schema 2**;装镜像并提交 `LOAD_KERNEL` |
| `param` | `param OFF VALUE` | 常量区偏移(字节,4 对齐)与值;**schema 2**,写在 `image` 之后。偏移必须小于 `PARAMS_MAX_WORDS × 4`，默认最高 1020 B |
| `launch` | `launch [warps=N] [flags=M]` | 提交 `PARAMS`+`LAUNCH`;**schema 2**;`warps` 默认 4,`flags` 默认取镜像头 |
| `cmd` | `cmd <op> <原始命令字...> [async]` | 操作码:`fill/blit/draw/setreg/flush/gemm`,或 `0xNN` 数字;`async` 置 `ASYNC_2D`(仅 2D,`flush` 不允许) |
| `check` | `check ADDR [words=N] file=PATH` | 读回 `N` 个字与文件逐字比较;省略 `words=` 时按文件长度推断 |

`cmd` 的参数是**原始命令字**(不含 opcode 与长度),几何要自己打包:

- `fill` 4 字:`dst color (x|y<<16) (w|h<<16)`
- `blit` 7 字:`src dst stride (x|y<<16) (w|h<<16) flags colkey`
- `setreg` 2 字:`off value`
- `flush` 0 字;`draw` 4 字

`fe::run_manifest` 先设置视图，按文件顺序处理操作，最后逐项 `check`。已有待执行命令时，下一次 `mem` 覆写之前先运行到完成。复用镜像上传区前也会结束上一批。RTL 可以把独立的异步 2D 与 shader 放在同一批，提交顺序不能保证两者完成的先后。不要让异步操作和后续内核无同步地写同一片区域。

`--update-golden` 把读回结果写回 `check` 行指向的文件(重新生成基线);它要求 `check`
项的 `words=` 或文件长度已知。改完黄金图必须**两个后端各跑一次**:

```bash
make -C sim/simulator check     # 参考模型 + 清单
make -C sim/run-sim check       # RTL + 同一份清单
```

## 4. 加一个清单测试

1. 在 `sw/tests/<名字>/` 放清单、输入文件(可选)、黄金图(可选);
2. 用 `--update-golden` 在模拟器上生成基线:

   ```bash
   cd sim/simulator
   ./build/simulator --manifest ../../sw/tests/<名字>/<名字>.kmeta --update-golden
   ```

3. 在 `sim/simulator/Makefile` 与 `sim/run-sim/Makefile` 的 `check` 里各加一行运行它
   (两边跑的是同一份清单);
4. 若要覆盖错误路径,复制一份清单把 `check` 指向错误的黄金图,断言退出码为 `3`。

`sw/tests/gfx2d_ops/` 是完整示例:2D 引擎的整屏填充、两次带颜色键/翻转的 BLIT、
scissor 裁剪填充、`FLUSH`,以及 3072 字帧缓冲的逐字比较。

## 5. 加一个后端选项

1. 在 `cli.h` 的 `option_table` 里加一行,`backends` 写 `kSimu` 或 `kRtl`(不要加
   `kBoth` 除非两个后端真的都能实现);
2. 两个 `main` 都通过 `p.has("名字")` / `p.get("名字")` 取值——参数解析、帮助、别名告警
   已经统一,不需要改 `parse` 本身;
3. 如果它是旧名,填 `alias_of` 指向规范名(解析时会映射 + 告警),不要复制一份解析逻辑。

## 6. 选项回归矩阵

`sw/frontend/tests/cli_matrix.py` 把 `--help` 里的**每一个选项**都在真实二进制上跑一遍,
断言退出码、输出文本与产物(退出码、PPM/JSON/dump/波形文件、日志)。它按后端区分用例:
两个后端共用的选项、simu 专属(simu 表里没有的会被判"不适用")、rtl 专属;非法用法
(未知选项、缺值、跨后端选项、坏镜像)也各有用例。

```bash
python3 sw/frontend/tests/cli_matrix.py --bin sim/simulator/build/simulator --backend simu
python3 sw/frontend/tests/cli_matrix.py --bin sim/run-sim/build/run_sim     --backend rtl
python3 sw/frontend/tests/cli_matrix.py --bin sim/run-sim/build/run_sim --backend rtl --only dump  # 只跑名字含 dump 的
python3 sw/frontend/tests/cli_matrix.py --bin sim/simulator/build/simulator --backend simu --list                             # 列出用例名
```

也可以用 Makefile 的糖(两个目录各跑自己那个后端):

```bash
make -C sim/simulator check-cli   # = 上面的 simu 矩阵
make -C sim/run-sim check-cli     # = 上面的 rtl 矩阵
sw/frontend/tests/run_cli_matrix.sh   # 两个都跑,任一失败则退出 1
```

新增选项时**必须同时加一条矩阵用例**,否则"帮助里有、跑起来崩"不会被发现。
清单类用例的坏黄金图是脚本在临时目录里现造的,不污染仓库。

## 7. 实现边界

- `schema 1` 验证 2D 和 GEMM 命令。`schema 2` 增加 shader 镜像、参数与启动。单内核运行可用 `--image` 和 [内置校验器](../verify/README.md)。
- [Backend](runner.h) 有 10 个操作。`begin/set_view` 建立批次，`poke/peek` 读写内存，`submit_2d/submit_gemm/kernel_image` 提交工作，`run` 执行，`name/cycles` 标识后端及统计。模拟器的周期来自发射模型，RTL 计上升沿。
- `--tinygpt-sm DIR` 独占 RTL 入口。目录中需有 `sm-request.txt`、`sm.bin` 和 `weights.f32`。结果写入 `DIR/device/`。`--no-check` 关闭额外张量转储。用[提示词入口](../ai/README.md)创建请求并选择是否离线校验。
- `--tinygpt DIR` 是 RTL 联合生成入口，与清单、内核和场景互斥。目录需含 `request.txt` 和 `weights.f32`。逐次验证 INT32 投影并将轨迹写到 `DIR/rtl/`。用[联合推理回归](../ai/README.md)复核逐层输出和生成 ID。
- `--cp-script` 是 C++ 模拟器专用入口，见 [标量 GEMM](../../docs/TINYGPT.md#11-先跑一笔标量-gemm)。两个后端的清单都支持 `cmd gemm`，后跟 word2–15 共 14 个无符号 32 位整数。驱动补齐前两个字，组成 16 字命令，信号量均为 `0xFFFF`。仅允许同步和完成中断标志，矩阵布局和累加标志填在 word9。见 [QKV 回放](../ai/README.md)。软件默认值与 CLI 覆盖见 [配置指南](../../docs/CONFIG.md)。
- 清单解析是 fail-closed 的:未知行首、参数个数不对、文件读不到都直接 exit 1,不会"跳过
  继续跑"。

# 命令集编码、内存映射、驱动接口手册 (CMDS.md)

版本 0.16 · 关联文档: SPEC.md(整体架构)/ ISA.md(Shader 核 ISA)/ GFX.md(2D/3D 图形引擎语义)· 变更记录见 [附录 B](#附录-b-变更记录)

**目录**

- [1. CP 职责](#1-cp-职责)
- [2. 命令队列与通用命令格式](#2-命令队列与通用命令格式)
- [3. 命令列表与编码](#3-命令列表与编码)
- [4. LAUNCH 命令详细](#4-launch-命令详细)
- [5. LAUNCH flags 位定义](#5-launch-flags-位定义)
- [6. 其他命令格式](#6-其他命令格式)
- [7. MMIO 寄存器映射](#7-mmio-寄存器映射)
- [8. 错误码定义](#8-错误码定义)
- [9. CP 状态机与复位](#9-cp-状态机与复位)
- [10. 完成与同步](#10-完成与同步)
- [11. 与 ISA.md 的接口](#11-与-isamd-的接口)
- [12. 与 GFX.md 的接口](#12-与-gfxmd-的接口)
- [13. 范围与后续工作](#13-范围与后续工作)
- [14. 总结](#14-总结)
- [附录 B: 变更记录](#附录-b-变更记录)

> **读者指引**
>
> | 你的角色 | 先读 | 然后 |
> |---|---|---|
> | 写驱动 / 管理 CP | §2 命令队列 → §3 命令表 | §6 命令格式、§7 MMIO、§8 错误码、§10 同步(LAUNCH 前置条件见 §4.1) |
> | 实现 CP / 参考模型 | §2.4 命令校验表 | §4.1 前置条件表、§8 错误码表 —— 这两张表再加上 §2.4,RTL 与参考模型必须逐条一致 |
> | 实现 2D / 矩阵引擎 | §6.9、§6.11 | 参数语义归 GFX.md;本文档只给 CP 侧义务 |
>
> 术语:SM = 着色器核(SPEC §3.2);信号量语义见 §10.2;所有 `0xNN` 偏移均在 4KB MMIO 窗口内(§7)。

---

## 1. CP 职责

CP(Command Processor)是 SimpleGPU 的命令处理器,负责:

1. 从命令队列取命令(§2)。
2. 译码并校验长度/保留位(§2.4),再分发到对应引擎:Shader 核(SM0/SM1)、2D 引擎、矩阵引擎、内存子系统。
3. **把内核镜像从全局内存预加载到 SM 指令 SRAM**(§6.4),并维护"哪个 SM 已加载有效镜像"的状态(§7 `SM_KERNEL_MASK`)。
4. 跟踪命令完成,维护信号量与依赖关系(§10)。
5. 处理错误:任一 SM 错误 ⇒ 该 kernel 失败、**不释放**依赖信号量、置 `CP_ERROR` 与 IRQ(§8.3)。
6. 提供超时兜底与软件恢复路径(`TIMEOUT_CYCLES` + `CP_RESET`,§7、§9)—— barrier 挂起是设计上已知的失效模式,不能只靠"重启仿真"。

CP **不执行** shader 指令,只做命令级调度;shader 指令由 SM 内的 warp scheduler 执行。CP 与 SM 之间只有三个接口:**分发(LAUNCH)/ 观测完成(`SM_DONE`、`SM_ERROR`)/ 观测现场(`SM*_FAULT_PC`)**。

---

## 2. 命令队列与通用命令格式

### 2.1 命令队列(环形)

- 队列位于**全局内存**,基址 `CMD_QUEUE_BASE`(默认 `0x0100_0000`,见 §7.2 的映射总表),大小 `CMD_QUEUE_SIZE`(字节,**必须 ≥ 8 且是 8 的倍数**,建议 ≥ 4KB、取 64 的倍数)。
  - **为什么是 8 而不是 4**:命令最短 2 个字(§2.2),`NOP` 填充也至少 2 个字(§6.1)⇒ 尾部若只剩 4 字节,就落进下一条自己规定的死局
    ("没有任何合法填法 ⇒ CP 只能报 `CMD_ERROR` 停机")。取 8 的倍数后,配合下面"每条命令补到 64B 边界"的约定,
    命令边界永远是 8 字节的倍数 ⇒ 尾部余量 ∈ {0, 8, 16, …},**永远凑不出 4 字节**。取 64 的倍数则更省:回绕填充能整块吃掉,
    不会出现"余 8~56 字节"的小碎块。
  - 取值非法(0、4、12、4100 …)时**寄存器保持原值**:host 直写 MMIO 被忽略(§7),`WRITE_REG` 命令报 `CMD_ERROR`(§6.2);`0` 还会让 `(tail − head) mod size` 除零,两条路径都必须挡住。
- **驱动应把每条命令填充到 64B 边界**(§2 的约定):变长命令 + 固定大小的环,只有"每条命令都落在
  边界上"才能保证回绕时剩下的空间一定放得下一条 ≥ 2 字的 `NOP`(§6.1)。不补齐时,攒若干条命令后
  尾部会正好剩 4 字节,没有任何合法填法 ⇒ CP 只能报 `CMD_ERROR` 停机(参考模型里由
  `CommandProcessor::set_submit_pad(64)` 提供这个能力,`sw/demo/demo.hpp` 默认启用)。
- `CMD_HEAD` 是 CP 的读取指针,`CMD_TAIL` 是驱动写入的边界;**CP 只处理区间 `[CMD_HEAD, CMD_TAIL)`,绝不超过 `CMD_TAIL`**。
- 空队列判据为 `CMD_HEAD == CMD_TAIL`。最后一条命令恰好结束在环末时，推荐像驱动 Ring 一样发布 `TAIL=base`。线性批次也可发布 `TAIL=base+size`。CP 在消费至末地址时将两个指针一起折回基址。若 TAIL 在下一圈且已超过基址，CP 继续读到该边界。驱动应保留空位，避免整圈未消费数据使两个指针相等。
- 驱动追加命令后更新 `CMD_TAIL`,再写 `DOORBELL`(写任意值)提示 CP 取命令。CP 被触发后**连续取命令直到队列为空或出错**,不需要驱动重复敲门。
- **命令不得跨越队列末尾回绕**: 若从 `CMD_HEAD` 到队列末尾的剩余字放不下当前命令,驱动必须用 `NOP` 填充到末尾,再在偏移 0 处继续写。这是 `NOP` 的第一个实际用途(第二个用途是调试占位)。
- 队列在全局内存 ⇒ CP 读命令与 SM 的访存共享同一个 AXI 主口。所以命令应当**少而大**(用一条命令描述一批工作),而不是成千上万条小命令。
- **环形复用**:CP 消费过 `[head, tail)` 里的命令之后,那条空间就还给驱动了(下一圈可以重写)。CP **可以缓存已经取过的命令行**
  (`cmd_cache`,`hw/rtl/cp/cp.md` §2.3)。失效按**范围**做,而不是每次整片清空:
  - host 写 `CMD_TAIL` 且向前推进 ⇒ 只失效 `[上次发布的 tail, 新 tail)` 这一段(发布协议保证"先写命令字节、再写 TAIL",
    所以只有这一段可能变);
  - host 写 `DOORBELL` 而没有先写 `CMD_TAIL`(就地重发布)⇒ 失效活跃区 `[head, tail)`;
  - host 写 `CMD_HEAD` / `CMD_QUEUE_BASE` / `CMD_QUEUE_SIZE`,或 `CP_RESET`,或把 `CMD_TAIL` 反向/越界写 ⇒ **整片失效**
    (这几种会搬动整个读区域,或无法界定范围)。
  等价的可执行约定不变:**驱动改写已消费的区域之后,必须写一次 `CMD_TAIL` 或 `DOORBELL`**,CP 才会看到新字节。
  缓存会在发布事件发生时**主动预取**新区域(CP 这时可能在等 SM/引擎),预取游标停在本次发布的
  `tail`,不会去读驱动还没发布的字节(那些行在能被 CP 读到之前一定会先被下一次发布失效,预取它们
  没有收益)。命中率统计只反映命令环请求;`LOAD_KERNEL` 的镜像流式读直接旁路命令缓存,不需要
  在缓存里分配行 —— 镜像每行只读一次,进缓存只会把命令环的行挤出去。
- `CMD_QUEUE_BASE`/`CMD_QUEUE_SIZE` 只允许在 CP `IDLE` 且队列为空时修改(改 `SIZE`/`BASE` 会把 `CMD_HEAD`/`CMD_TAIL` 一起复位到新基址,所以时机不对就会丢掉在途命令)。两条访问路径的错误报告方式不同,别混:
  - 经 `WRITE_REG` 命令(§6.2)改 ⇒ 时机不对报 `ILLEGAL_STATE`、取值不对报 `CMD_ERROR`;
  - host 直接写 MMIO ⇒ **该写被忽略,寄存器保持原值**,不置 `CP_ERROR`(host 直写不挂在任何一条命令上,没有可以归属错误的命令;
    实现位置:寄存器文件的"配置寄存器仅在 IDLE 可写"门控)。

### 2.2 通用命令头(**每个命令至少 2 个字**)

```
word0: [31:16] length_words   ; 含命令头的 32 位字数
       [15:8]  cmd_flags      ; 命令级标志,见 §2.3
       [7:0]   opcode         ; 命令类型,见 §3
word1: [31:16] signal_id      ; 完成时打信号量的槽位;0xFFFF = 不打
       [15:0]  wait_id        ; 分发前需等待满足的信号量槽位;0xFFFF = 不等
word2..: 命令参数(各命令自定,见 §4/§6)
```

- **为什么统一放进 word1**:任何命令(LAUNCH / 2D / GEMM / 内存搬运)都能挂依赖,CP 译码器不必按命令特判;以后给新命令加依赖时不必再改格式。代价是每条命令多 4B,相对命令数量与访存流量可以忽略。

- `signal_id`/`wait_id` 的语义与槽位编号规则见 §10.2。

### 2.3 `cmd_flags` 位定义

| 位 | 名称 | 说明 |
|---|---|---|
| 0 | SYNC | 该命令完成前,CP 不取后续命令(强制串行点) |
| 1 | IRQ_ON_DONE | 完成时置 `IRQ_STATUS[IRQ_CMD_DONE]`(§7.4) |
| 2 | ASYNC_LAUNCH | **仅 `LAUNCH` 可用**: 分发后 CP 不阻塞, 完成监视器在 `SM_DONE` 时补信号量/IRQ(§4.3) |
| 3 | ASYNC_2D | **仅 2D 命令(0x10..0x17)可用, `2D_FLUSH` 除外**: CP 分发后不阻塞, 完成监视器在 `2D_STATUS.DONE` 时补信号量/IRQ(§4.4) |
| 4..7 | 保留 | **必须为 0**,否则 `CMD_ERROR` |

> 保留字段不定义,实现者就会各写一个含义:**保留位非 0 一律报 `CMD_ERROR`**(与 ISA 的 `ILLEGAL_INSTR` 同一原则),不静默忽略。

### 2.4 命令校验表(CP 译码器 / Python 参考模型共用)

| opcode | 名称 | `length_words` | 保留位必须为 0 | 额外校验(失败 ⇒ §8.1 `CMD_ERROR`) |
|---|---|---|---|---|
| 0x00 | NOP | ≥ 2(可变长,用于回绕填充) | — | — |
| 0x01 | WRITE_REG | 4 | — | `addr` 落在 MMIO 窗口内且目标寄存器可写 |
| 0x02 | READ_REG | 4 | — | `dst_addr` 4B 对齐,且不在 MMIO 窗口内 |
| 0x03 | LOAD_KERNEL | 5 | word4[31:2] | `size_bytes ≤ 16384` 且为 4 的倍数;镜像头合法(§6.4);`sm_mask` 非 0 |
| 0x04 | LAUNCH | 5 | word3[31:8] | §4.1 的九条前置条件 |
| 0x05 | FENCE | 2 | — | — |
| 0x06 | SIGNAL | 4 | — | `sem_addr` 4B 对齐 |
| 0x07 | WAIT | 4 | — | `sem_addr` 4B 对齐 |
| 0x08 | IRQ | 3 | word2[31:8] | `irq_id ≤ 7` |
| 0x09 | PARAMS | 4 + N | word2[31:16]、word3[31:16] | `dst_off` 4B 对齐且 < 4096;`1 ≤ N ≤ 256` |
| 0x0A–0x0F | 保留 | — | — | 译码为非法 ⇒ `CMD_ERROR`(CP 域内未来扩展) |
| 0x10–0x17 | 2D_* | **固定值**:6/9/8/4/2(逐命令见 GFX.md §4) | 各命令的保留字见 GFX.md §4.1–4.6 | `length_words` 必须等于该命令的规定值;参数范围/对齐/几何校验由 2D 引擎做(GFX.md §4),失败报 `2D_ERROR` 而非 `CMD_ERROR` |
| 0x18 | GEMM | 16 | word10[31:16]、word12[31:8]、word13..word15 | 基址 16B 对齐;`1 ≤ M,N,K ≤ 4096`;`lda/ldb/ldc` 合法;dtype 已实现取值(0=INT8);`C_ACCUM` 时 C 需已初始化 |
| 0x19 | 保留 | — | — | 矩阵引擎未来扩展(如 GEMM_DESC 指针形式);译码为非法 ⇒ `CMD_ERROR` |
| 0x1A–0x1C | 3D_* | **固定值**:4/6/8(逐命令见 GFX.md §10.4) | 各命令的保留字见 GFX.md §10.4.1–10.4.3 | `length_words` 必须等于该命令的规定值;参数/几何/寄存器校验由 3D 引擎做(GFX.md §10),失败报 `3D_ERROR` 而非 `CMD_ERROR` |
| 0x1D–0x1F | 保留 | — | — | 3D 域未来扩展(三角形带/索引缓冲、近平面裁剪);译码为非法 ⇒ `CMD_ERROR` |
| 0x20–0x7F | 保留 | — | — | 同上,非法 ⇒ `CMD_ERROR` |
| 0x80–0xFF | 厂商自定义 | ≥ 2 | — | 本项目自用:CP 只按 `length_words` 跳过,语义由实现决定 |

---

## 3. 命令列表与编码

| opcode | 名称 | 说明 |
|---|---|---|
| 0x00 | NOP | 空命令;队列回绕填充 / 调试占位 |
| 0x01 | WRITE_REG | 写 CP/引擎 MMIO 寄存器 |
| 0x02 | READ_REG | 读寄存器到全局内存 |
| 0x03 | LOAD_KERNEL | 把内核镜像从全局内存加载到 SM 指令 SRAM |
| 0x04 | LAUNCH | 启动 shader kernel |
| 0x05 | FENCE | 等待之前所有命令完成并冲刷,保证内存可见 |
| 0x06 | SIGNAL | 把信号量写成指定值 |
| 0x07 | WAIT | 等待信号量达到指定值 |
| 0x08 | IRQ | 触发中断 |
| 0x09 | PARAMS | 把参数块从命令流写入常量区(§6.10) |
| 0x0A–0x0F | 保留 | CP 域内未来扩展 |
| 0x10–0x17 | `2D_FILL` / `2D_BLIT` / `2D_DRAW` / `2D_SET_REG` / `2D_FLUSH`;0x15–0x17 保留 | 命令语义、参数编码、引擎寄存器一律见 **GFX.md §3/§4**(0x15–0x17 为 2D 域保留) |
| 0x18 | GEMM | 矩阵引擎: `C = A×B (+C)`,16 字内联描述符(§6.11) |
| 0x19 | 保留 | 矩阵引擎未来扩展 |
| 0x1A–0x1C | `3D_SET_REG` / `3D_CLEAR` / `3D_DRAW` | 3D 引擎: 齐次顶点 → 透视除法/深度/透视校正(GFX.md §10) |
| 0x1D–0x1F | 保留 | 3D 域未来扩展 |
| 0x20–0x7F | 保留 | 未来扩展 |
| 0x80–0xFF | 厂商自定义 | 本项目保留 |

> 命令空间一次划清:保留区(0x0A–0x0F、0x19、0x1D–0x1F、0x20–0x7F)译码为非法(§2.4),厂商自定义区(0x80–0xFF)由实现决定语义但 CP 仍按 `length_words` 跳过。

---

## 4. LAUNCH 命令详细

ISA.md 规定 `LAUNCH {kernel_pc, num_warps, flags}`(ISA §2.2)。CMDS.md 编码为:

```
word0: opcode=0x04, cmd_flags, length_words=5
word1: signal_id[31:16] / wait_id[15:0]
word2: kernel_pc[31:0]      ; SM 指令 SRAM 内的字节偏移,4B 对齐
word3: num_warps[7:0]       ; 1..8
       reserved[31:8]       ; 必须为 0
word4: launch_flags[31:0]   ; 见 §5
```

- **`kernel_pc` 是"指令 SRAM 内的字节偏移",不是全局地址**: ISA §2.2 说内核在启动前已被预加载到 16KB 的指令 SRAM,PC 是字节地址、4B 对齐(ISA §2.2/§4.2),因此 `kernel_pc ∈ [0, image_size − 4]`。把它当成全局地址是常见误读:全局地址在 16KB 的 SRAM 里无法译码。
- **为什么是 5 个字而不是 4**: 依赖字 word1 必须有位置(§2.2);`length_words=4` 与"命令可带 `signal_id`/`wait_id`"直接矛盾。

### 4.1 LAUNCH 前置条件(按顺序检查,任一失败 ⇒ 置 `CP_ERROR` 并停机,**不得部分执行**)

| # | 条件 | 失败时 |
|---|---|---|
| 1 | 命令长度/保留位符合 §2.4 | `CMD_ERROR` |
| 2 | 涉及的 SM 的 `SM*_ERROR == 0`(host 已清) | `STALE_SM_ERROR` |
| 3 | `1 ≤ num_warps ≤ 8`(ISA §2.2) | `CMD_ERROR` |
| 4 | `kernel_pc` 4B 对齐,且落在已加载镜像的 `[0, image_size)` 内 | `CMD_ERROR` |
| 5 | 所有涉及的 SM 都已加载有效镜像(`SM_KERNEL_MASK` 对应位 = 1) | `CMD_ERROR` |
| 6 | `launch_flags` 与镜像头 `image_flags` **逐位一致** | `CMD_ERROR` |
| 7 | 若 `USES_BARRIER`/`USES_SHARED`/`REQUIRES_SINGLE_SM` 任一为 1,则 `num_warps ≤ 4` | `LAUNCH_REJECT` |
| 8 | 常量区已由驱动或 `PARAMS` 写好(默认基址 `0x0200_0000`) | 无法机械校验,记为驱动契约(§7.2) |
| 9 | 若 `wait_id != 0xFFFF`: 等待信号量满足条件(§10.2) | `TIMEOUT` |

- **第 5 条为什么必须查**: `sm_mask` 允许只加载一个 SM(§6.4);若 `num_warps ≥ 5` 而 SM1 没加载,SM1 的 warp 会从垃圾/旧镜像取指 —— 那是"看着在跑、结果随机"的一类故障,必须在分发前拒绝。
- **第 6 条为什么必须查**: 镜像头是"内核里到底有没有 `bar.sync`"的**权威来源**(ISA D17: 汇编器写入元数据)。驱动若低估(该置位却没置),CP 就不会拦跨 SM 的 barrier,结果是永久挂起。与其相信驱动,不如让 CP 拿两个来源对比,不一致就报错。
- **第 8 条为什么只能算契约**: 常量区是普通全局内存,CP 无法判断里面是不是"本内核的参数"。`PARAMS` 命令(§6.10)把这个契约变成可执行的顺序保证:参数块随命令流写入,不必依赖"驱动记得先写参数"。

### 4.2 warp 放置规则

CP 连续打包(ISA §2.2 的硬性规则):

- 先填满 SM0 的 4 个 warp 槽,再填 SM1。
- `num_warps ≤ 4` → 单 SM 常驻(SM0)。
- `num_warps ≥ 5` → 跨 SM: SM0 拿 `wid` 0..3，SM1 拿 4..(`num_warps`−1)。
- SM 内的槽号 = **`wid mod 4`**(SM 内部所有位图/表都按槽号索引,ISA §2.2)。
- **一个 LAUNCH 只启动一个 kernel**,且同一时刻两个 SM 不跑不同 kernel —— 每个 SM 有 **2 个指令 SRAM bank**(§6.4),一个 active、一个可被 `LOAD_KERNEL` 预加载;但只有一个 active kernel。多内核同时常驻仍需参数块/槽位扩展(§13)。

### 4.3 LAUNCH 完成条件(全部满足才算完成)

- 所有涉及 SM 的 `SM_DONE` 位 = 1(即各 SM 的 `warp_alive` 位图全 0,ISA §2.2);
- 所有涉及 SM 的 `SM*_ERROR == 0`;
- 各 warp 的 `st.g` 已落盘(`exit` 携带全局栅栏 + 写缓冲冲刷,ISA §2.5);
- 完成且无错,且 `signal_id != 0xFFFF` ⇒ `SEM[signal_id] += 1`(§10.2);
- **任一 SM 出错** ⇒ 置 `CP_ERROR`、**不写信号量**、置 IRQ(依赖它的命令自然不执行,ISA §2.5);
- **`SM_DONE` 的清除时机**　分派脉冲令目标 SM 激活本次 warp，清除此前的完成状态。异步监视器在发射后才采信该状态。

**异步 LAUNCH(`cmd_flags[2] = 1`)**: CP 分发后立即推进 `HEAD` 继续取下一条命令, 不阻塞;完成监视器在 `SM_DONE` 时补 `SEM[signal_id] += 1` 与 `IRQ_LAUNCH_DONE`, SM 报错/超时则置 `CP_ERROR` 且不写信号量。异步 kernel 在跑时:
- `LOAD_KERNEL` 允许执行, 写入**非活跃 bank**(双 I-SRAM bank), 为下一个 kernel 预加载;
- `WAIT` / `PARAMS` / 下一次 `LAUNCH` / `FENCE` 会先等 kernel 空闲再执行(常量区与下一 kernel 不能被并发改写);

### 4.4 异步 2D(`cmd_flags[3] = 1`)

`ASYNC_2D` 只允许出现在 2D 命令 `0x10..0x17` 上，`2D_FLUSH` 必须同步执行（带 bit3 ⇒ `CMD_ERROR`）。
CP 把命令头与参数完整交给 2D 引擎后立即推进 `HEAD`，不等待引擎完成；同一时刻最多一条异步 2D 在飞。

- 下一条 **2D 命令**、`WAIT`、`FENCE` 会先等当前异步 2D 完成；`LAUNCH` / `PARAMS` / `LOAD_KERNEL` /
  `SIGNAL` / `WRITE_REG` / `READ_REG` / `IRQ` / `NOP` 可以继续执行，从而与 shader 重叠。
- 完成判据是 `2D_STATUS.BUSY=0 && DONE=1`；成功时若有 `signal_id` 则补 `SEM[signal_id] += 1`。无论是否指定信号量，成功都会置 `IRQ_2D_DONE`，`IRQ_ON_DONE` 置位时同时补 `IRQ_CMD_DONE`。
- 引擎报错（`2D_STATUS.ERROR`）⇒ `CP_ERROR=ENGINE_FAULT`，不写信号量；超时 ⇒ `CP_ERROR=TIMEOUT`，不写信号量。
- `2D_FLUSH` 是显式屏障：它等待之前所有 2D 写缓冲落到内存，供后续 `FENCE`/shader 读取。
- `2D_STATUS` 的 `DONE` 在新命令头被引擎接受时清 0，因此完成监视器不会把上一条命令的 `DONE` 当成新命令完成。

---

## 5. LAUNCH flags 位定义

`launch_flags` 是 LAUNCH 的 word4,与内核镜像头 `image_flags`(§6.4)一一对应:

| 位 | 名称 | 强制/提示 | 说明 |
|---|---|---|---|
| 0 | USES_BARRIER | **强制** | 内核里出现过 `bar.sync`(ISA §2.2 只强制了这一位)。与 `num_warps ≥ 5` 冲突 ⇒ `LAUNCH_REJECT` |
| 1 | USES_SHARED | **强制** | 共享内存被整个 kernel 跨 warp 共用（依赖 `bar.sync` 或所有 warp 间的共享可见性）⇒ 与 barrier 同规则,要求 `num_warps ≤ 4`;只用作 warp 私有暂存或按 SM 独立分组并用 `bar.sm` 同步时清此位 |
| 2 | USES_GLOBAL_WRITE | 提示 | 供 CP/FENCE 优化(例如确定不写全局内存的内核可跳过全局冲刷);不影响正确性 |
| 3 | REQUIRES_SINGLE_SM | **强制** | 无 barrier 但要求单 SM 常驻的内核(如共享内存做 warp 间缓冲);`num_warps ≥ 5` ⇒ `LAUNCH_REJECT` |
| 4..31 | 保留 | — | 必须为 0,否则 `CMD_ERROR` |

- `bar.sm` 只同步本地组，见 ISA §2.4。它不单独要求设置 bit0 或 bit1。每组在各自 SM 上独立使用相同的共享地址，跨 SM 依赖仍须通过命令完成等机制解决。镜像任一入口使用 `bar.sync` 时仍按原有规则检查整个镜像。
- **为什么把 bit1/bit3 从"提示"升为"强制"**: 共享内存是**每 SM 私有**的 16KB(ISA §3.2)。跨 SM 的两个 warp 用同一段共享地址,会各写各的 SRAM —— 这不会死锁,而是**静默错数据**,比挂起难查得多。既然 CP 只需一个比较器就能拦住,就应该拦(与 ISA D14 的"可诊断优于未定义"同一原则)。
- **契约失效的后果(必须写明)**: 若驱动漏置(内核实际用了 barrier 而 flags=0),CP 不会拦,barrier 会挂起 —— 这时由 `TIMEOUT_CYCLES` 兜底置 `TIMEOUT`,而不是静默错数据。这正是必须有"超时 + `CP_RESET` 恢复路径"的原因(§7、§9)。
- ISA 只强制 bit0,CMDS 增加 bit1/bit3 是**收紧**而非放宽 ⇒ 不违反 ISA,且 ISA 的 D17 已把 flags 的位定义交给 CMDS。

---

## 6. 其他命令格式

以下每条都遵循 §2.2 的两字头(word0 头 + word1 依赖),参数从 word2 开始。

### 6.1 NOP

```
word0: opcode=0x00, cmd_flags, length_words=N (N ≥ 2)
word1: signal_id / wait_id        ; 通常为 0xFFFF
word2..N-1: 0(填充)
```

用途: ① 队列回绕填充(§2.1);② 调试时在命令流里留占位。`NOP` 的 `wait_id` 同样生效(可当"延迟点"用)。

### 6.2 WRITE_REG

```
word0: opcode=0x01, cmd_flags, length_words=4
word1: signal_id / wait_id
word2: addr[31:0]      ; MMIO 地址,必须落在 0x0000_0000..0x0000_0FFF
word3: value[31:0]
```

- 只允许写 R/W 寄存器;写只读寄存器或不存在的地址 ⇒ `CMD_ERROR`。
  - `CMD_HEAD`(0x08)属于**只读**这一类:它只能由 host 直接写 MMIO 做异常恢复(§7),经 `WRITE_REG` 写 ⇒ `CMD_ERROR`。
    这与 `CMD_TAIL` 的不对称是故意的 —— `CMD_TAIL` 是驱动的**前进指针**(允许在命令流里推进),`CMD_HEAD` 是 CP 的**读取指针**,
    让命令流改它等于让 CP 跳过或重读命令;需要"丢弃未处理命令"用 `CP_RESET`(§7.3)。
- 这是驱动初始化 `CMD_QUEUE_BASE`/`CMD_QUEUE_SIZE`/`SEM_BASE`/`FB_BASE` 的手段(也可以由 host 直接写 MMIO)。
  两条路径**写的目标寄存器完全一样**(同一份状态、同一个寄存器文件),但**错误的报告方式不同**:命令路径有命令可以归属错误,
  所以按 §2.1 的规则报 `CMD_ERROR`(取值非法)或 `ILLEGAL_STATE`(时机不对);host 直写路径没有命令可归属,非法写一律被忽略、寄存器保持原值。
  驱动若关心失败原因,应当走 `WRITE_REG` 命令并检查 `CP_ERROR`。

### 6.3 READ_REG

```
word0: opcode=0x02, cmd_flags, length_words=4
word1: signal_id / wait_id
word2: addr[31:0]      ; MMIO 地址
word3: dst_addr[31:0]  ; 全局内存地址,4B 对齐,不得落在 MMIO 窗口
```

读回宽度固定 32b。用于调试: 驱动可以"把 `SM*_ERROR`/`FAULT_PC` 读到内存里再批量取回",避免每个状态都走一次 MMIO 往返。

### 6.4 LOAD_KERNEL 与内核镜像头

```
word0: opcode=0x03, cmd_flags, length_words=5
word1: signal_id / wait_id
word2: src_addr[31:0]  ; 全局内存里的镜像起始地址,4B 对齐
word3: size_bytes[31:0]; 镜像总字节数 ≤ 16384,且为 4 的倍数
word4: sm_mask[1:0]    ; bit0=SM0, bit1=SM1(非 0)
       reserved[31:2]  ; 必须为 0
```

**内核镜像头**(汇编器输出,CP 在 `LOAD_KERNEL` 时校验):

```
偏移 0 : magic       = 0x5347_4B31   ; "SGK1"
偏移 4 : entry_off                    ; 相对镜像起始的字节偏移,4B 对齐(通常 = 32)
偏移 8 : image_size                   ; 字节,4B 倍数,≤ 16384
偏移 12: image_flags                  ; bit0..bit3 与 §5 的 launch_flags 一一对应
偏移 16: code_crc32                   ; 指令区的 CRC-32
偏移 20: code_size                    ; 指令区字节数(= image_size − entry_off)
偏移 24..31: 保留                     ; 必须为 0
```

CP 的处理:

1. 校验 magic、保留字、`size_bytes` 与 `image_size` 一致且合规、`code_crc32` 相符;任一不符 ⇒ `CMD_ERROR`。
2. 把镜像拷贝到 `sm_mask` 指定的每个 SM 的**非活跃指令 SRAM bank 偏移 0 起**（ISA §2.2，每 bank 16 KiB，共 4096 字）。
3. 记录该 SM 的 `{entry = entry_off, image_flags}` 到内部寄存器组,并置 `SM_KERNEL_MASK` 对应位(§7)。
4. 后续 LAUNCH 使用 `kernel_pc = entry`(或镜像内任意 4B 对齐偏移,§4.1 第 4 条)。

**为什么必须有镜像头**:

- ISA D17 要求"flags 由汇编器从内核元数据写入" ⇒ 必须有"元数据从哪里来、CP 怎么核对"的载体。镜像头把链路闭合: **汇编器写头 → 驱动原样落到内存 → `LOAD_KERNEL` 校验 → LAUNCH 交叉核对**。
- `magic` + `code_crc32` 把"驱动传错指针""镜像只写了一部分""内存被覆盖"这类故障,从运行时的 `ILLEGAL_INSTR`(难定位)提前成 `LOAD_KERNEL` 时的 `CMD_ERROR`(一眼定位)。
- `entry_off` 独立存在(而不是恒为镜像起始)是为了让"头 + 代码 + 未来可能的常量/调试段"能在一个镜像里共存。

其他规则:

- 每个 bank 从偏移 0 开始放一个完整镜像。异步内核运行时允许预加载另一 bank，下一次 LAUNCH 才切换取指 bank。
- `size_bytes > 16384` 触发 `CMD_ERROR`。上限包含镜像头。当前 [RTL 装载路径](../hw/rtl/cp/cp.md#93-流式装载) 支持完整 16 KiB 镜像，32 B 头下最多 4088 条指令。
- 内核里 `ipdom`/`br.simt` 都是 PC 相对的(ISA §4.2)⇒ 镜像**位置无关**,同一份镜像可加载到任意 SM,这也是 `sm_mask` 能按 SM 独立加载的前提。
- CP `BUSY`(有 kernel 正在跑)时执行 `LOAD_KERNEL` ⇒ `ILLEGAL_STATE`(不能一边取指一边改它脚下的 SRAM)。

### 6.5 FENCE

```
word0: opcode=0x05, cmd_flags, length_words=2
word1: signal_id / wait_id
```

语义(**精确版**): FENCE 完成时保证

1. 此前**所有已分发**的命令(LAUNCH、2D、GEMM、内存搬运)都已到达各自的完成条件;
2. 各 SM 的写缓冲已冲刷、2D 引擎的 ROP 写已完成(§10.3);
3. 上述顺序对 host 可见(host 通过 `CMD_HEAD` 与该命令的 `signal_id` 判定)。

命令粒度的 `FENCE` 与指令粒度的 `bar.sync`/`bar.sm`/`exit` 是两个层次: 后者保证 **SM 内部**的可见性,前者保证**跨引擎**的可见性。

### 6.6 SIGNAL

```
word0: opcode=0x06, cmd_flags, length_words=4
word1: signal_id / wait_id
word2: sem_addr[31:0]  ; 信号量地址,4B 对齐
word3: value[31:0]     ; 写入值
```

写**固定值**(用于驱动初始化与显式事件);"完成计数"式信号量由 §10.2 的 `SEM[id] += 1` 规则负责。

### 6.7 WAIT

```
word0: opcode=0x07, cmd_flags, length_words=4
word1: signal_id / wait_id
word2: sem_addr[31:0]
word3: value[31:0]     ; 等到 SEM >= value
```

**条件是"大于等于"而不是"等于"**: 完成计数可能跳过等值点(例如驱动等 3,而 CP 已把同一信号量加到 4),用 `==` 会永久死等。等待超过 `TIMEOUT_CYCLES` ⇒ `TIMEOUT`。

### 6.8 IRQ

```
word0: opcode=0x08, cmd_flags, length_words=3
word1: signal_id / wait_id
word2: irq_id[7:0]     ; ≤ 7,编码见 §7.4
       reserved[31:8]  ; 必须为 0
```

### 6.9 2D 命令(0x10–0x17)

**完整编码是 GFX.md §3/§4**,本文档只规定 CP 侧的义务:

| opcode | 命令 | `length_words` | GFX.md 出处 |
|---|---|---|---|
| 0x10 | `2D_FILL` | 6 | GFX §4.1 |
| 0x11 | `2D_BLIT` | 9 | GFX §4.2 |
| 0x12 | `2D_DRAW` | 8 | GFX §4.3 |
| 0x13 | `2D_SET_REG` | 4 | GFX §4.4 |
| 0x14 | `2D_FLUSH` | 2 | GFX §4.5 |
| 0x15–0x17 | 保留(已登记未来用途) | ≥ 2 | GFX §4.6 |

- **CP 的义务**:校验 word0 的 `length_words` 与保留位(§2.4)⇒ 按 `length_words` 取走整条命令 ⇒ 原样转交 2D 引擎。
  CP **不解释**参数含义(它不碰帧缓冲,也不需要知道顶点格式);参数/几何校验失败由引擎报 `2D_ERROR`(GFX.md §7.3),
  与 CP 的 `CMD_ERROR` 分开,便于定位是"命令流坏了"还是"绘图请求非法"。
- 2D 引擎读取顶点输出缓冲前,必须等到对应 LAUNCH 完成(用 `wait_id` 指向该 LAUNCH 的 `signal_id`,见 §10.3)。
- `2D_SET_REG`(0x13)是 2D 引擎寄存器的唯一合法写入路径(与 `WRITE_REG` 的区别: 它进 2D 引擎的寄存器空间);
  引擎寄存器表见 GFX.md §3,其中 `FB_WIDTH/HEIGHT/STRIDE/FORMAT` 必须在任何 2D 命令之前写好。
- 可见性:2D 引擎与 shader 核之间没有缓存一致性(§10.3),所以"顶点写完"与"帧缓冲写完"都靠"命令完成 + `FENCE`"。
- `2D_STATUS`/`2D_ERROR`(§7 的 MMIO `0x68`/`0x6C`)是引擎状态与错误的唯一可观测位置;完成且无错 ⇒ `IRQ_2D_DONE`(§7.4)。

### 6.10 PARAMS(参数块写入常量区)

```
word0: opcode=0x09, cmd_flags, length_words=4+N
word1: signal_id / wait_id
word2: dst_off[15:0]     ; 相对常量区基址的字节偏移,4B 对齐,< 4096
       reserved[31:16]   ; 必须为 0
word3: N[15:0]           ; 参数字数,1 ≤ N ≤ 256
       reserved[31:16]   ; 必须为 0
word4..4+N-1: 参数(32b 字,按序写入 0x0200_0000 + dst_off)
```

- CP 把这 N 个字写进常量区(ISA §3.4 的默认基址 `0x0200_0000`)。
- 当前内核用 `lui r9, CONST_BASE_HI` 取得构建时的常量区基址。驱动必须等使用同一参数区的前一个内核完成后再覆盖它。
- 与 ISA 的关系: ISA 说参数走常量内存(ISA §3.4/D8),并没有规定"由谁写"。驱动直接写是合法路径(单内核场景最简单);`PARAMS` 是并流场景的补充路径,两条路径的基址与布局完全一致。

### 6.11 GEMM(矩阵引擎,opcode 0x18)

**后端范围**　C++ 模型执行标量 GEMM。仿真 SoC 默认启用[8×8 阵列](../hw/rtl/tensor/README.md)。CP 转发命令头及 word2–15，共 14 个载荷字。设置 `HAS_GEMM=0` 时，CP 在分派前返回 `CMD_ERROR`。SM 的 `matmul.S` 仍走 FP32 指令路径。

命令本体就是 **16 字(64B)的内联描述符**(也正好落在"驱动把每条命令填充到 64B 边界"的约定上,SPEC §2;CP 不需要额外指针解引用):

```
word0 : opcode=0x18, cmd_flags, length_words=16
word1 : signal_id / wait_id
word2 : A_addr[31:0]      ; 全局基址, 16B 对齐
word3 : B_addr[31:0]      ; 全局基址, 16B 对齐
word4 : C_addr[31:0]      ; 全局基址, 16B 对齐
word5 : M[15:0] | N[31:16]        ; 1 ≤ M,N ≤ 4096
word6 : K[15:0] | k_tile[31:16]   ; 1 ≤ K ≤ 4096;k_tile=0 ⇒ 引擎自动选
word7 : lda[15:0] | ldb[31:16]    ; 行跨距, 以元素为单位(0 = 紧凑)
word8 : ldc[15:0] | m_tile[31:16] ; ldc=0 ⇒ 紧凑;m_tile=0 ⇒ 自动
word9 : dtype[7:0] | flags[15:8]  ; v1 编码器将高 16 位清零
        ; v1 仅 dtype=0，有符号 INT8 输入，INT32 累加与写回
        ; flags bit0 = C_ACCUM(C = A×B + C, 而非覆盖)
        ;       bit1 = B_TRANSPOSED(逻辑 B[K,N] 按 N 行 K 列存放)
        ;       bit2 = REQUANT(启用输出重量化, 用 word11/word12)
word10: zp_a[7:0] | zp_b[15:8]    ; 非对称量化的零点;reserved[31:16] 必须为 0
word11: requant_scale[31:0]       ; FP32 位型, 输出重量化乘数
word12: requant_shift[7:0]        ; 右移位数;reserved[31:8] 必须为 0
word13: 保留                      ; 必须为 0(给分块策略留位)
word14: 保留                      ; 必须为 0(给后续量化留位)
word15: 保留                      ; 必须为 0
```

**语义与完成条件**(与 LAUNCH 一致,见 §10.1):

- CP 将描述符交给引擎，分块与缓冲是引擎内部实现细节。当前标量模型忽略分块提示。
- 完成判据: `GEMM_STATUS.DONE=1` 且 `GEMM_STATUS.BUSY=0` 且 `GEMM_ERROR=0`(§7);
- 完成且无错,且 `signal_id != 0xFFFF` ⇒ `SEM[signal_id] += 1`;出错 ⇒ 置 `CP_ERROR`、**不写信号量**、置 IRQ(依赖它的命令不执行);
- **上游依赖**: `wait_id` 可以指向某个 LAUNCH 的 `signal_id` —— 这就是"多引擎并发 + 信号量依赖"的落地形式(例如"顶点算完再跑 GEMM");CP 本身仍是 in-order 分发,不会同时跑两个 GEMM;
- 引擎与 shader 核之间**没有缓存一致性**(SPEC §2 与 CMDS §10.3 的架构约定),跨引擎可见性全靠"完成 + `FENCE`"(§10.3);
- 引擎忙时再发 GEMM ⇒ 排队;`CP_RESET` 必须同时复位引擎(§7.3)。

**跨距与量化**　A 以 M 行 K 列存储。B 默认 K 行 N 列，转置布局按 N 行 K 列。C 为 M 行 N 列。非零 lda、ldb、ldc 至少为每行的元素数，0 代表紧凑。C 的步长单位是 INT32 元素，换算成字节需乘 4。

[RTL 译码](../hw/rtl/cp/cmd_decode.sv) 与 [C++ 模型](../sim/simulator/src/cp.cpp) 都检查 word10 的高 16 位、word12 的高 24 位和 word13–15 为零。word10 低 16 位保存两个零点，C++ 各按无符号字节取出，先减零点再相乘。置 `REQUANT` 时两端均报 `CMD_ERROR`。未置位时 C++ 不使用 word11 与 word12 的 shift。RTL 阵列要求 word10–12 全零。通过结构检查的非零零点、比例或移位由引擎拒绝，`GEMM_ERROR=1`，CP 报 `ENGINE_FAULT`。读写错误分别为 2 和 3。

**分块和累加**　RTL 使用至多 8×8 的输出块，忽略分块提示。M=1、`B_TRANSPOSED=1`、K 为 8 的倍数且两输入行跨度均为 4 B 的倍数时，默认按 8 路点积执行。合并读突发与 GEMV 均由引擎内部选择，无需修改命令头、标志或布局。引擎内部按 K 分段，跨段保留部分和，最终仅写回有效元素。`C_ACCUM` 只在整个点积上加一次旧 C。两端均保留低 32 位。若软件用多条命令分 K，首条覆盖，后续开启 `C_ACCUM`，沿用整行比例，全部结束后再还原和加偏置。

**传输并行**　转置 B 的段基址、实际行跨度与段长均按 8 B 对齐时，外积和 GEMV 均可使用 64 位读通道。GEMV 符合[写回重叠条件](../hw/rtl/tensor/README.md)时，上一块的写响应与下一块的读数据可以交错。软件仍以最后一笔写成功且命令完成作为结果可见的依据。失败后已经提交的输出可能只覆盖 C 的一部分。

**TinyGPT 首版导出约定**　`dtype=0`，权重按输出通道排布，置 `B_TRANSPOSED`，word9 为 `0x00000200`。若累加部分和则为 `0x00000300`。自动分块，word10–15 清零，行比例和偏置在命令外处理。负例见 [SoC 测试](../tb/tests/tensor/test_soc_gemm.py)。详情见 [数值约定](TINYGPT.md#4-投影和数值约定)。
---

### 6.12 3D 命令(0x1A–0x1C)

**完整编码是 GFX.md §10**,本文档只规定 CP 侧的义务:

| opcode | 命令 | `length_words` | GFX.md 出处 |
|---|---|---|---|
| 0x1A | `3D_SET_REG` | 4 | GFX §10.4.1 |
| 0x1B | `3D_CLEAR` | 6 | GFX §10.4.2 |
| 0x1C | `3D_DRAW` | 8 | GFX §10.4.3 |

- **CP 的义务与 2D 完全相同**:校验 `length_words` 与保留位(§2.4)⇒ 取走整条命令 ⇒ 原样转交 3D 引擎;
  参数/几何/寄存器校验失败由引擎报 `3D_ERROR`(GFX.md §10.7),CP 侧只置 `CP_ERROR = ENGINE_FAULT`。
- **3D 是模拟器侧的扩展**:`hw/rtl` 的 CP 译码里 `0x1A–0x1C` 目前仍是保留区,`0x70/0x74` 与
  `IRQ_3D_DONE` 也只在模拟器的 MMIO 表里。RTL 落地时要同步 §2.4/§7/§7.4 三张表(GFX.md §10.9)。
- 顶点缓冲由驱动/内核写在 DDR 或显存里;`3D_DRAW` 之前完成写它的 LAUNCH,可用 `wait_id`(§10.3)。
- 2D 与 3D 的引擎寄存器是**各自一份**(`2D_SET_REG` vs `3D_SET_REG`),互不影响;两个引擎可以并列使用。
- 完成判据 `3D_STATUS.DONE=1 && BUSY=0 && 3D_ERROR=0`,无错 ⇒ `IRQ_3D_DONE`(§7.4)且 `SEM[signal_id] += 1`。

## 7. MMIO 寄存器映射

**基址 `0x0000_0000`**(地址归属的权威是 `SPEC.md` §2;窗口大小 4KB)。

| 偏移 | 名称 | 读写 | 说明 |
|---|---|---|---|
| 0x00 | CP_STATUS | R | bit0 IDLE,bit1 BUSY,bit2 ERROR |
| 0x04 | CP_ERROR | R / 写任意值清零 | 错误码,见 §8.1 |
| 0x08 | CMD_HEAD | R(host 写仅用于异常恢复;**命令流不可写**) | CP 已处理的命令位置。host 写入值必须落在 `[CMD_QUEUE_BASE, +CMD_QUEUE_SIZE)` 且 4B 对齐,否则该写被忽略(值不变);经 `WRITE_REG` 命令写 ⇒ `CMD_ERROR`(§6.2 的只读寄存器规则)。要"丢弃未处理命令"请用 `CP_RESET`(§7.3) |
| 0x0C | CMD_TAIL | R/W | 驱动写入的命令边界 |
| 0x10 | DOORBELL | W | 写任意值提示 CP 取命令 |
| 0x14 | IRQ_STATUS | R / 写任意值清零 | 中断状态,位定义见 §7.4 |
| 0x18 | IRQ_ENABLE | R/W | 中断使能,位定义同 IRQ_STATUS |
| 0x1C | SM_DONE | R | bit0=SM0_DONE,bit1=SM1_DONE(§7.1) |
| 0x20 | SM0_ERROR | R / 写任意值清零 | SM0 错误码,见 §8.2 |
| 0x24 | SM1_ERROR | R / 写任意值清零 | SM1 错误码,见 §8.2 |
| 0x28 | SEM_BASE | R/W | 信号量区基址(§10.2) |
| 0x2C | CMD_QUEUE_BASE | R/W | 命令队列基址,默认 `0x0100_0000`;写须 4B 对齐且 ≥ `0x0000_1000`(MMIO 窗口外),否则忽略 |
| 0x30 | CMD_QUEUE_SIZE | R/W | 命令队列字节数,默认 4096;写须 **≥ 8 且为 8 的倍数**(§2.1),否则忽略 |
| 0x34 | CONST_BASE | R | 常量区基址，构建默认值 `0x0200_0000`(ISA §3.4) |
| 0x38 | FB_BASE | R/W | 帧缓冲基址,复位值 `0x1000_0000`(**可配置**;尺寸/格式是 2D 引擎寄存器,见 GFX.md §3) |
| 0x3C | DDR_BASE | R | DDR 基址,固定 `0x8000_0000` |
| 0x40 | CP_RESET | W | 写 1: 复位 CP 状态机与全部错误/中断状态(§7.3) |
| 0x44 | TIMEOUT_CYCLES | R/W | 等待超时门限,复位值 `0x10_0000`(≈5ms @200MHz) |
| 0x48 | SM_KERNEL_MASK | R | bit0/bit1: 对应 SM 的指令 SRAM 里有有效镜像(§6.4) |
| 0x4C | SM0_FAULT_PC | R | SM0 出错时的 PC(定位到具体指令) |
| 0x50 | SM1_FAULT_PC | R | SM1 出错时的 PC |
| 0x54–0x5F | 保留 | — | 未来扩展 |
| 0x60 | GEMM_STATUS | R | bit0 BUSY,bit1 DONE,bit2 ERROR(引擎完成判据见 §6.11) |
| 0x64 | GEMM_ERROR | R / 写任意值清零 | 矩阵引擎错误码，host 写产生 `eng_err_clr[1]` |
| 0x68 | 2D_STATUS | R | bit0 BUSY,bit1 DONE,bit2 ERROR(GFX.md §7.2) |
| 0x6C | 2D_ERROR | R / 写任意值清零 | 2D 引擎错误码,枚举见 GFX.md §7.3 |
| 0x70 | 3D_STATUS | R | bit0 BUSY,bit1 DONE,bit2 ERROR(GFX.md §10.6) |
| 0x74 | 3D_ERROR | R / 写任意值清零 | 3D 引擎错误码,枚举见 GFX.md §10.7 |
| 0x78–0xFF | 保留 | — | 引擎寄存器块(PE 规模/计数器、纹理单元等)待 Phase 5 |

> 这两个寄存器**已实现**(`sim/simulator/2D-engine/gfx2d.cpp`, 经 `Gfx2D::status()/error()` 暴露):
> 完成/错误语义见 GFX.md §7.1/§7.2, 引擎错误码枚举见 GFX.md §7.3。
> 与 `GEMM_STATUS`/`GEMM_ERROR` 是同一约定 —— "引擎完成了/出错了"必须有唯一可观测位置。

**错误/中断寄存器的访问属性是"值编码 + 写任意值清零",不是 W1C 位图**: 它们的取值是枚举(`1=CMD_ERROR`、`2=LAUNCH_REJECT`…),按位图语义"写 1 清 bit0"会把寄存器**又写回 1**,自相矛盾。规则: 寄存器存放**首个错误的值**(§8.3),软件写任意值把它清零。

### 7.1 SM_DONE 位定义

| 位 | 名称 | 说明 |
|---|---|---|
| 0 | SM0_DONE | SM0 的 `warp_alive` 位图全 0(ISA §2.2) |
| 1 | SM1_DONE | SM1 的 `warp_alive` 位图全 0 |
| 2..31 | 保留 | 0 |

- 语义是"**该 SM 当前没有活跃 warp**",不等于"某个 kernel 完成了"。所谓"kernel 完成"由 CP 内部状态(已分发 + 涉及 SM 全 DONE + 无错误)判定,不要只看这一位。
- **清除时机**: CP 在分发 LAUNCH 时清 `warp_alive`/`SM_DONE`(§4.3);host 只读。

### 7.2 内存映射总表(权威 = SPEC.md §2,本表是它的详版)

| 地址范围 | 用途 | 来源 |
|---|---|---|
| `0x0000_0000` – `0x0000_0FFF` | CP / 各引擎 MMIO(本表 §7) | SPEC §2 |
| `0x0100_0000` | 命令队列(环形,`CMD_QUEUE_BASE` 默认值;大小 `CMD_QUEUE_SIZE` 默认 4096B,须 ≥8 且为 8 的倍数,§2.1) | SPEC §2 |
| `0x0200_0000` – `0x0200_0FFF` | **常量区**: 内核参数块。汇编时解析 `CONST_BASE_HI` | ISA §3.4 |
| `0x0200_1000` – `0x0200_7FFF` | **内核镜像区**: `LOAD_KERNEL` 的 `src_addr` 取这里(每个镜像 ≤ 16KB) | 本文档 §6.4 |
| `0x0300_0000` 起 | 信号量区(`SEM_BASE`,槽位 `id*4`,`id ≤ 255`) | 本文档 §10.2 |
| `0x1000_0000` | 帧缓冲(基址可配置: `FB_BASE`) | SPEC §2 |
| `0x8000_0000` | 外部 DDR(上板) | SPEC §2 |
| 其他 | 由驱动分配(顶点缓冲、纹理、信号量区…) | 驱动契约 |

- 常量区与镜像区共处 `0x0200_0000` 一段,只有靠**子布局**才能同时成立: 常量块占前 4KB,镜像从 `+0x1000` 起
  (ISA §3.4 要求常量区在基址最低处,内核从基址 +0 开始读参数)。
- **常量区的并发约束**: 因为内核用立即数硬编码了基址,`0x0200_0000` 同一时刻只能承载**一个**内核的参数块。顺序执行的 LAUNCH 靠 `PARAMS` 或驱动写保证正确;若将来要并发多个 shader kernel,需要 ISA 侧提供"参数块基址"(例如 LAUNCH 时写入一个基址寄存器),列入 §13。

**清错接线**　默认映射来自 [共享配置](CONFIG.md)。[cp_regs.sv](../hw/rtl/cp/cp_regs.sv) 为 host 直写 `GEMM_ERROR` 和 `2D_ERROR` 分别产生 `eng_err_clr[1]` 和 `[0]`。[SoC](../sim/run-sim/rtl/gpu_system.sv) 将 `[0]` 接到 2D、`[1]` 接到 GEMM。见 [错误注入结果](GFX.md#72-状态寄存器)。清除引擎错误后按下节复位 CP。

### 7.3 复位与恢复(`CP_RESET`,偏移 0x40)

写 1 后:

1. CP 状态机回到 `IDLE`;
2. 清 `CP_ERROR`、`IRQ_STATUS`,并把 `CMD_HEAD` 置为 `CMD_TAIL`(丢弃未处理命令);
3. 清各 SM 的 `SM*_ERROR`、`SM*_FAULT_PC`,并清空 `warp_alive`(于是 `SM_DONE` 变为"无活跃 warp");
4. 清 `SM_KERNEL_MASK` —— **镜像视为失效**,驱动必须重新 `LOAD_KERNEL` 才能 LAUNCH;
5. **复位引擎**(清 `GEMM_STATUS.BUSY`/`GEMM_ERROR`,丢弃未完成的 GEMM,§6.11;清 `2D_STATUS`/`2D_ERROR`、
   丢弃未落盘的像素与全部 2D 寄存器,GFX.md §7);
6. 保持 `CMD_QUEUE_*`、`SEM_BASE`、`FB_BASE` 等配置寄存器不变(方便重新提交)。

- 恢复前先读取 `CP_ERROR`、`SM*_FAULT_PC` 和 `SM*_ERROR`。向错误寄存器写任意值可清除诊断状态，停机的 SM 仍需要 `CP_RESET`。复位后重新 `LOAD_KERNEL` 并提交命令。
- 仿真 SoC 同步复位 SM、2D、仲裁器和本地双口 RAM 的事务状态。已写入的 RAM 数据保留，未完成的操作可能只写入一部分。接外部 DDR 时需在复位前排空已接受的事务，或隔离旧响应。
- `TIMEOUT_CYCLES` 用于同步完成等待、轮询判定和异步监视。内存响应、引擎接收握手和镜像装载完成没有同样的超时保护。驱动还应限制等待时间，必要时记录现场并按本节恢复。

### 7.4 中断编号

| irq_id / 位 | 名称 | 触发条件 |
|---|---|---|
| 0 | IRQ_CP_ERROR | `CP_ERROR` 被置位 |
| 1 | IRQ_CMD_DONE | 命令带 `IRQ_ON_DONE`(§2.3) |
| 2 | IRQ_LAUNCH_DONE | 某个 LAUNCH 无错完成 |
| 3 | IRQ_2D_DONE | 某个 2D 命令完成 |
| 4 | IRQ_GEMM_DONE | 某个矩阵引擎命令完成 |
| 5 | IRQ_3D_DONE | 某个 3D 命令完成 |
| 6–7 | 保留 | 未来扩展 |

`IRQ_ENABLE` 的位与该表一一对应;`IRQ_STATUS` 记录已发生的中断(写任意值清零)。

---

## 8. 错误码定义

### 8.1 CP_ERROR 编码(`CP_ERROR` 取值)

| 值 | 名称 | 触发条件 |
|---|---|---|
| 0 | NO_ERROR | 无错误 |
| 1 | CMD_ERROR | 命令长度/保留位错、镜像头非法、CRC 不符、参数越界(§2.4、§4.1、§6.4) |
| 2 | LAUNCH_REJECT | `USES_BARRIER`/`USES_SHARED`/`REQUIRES_SINGLE_SM` 与 `num_warps ≥ 5` 冲突(§5) |
| 3 | BUS_ERROR | AXI 总线错误(命令队列读取、镜像加载、MMIO 访问失败) |
| 4 | TIMEOUT | 等待信号量或 `SM_DONE` 超过 `TIMEOUT_CYCLES` |
| 5 | ILLEGAL_STATE | CP 状态机非法转移(如 kernel 运行中做 `LOAD_KERNEL`) |
| 6 | STALE_SM_ERROR | LAUNCH 时涉及的 SM 仍有未清除的错误码(§4.1 第 2 条) |
| 7 | SM_FAULT | **SM 架构错误导致 kernel 失败**: §4.3/§8.3.1 要求"任一 SM 出错 ⇒ 置 `CP_ERROR`", 而 SM 自己的错误码在 `SM*_ERROR`(§8.2)。这一项是"CP 侧知道 kernel 失败了"的标记, 定位仍要看 `SM*_ERROR` + `SM*_FAULT_PC` |
| 8 | ENGINE_FAULT | **引擎命令失败**(2D/3D/GEMM 报错)。细节在引擎自己的错误寄存器(`2D_ERROR`/`3D_ERROR`/`GEMM_ERROR`),CP 只标记"有引擎失败过"。与 `SM_FAULT`(值 7)对称 |
| 9–15 | 保留 | 未来扩展 |

- 字段宽度: 寄存器是 32 位、**取值编码(枚举)而不是位图**;上表 0..15 是全部已定义/保留取值,其余位恒 0。
- 编码方式是**枚举**而不是位图: CP 是停机语义,一次只需要记住"第一个错误";位图只会让"多个错误同时发生"的语义复杂化。

### 8.2 SM 错误码编码(`SM0_ERROR` / `SM1_ERROR`)

每 SM 一个错误码寄存器,与 ISA §2.6 逐条对应:

| 值 | 名称 | 触发条件(ISA §2.6) |
|---|---|---|
| 0 | NO_ERROR | 无错误 |
| 1 | ILLEGAL_INSTR | 未定义 opcode / 保留字段非 0 / 非法 funct 组合 |
| 2 | SIMT_OVF | 压栈时栈深已达 8 |
| 3 | BAD_ALIGN | ld/st 地址 `[1:0] != 0` |
| 4 | BAR_DIVERGENT | `bar.sync` 或 `bar.sm` 时 `active_mask != 8'hFF` 或 SIMT 栈非空 |
| 5 | ERR_NO_RECOV | 发散时 recov 有效位为 0 |
| 6 | MMIO_ACCESS | **内核访问了 MMIO 窗口**: MMIO 属于 CP/各引擎(§7), shader 不该碰它。放行等于允许内核误写 `CP_RESET`/`DOORBELL`, 比报错难查一个数量级(ISA D14) |
| 7 | NO_MEM_REGION | 访存地址不在 §7.2 映射总表的任何区内(驱动自分配缓冲属正常, 只有越界才报) |
| 8 | INTERNAL | 参考模型自身的一致性检查失败 |
| 9 | BUS_ERROR | SM 全局访存收到非 OKAY 的 AXI R 或 B 响应。CP 将本次执行报告为 `SM_FAULT` |
| 10–15 | 保留 | 未来扩展 |

- ISA §2.6 表里的 `LAUNCH_REJECT` **不进这张表**: 它由 CP 在分发前判定(§4.1 第 7 条),永远不会写进 SM 寄存器。参考模型若把它当 SM 错误码,会去找一个永远不存在的值。
- `SM*_FAULT_PC` 记录出错指令的 PC。读突发中任一拍失败，整次 load 取消写回。延迟写响应可能对应多条已合并的 store，无法唯一定位 PC，故用 `0xFFFFFFFF` 表示。写失败优先于屏障放行和退出成功。

### 8.3 错误处理流程

1. 错误发生时: 该 SM 停止取指(ISA §2.6),错误码写入 `SM*_ERROR`,`FAULT_PC` 记录现场;CP 置 `CP_ERROR`(若尚未置位)、置 IRQ,进入 `ERROR` 态。
2. **首个错误保留**: 寄存器在软件清除前不被后续错误覆盖 —— 否则真正的根因会被后续的连锁错误(超时、总线错误)冲掉,调试变成猜谜。
3. 处于错误态的 kernel: 视为失败,**不写信号量**(依赖它的 2D/GEMM 命令不会执行),ISA §2.5 的"错误状态不算完成"由此落地。
4. host 处理: 读 `SM*_ERROR` + `SM*_FAULT_PC` + `CP_ERROR` → 修问题 → 写 `CP_RESET` → 重新 `LOAD_KERNEL` → 重新提交。

---

## 9. CP 状态机与复位

下图按功能合并状态。完整 RTL 状态见 [CP 设计说明](../hw/rtl/cp/cp.md)。

```text
IDLE ──收到门铃且队列非空──► 取命令 ──► 校验 ──► 检查 wait_id
                              ▲                      │
                              │                      ▼
                              │            按顺序执行或分派
                              │              ├─ 同步，等完成并按需更新信号量
                              │              └─ 异步，分派后由监视器跟踪
                              │                      │
                              └── 队列非空 ◄── 推进 HEAD ── 队列空 ──► IDLE
错误或超时 ──► ST_ERR ──主机写 CP_RESET──► IDLE
```

- CP 按队列顺序分派。异步 LAUNCH 和异步 2D 可以重叠，完成时分别更新信号量和中断。依赖与阻塞点见 §4.3 和 §4.4。
- `DOORBELL` 提示 CP 处理已发布的命令。主机先写命令和 `CMD_TAIL`，再敲门。`CMD_HEAD == CMD_TAIL` 只说明队列里没有待取命令。异步任务尚未完成时，即使主状态机回到 `ST_IDLE`，`CP_STATUS.IDLE` 仍为 0。
- 发生错误时先读 `CP_ERROR` 和相关引擎状态。同步错误通常能用 HEAD 定位。异步分派已推进 HEAD，需要检查任务记录和完成信号量。单独清除错误码不会退出 `ST_ERR`，恢复见 §7.3。

---

## 10. 完成与同步

### 10.1 LAUNCH 完成

- CP 等所有涉及 SM 的 `SM_DONE` 位为 1(§7.1);
- 若任一 SM 的 `SM*_ERROR != 0` ⇒ 置 `CP_ERROR`,**不写信号量**,置 IRQ;
- 完成且无错: 若 `signal_id != 0xFFFF` ⇒ `SEM[signal_id] += 1`;
- 同步 LAUNCH 在完成后推进 `CMD_HEAD`。异步 LAUNCH 分派后即可推进。后续 2D 命令若要读取该内核的结果，需用 `wait_id`、显式 `WAIT` 或 `FENCE` 建立依赖。

### 10.2 信号量

- 信号量位于全局内存,槽位地址 = `SEM_BASE + id * 4`,`id ∈ 0..255`;命令头里的 `0xFFFF` 表示"无依赖"(§2.2),`0x0100..0xFFFE` 保留。
- 语义分两种,不要混用:
  - **完成计数**(由命令的 `signal_id` 触发): 命令完成时 CP 执行 `SEM[id] += 1`;
  - **显式赋值**(`SIGNAL` 命令): 把指定地址写成指定值(驱动初始化/复位时用)。
- **`WAIT` 命令的等待条件是 `>= value`**(§6.7): 完成计数会跳过等值点,`==` 会死等。
- **命令头 `wait_id` 的判据是 `SEM[id] != 0`**(不是 `>= value` —— 命令头里没有比较值字段): 分发前 CP 读一次,非 0 即放行,为 0 则按 §2.4 的节流周期轮询,直到超时。所以"依赖某条命令完成"必须靠**完成计数**(`signal_id`)把槽位从 0 变成非 0;要等一个具体数值,用 `WAIT` 命令。
- **为什么不需要 atomics**: ISA 明确没有原子指令(D11),但信号量的读-改-写**只由 CP 单点完成**(SM 与 2D 引擎只读),所以命令级同步不受影响。这也是把"信号量写"放在 CP 而不是放在 shader 内核里的原因 —— 内核若要在结束时写信号量,就必须有 atomics。
- 驱动若要"等 kernel K 完成",标准做法是给 K 的 LAUNCH 一个 `signal_id`,再给下游命令一个 `wait_id`;或直接用 `WAIT` 命令等待。

### 10.3 内存可见性(两个层次,别混淆)

| 层次 | 机制 | 保证内容 |
|---|---|---|
| 指令级(SM 内) | `bar.sync` 和 `bar.sm` | 该 warp 之前的 ld/st(共享与全局)对放行后的 lane 可见(ISA §2.4) |
| 指令级(全局) | `exit` | 该 warp 之前的 `st.g` 在 exit 后全局可见(写缓冲冲刷,ISA §2.5) |
| 命令级(跨引擎) | LAUNCH 完成 + `FENCE` | 所有已分发命令到达完成条件、写缓冲冲刷完毕(§6.5) |

- **CP 等到 `SM_DONE` 且无错误之后,才允许 2D 引擎读取顶点输出缓冲** —— 这是"顶点不丢"的唯一依据(不能只看"指令发射完毕",ISA §2.5)。
- 2D 引擎与 shader 核之间没有缓存一致性协议(架构约定: 只有共享内存是 SM 内私有,跨引擎不做硬件相干),所以跨引擎的可见性完全靠"完成 + FENCE"这两条规则。

---

## 11. 与 ISA.md 的接口

| ISA 要求 | ISA 位置 | CMDS.md 实现 |
|---|---|---|
| `LAUNCH {kernel_pc, num_warps, flags}` | ISA §2.2 | §4(word2/word3/word4) |
| `flags[0]=USES_BARRIER`(来自内核元数据) | ISA §2.2、附录 A | §5 bit0、§6.4 镜像头 bit0 |
| barrier 与 `num_warps ≥ 5` 冲突 ⇒ 拒绝 | ISA §2.2、D17 | §4.1 第 7 条、§8.1 值 2 |
| CP 连续打包 warp;槽号 = `wid mod 4` | ISA §2.2 | §4.2 |
| CP 预加载内核到指令 SRAM（每 bank 4096 字） | ISA §2.2 | §6.4 |
| 内核参数走常量内存 `0x0200_0000` | ISA §3.4、D8 | §7.2、§6.10 `PARAMS` |
| 每 SM `warp_alive` → `sm_done` | ISA §2.2、§2.5 | §7.1 |
| CP 等所有涉及 SM 的 `sm_done` | ISA §2.5 | §10.1 |
| 错误码写 MMIO、可读可复位 | ISA §2.6 | §7、§8 |
| 错误态不算完成、不释放信号量 | ISA §2.5 | §4.3、§8.3、§10.1 |
| `exit` 冲刷写缓冲后才算完成 | ISA §2.5、§8 | §10.3 |
| 内核元数据 `{entry, uses_barrier}` | ISA 附录 A、D17 | §6.4 镜像头 + §4.1 第 6 条 |
| 2D 引擎依赖 kernel 完成信号 | ISA §2.5 | §10.2、§12 |

---

## 12. 与 GFX.md 的接口

两文档的分工是**按"层"切**,不是按"谁先写"切:GFX.md 定义 **2D 引擎内部**的一切,CMDS.md 定义 **host/CP 看得到**的一切。

| 内容 | 权威 | CMDS.md 侧 |
|---|---|---|
| `0x10–0x17` 的参数编码与语义 | **GFX.md §4** | §2.4(长度/保留位校验)、§3(列表)、§6.9(CP 义务) |
| 2D 引擎寄存器(帧缓冲几何、裁剪、混合、颜色键、纹理) | **GFX.md §3** | §6.9(`2D_SET_REG` 是唯一写入路径) |
| 顶点格式与屏空间坐标约定 | **GFX.md §2.1** | 只影响顶点缓冲的地址/大小计算,命令接口不变 |
| 帧缓冲格式与几何 | **GFX.md §2.2/§3** | `FB_BASE` 仍在本文档 §7(R/W,复位 `0x1000_0000`);尺寸/格式是引擎寄存器 |
| 完成、依赖、错误 | GFX.md §7 | §10.1(完成判据)、§10.3(可见性)、§7.4(`IRQ_2D_DONE`)、§8.1(`ENGINE_FAULT`) |
| `0x1A–0x1C` 的参数编码与语义、3D 引擎寄存器(深度/视口/剔除) | **GFX.md §10** | §2.4(长度/保留位校验)、§3(列表)、§6.12(CP 义务)、§7(MMIO `0x70/0x74`) |
| 3D 的完成、错误、中断 | GFX.md §10.6/§10.7 | §7.4(`IRQ_3D_DONE`)、§8.1(`ENGINE_FAULT`) |

- **`CP_ERROR` 与 `2D_ERROR` 的分界**:命令流本身的问题(长度、保留位、CRC)⇒ `CP_ERROR = CMD_ERROR`(§8.1);
  绘图请求本身非法(尺寸为 0、越出帧缓冲、格式保留)⇒ 引擎置 `2D_ERROR`,CP 侧只置 `CP_ERROR = ENGINE_FAULT`
  作为"某个引擎失败过"的标记(细节看引擎自己的错误寄存器)。这与 SM 侧的 `SM_FAULT` / `SM*_ERROR` 是同一原则。
- 可见性:2D 引擎与 shader 核之间**没有缓存一致性协议**(§10.3),只有"命令完成 + `FENCE`"两条规则。

---

## 13. 范围与后续工作

当前实现按后端区分。3D 仅在模拟器实现，GEMM 的可用路径见 §6.11，2D 清错接线见 §7.2。

| # | 事项 | 现状 | 依赖 |
|---|---|---|---|
| 1 | GEMM 描述符 `word13..15`、引擎寄存器块与性能计数器 | 命令格式与完成语义已定(§6.11);`0x19` 与 `0x1D–0x1F` 保留，`0x1A–0x1C` 用于模拟器 3D | 矩阵引擎实现 |
| 2 | 多个 shader kernel 并发(参数块基址 + 指令 SRAM 槽位) | 双 I-SRAM bank 已支持"运行 A 时预加载 B";同一时刻仍单 kernel、单参数块;约束见 §6.4 与 §7.2 | ISA 扩展 |
| 3 | 信号量区大小与槽位分配策略 | 接口已定:`SEM_BASE + id*4`,`id ∈ 0..255`(§10.2) | 驱动约定 |
| 4 | 2D 引擎纹理路径与 `0x15–0x17` 三条保留命令 | 保留 opcode 报 `BAD_PARAM`(GFX.md §4.6) | 2D 引擎 v2 |
| 5 | 异步分派 | RTL 支持一项异步 LAUNCH 与一项异步 2D 重叠，运行 A 时可预加载 B。C++ 模型按顺序执行 | 后续调度扩展 |
| 6 | 3D 引擎的 RTL 实现 | 模拟器已实现并验证(GFX.md §10,`0x1A–0x1C`、`0x70/0x74`、`IRQ_3D_DONE`);RTL 的 CP 译码仍是保留区 | RTL 引擎 |

## 14. 总结

- **命令格式**: 32 位字序列;两字通用头(word0 = 长度/标志/opcode,word1 = 依赖关系),参数从 word2 起。§2.4 的校验表是 driver/RTL/参考模型三方共同契约。
- **LAUNCH**: `{kernel_pc, num_warps, flags}`,九条前置检查(§4.1)把 ISA 的三条硬约束(barrier 与 warp 数、连续打包、镜像已加载)全部变成可拒绝的条件。
- **LOAD_KERNEL + 内核镜像头**: 把 ISA D17 的"元数据 → flags"链路闭合;magic/CRC 让加载错误在加载时就暴露。
- **MMIO**: CP 状态/错误/中断、`SM_DONE`/`SM_ERROR`/`FAULT_PC`、队列与信号量配置;错误寄存器是值编码、写任意值清零;`CP_RESET` 提供软件恢复路径。
- **错误**: CP 错误与 SM 错误分离,首个错误保留,错误态停机且不释放信号量;`SM*_FAULT_PC` 定位到指令。
- **同步**: 完成计数式信号量(CP 单点读-改-写,故 ISA 无 atomics 也成立)+ 两层内存可见性(`bar.sync`/`bar.sm`/`exit` 管 SM 内,LAUNCH 完成/`FENCE` 管跨引擎)。

---

## 附录 B: 变更记录

| # | 版本 | 变更摘要 |
|---|---|---|
| 1 | v0.1 → v0.2 | 定死 MMIO 基址、命令队列格式、错误码编码方式、LAUNCH flags 的其余位与 `sm_mask` 语义;`signal_id`/`wait_id` 统一进 word1;命令空间一次划清(含 GEMM 的 `0x18`) |
| 2 | v0.3 | 与 GFX.md 闭环:2D 命令的 `length_words`(6/9/8/4/2)与保留位定死、`2D_STATUS`/`2D_ERROR` 进 MMIO、`CP_ERROR` 增 `ENGINE_FAULT`;清除对已移除的计划文档的功能性依赖;修正指向不存在章节的编号漂移 |
| 3 | v0.4 | `CMD_QUEUE_SIZE` 约束改为"≥8 且 8 的倍数";命令路径与 host 直写路径的错误报告方式分开写;`CMD_HEAD` 收紧为 host-only;补"环形复用 ⇒ 命令之间重新取指"一条;GEMM 命令与 2D 引擎落地回填 |
| 4 | v0.5 | 手册化:跨文档冲突附录与逐条变更理由移至 `docs/HISTORY.md`,§13 改为"范围与后续工作",头部改为读者指引,删去正文里的版本考古叙述;补写 §10.2 里 `wait_id` 的比较判据(`SEM[id] != 0`,此前只在实现里存在) |
| 5 | v0.6 | 实现回填两处,规则本身不变:① CP 按 §4.2 把**每个 SM** 的 `launch_warps` 封顶到 4(`num_warps ≥ 5` 时两个 SM 各 4),此前直接把 `num_warps` 发给每个 SM;② SM 的 `wmov` 返回**全局** `wid`(SM1 基址 = 4),与 §4.2 的"SM1 拿 wid 4..7、槽号 = `wid mod 4`"一致。
| 6 | v0.7 | 命令环允许带缓存:§2.1 的"必须在命令之间重新从内存取指"改为"可以缓存,但必须在 `CP_RESET` / 写 `DOORBELL` / 写 `CMD_HEAD`、`CMD_TAIL`、`CMD_QUEUE_BASE`、`CMD_QUEUE_SIZE` 时整片失效"。驱动侧的可执行约定不变:改写已消费区域后必须写一次 `TAIL` 或 `DOORBELL`。 |
| 7 | v0.8 | 预取上界澄清:CP 的命令预取以**命令环末尾**为界,允许读进 `tail` 之后尚未发布的行(失效集合保证看不到旧字节);命中/缺失的拍数与时序口径见 `hw/rtl/cp/cp.md` §2.3、§14 |
| 8 | v0.9 | §2.1 的缓存失效从"整片"细化到"按范围":写 `CMD_TAIL` 只失效新发布的那一段,`DOORBELL` 就地重发布时失效活跃区,只有搬动整个读区域的动作与 `CP_RESET` 才整片失效;发布事件同时触发缓存**主动预取**新区域(可越过 `tail` 走到环尾)。命中率因此不再被门铃打冷 |
| 9 | v0.10 | 新增 3D 引擎:`0x19–0x1F` 拆为 `0x1A–0x1C`(3D_SET_REG/CLEAR/DRAW,长度 4/6/8)+ 两段保留;MMIO 增 `3D_STATUS 0x70`/`3D_ERROR 0x74`;中断位 5 定名 `IRQ_3D_DONE`;§8.1 的 `ENGINE_FAULT` 覆盖 3D。语义与编码权威在 GFX.md §10 |
| 10 | v0.11 | §4.2 明确 SM1 有效槽数。§7.3、§8.2 规定先读现场再复位，以及 SM 总线错误码 9 和延迟写的 PC。 |
| 11 | v0.12 | 区分通用 GEMM 描述符与对称量化导出约定，补充后端支持范围、清错位序、镜像边界、异步完成语义和地址配置。 |
| 12 | v0.13 | §6.11 与 §7 明确单 MAC 的对称量化范围、三类引擎错误与独立清错位。 |
| 13 | v0.14 | §2.1 说明环末地址与已回卷 TAIL。§6.11 记录 8×8 阵列、K 分段与累加溢出行为，描述符不变。 |
| 14 | v0.15 | §6.11 增加自动 GEMV 模式的选择条件。 |
| 15 | v0.16 | §5 区分 SM 局部屏障与 kernel 级共享需求。CP 校验逻辑保持原样。 |

> 每条改动的理由、被否决的方案与跨文档冲突的处置过程见 `docs/HISTORY.md`;逐条提交记录见 `git log`。

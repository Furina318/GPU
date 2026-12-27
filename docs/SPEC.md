# SPEC.md —— SimpleGPU 系统规格与模块接口

版本 0.33 · 关联文档:`ISA.md`(Shader 核)/ `CMDS.md`(命令集)/ `GFX.md`(2D/3D 引擎)· 变更记录见 [附录 A](#附录-a变更记录)

> **读者指引**
>
> | 你要做的事 | 读 |
> |---|---|
> | 接总线 / 连模块(信号级) | §3 四个模块的端口表 + 契约(`hw/rtl/` 里的实现按它写) |
> | 判断"这个地址/这件事归谁管" | §2 地址空间(唯一权威)+ §5 文档权威归属表 |
> | 知道"哪部分还没做" | §7 待定项登记 |
> | 跑起来看效果 | 仓库根 `README.md` 的"快速开始" |

---

## 1. 系统组成

一台**固定功能 + 可编程**混合的简单 GPU:一个命令处理器(CP)、两个 SIMT 着色器核(SM)、
一个 8×8 INT8 矩阵引擎、一个 2D 引擎（RTL 支持 SET_REG、FILL、BLIT、DRAW、FLUSH）、一个 3D 引擎（当前仅参考模型），共享一套内存子系统与 host 接口（MMIO + 命令环）。

```
        host(driver)
           │  MMIO 写(门铃/队列指针)          ▲ 读(状态/错误/计数)
           ▼                                 │
   ┌───────────────────────────────────────────────────────────┐
   │ CP  命令处理器                                             │
   │  · 从命令环取命令 → 校验(CMDS §2.4 表)→ 执行/分发                 │
   │  · 依赖与完成: 信号量 SEM[id]、SM_DONE、超时与复位           │
   └───┬───────────────┬───────────────┬───────────────┬───────┘
       │ LAUNCH        │ GEMM 描述符   │ 2D 命令        │ LOAD_KERNEL
       ▼               ▼               ▼               ▼
  ┌─────────┐    ┌───────────┐   ┌───────────┐    ┌──────────────┐
  │ SM0/SM1 │    │ 矩阵引擎   │   │ 2D 引擎   │    │ 指令 SRAM    │
  │ 4 warp  │    │ 规划，未接 │   │ 光栅/填充 │    │ 2×16 KiB/SM  │
  │ ×8 lane │    │ (INT8)    │   │ 混合/搬运 │    │ 4096 字/bank │
  └────┬────┘    └─────┬─────┘   └─────┬─────┘    └──────────────┘
       │               │               │
       └───────────────┴───────────────┘
                       ▼
        ┌──────────────────────────────────────┐
        │ 内存子系统: AXI4-Lite(MMIO) + AXI4    │
        │ 主口(DDR/帧缓冲)+ 写合并缓冲           │
        └──────────────────────────────────────┘
```

> 3D 引擎（模型）与 2D 并列，命令同样走 `engine_cmd`（`0x1A–0x1C`），状态在 MMIO `0x70`/`0x74`；
> 图中未单独画分支，接口见 §3.6。

| 模块 | 职责 | 规格出处 | 参考模型(已有) |
|---|---|---|---|
| **CP** | 命令环取指/校验/分发、依赖(信号量)、完成判定、超时与复位 | `CMDS.md` | `sim/simulator/src/cp.cpp` |
| **SM ×2** | 取指/译码/发射(FGMT)、lane 数据通路、谓词、SIMT 栈、访存合并、共享内存、barrier、错误停机 | `ISA.md` | `sim/simulator/shader/{exec,inst,decode,regfie,trace}.cpp` |
| **FPU**(在 SM 内) | RV32F 语义的加法/乘法/融合乘加/比较/转换,以及 `fdiv`/`fsqrt`;`fdiv`/`fsqrt` 复用 `fdiv.v`/`fsqrt.v`,默认每 SM 两个除法槽（可配四个）、一个开方槽。可选独立加减通路 | `ISA.md` §3.3/§5.2 | `shader/inst.cpp`(`fp_r`/`fp_fma`) |
| **矩阵引擎** | `C = A×B (+C)`,INT8→INT32,重量化(待定) | `CMDS.md` §6.11 | [8×8 RTL](../hw/rtl/tensor/README.md) 和 `sim/simulator/src/cp.cpp` |
| **2D 引擎** | 填充/位块传送/三角形光栅化/混合/ROP 写缓冲;RTL 最小版做 FILL/BLIT/DRAW/SET_REG/FLUSH(含目标读+混合) | `GFX.md` §1–§9 | `sim/simulator/2D-engine/gfx2d.cpp` + **独立 Python 参考模型** `sim/simulator/tests/gfx2d_ref.py`;RTL `hw/rtl/gfx2d/` |
| **3D 引擎**（模型） | 齐次顶点 → 透视除法/视口/背面剔除/深度/透视校正；`0x1A–0x1C` | `GFX.md` §10 | `sim/simulator/3D-engine/gfx3d.cpp` + **独立 Python 参考模型** `sim/simulator/tests/gfx3d_ref.py`；RTL 未实现（§3.6） |
| **内存子系统** | MMIO 从口、DDR/帧缓冲主口、写合并缓冲 | --- | `sim/simulator/src/memory.cpp` |
| **host 接口** | MMIO 寄存器表 + 命令环 + 信号量区 | `CMDS.md` §2/§7/§10 | 同上 |

---

## 2. 地址空间与归属

本节规定全局地址用途。默认值由 [defines.vh](../hw/rtl/defines.vh) 导出，修改流程见 [配置指南](CONFIG.md)。表中两端地址均包含在区间内。RTL 的 `MMIO_END=0x1000` 是不包含的上界。寄存器访问规则见 CMDS.md §7。

| 区间 | 大小 | 用途 | 谁访问 |
|---|---|---|---|
| `0x0000_0000`–`0x0000_0FFF` | 4KB | MMIO:CP/各引擎寄存器 | host(R/W)、CP 内部 |
| `0x0100_0000`–`0x0100_0FFF` | 4KB(默认) | 命令环(环形,`CMD_QUEUE_BASE/SIZE`) | host 写、CP 读 |
| `0x0200_0000`–`0x0200_0FFF` | 4KB | **常量区**:内核参数(基址在汇编时确定) | host / `PARAMS` 写、内核读 |
| `0x0200_1000`–`0x0200_7FFF` | 28KB | 内核镜像区(`LOAD_KERNEL` 的源) | host 写、CP 读 |
| `0x0300_0000`–`0x03FF_FFFF` | 16 MiB 译码窗口 | 信号量区(`SEM_BASE`,槽位 `id*4`,`id ≤ 255`) | CP 读改写、驱动读写 |
| `0x1000_0000` 起 | 见下 | **帧缓冲**(`FB_BASE`,R/W 可配置) | SM 写、2D/3D 引擎读写、host 读 |
| `0x8000_0000` 起 | — | 外部 DDR(上板) | 所有主口 |
| 映射空洞 | — | 内核访问触发 RTL 的 `NO_MEM_REGION` | 模拟器可用 `--strict-mem` 检查未知区 |

默认仿真 SoC 将 CP、两个 SM 和矩阵引擎接到 32 位 A 口。2D 与矩阵引擎 共享 64 位 B 口读通道。两口共享 32 MiB RAM，`DDR_BASE` 对应局部偏移 16 MiB。验证地址时需同时检查全局区间和 [loc_addr](../sim/run-sim/rtl/gpu_system.sv) 转换后的物理范围。C++ 模型使用稀疏内存，严格检查默认帧缓冲的 8 MiB 窗口，RTL 则把 `FB_BASE` 到 `DDR_BASE` 之间的地址译成帧缓冲及驱动区。两者的容量检查不同。

- **帧缓冲尺寸/格式**:`FB_BASE` 可配置(复位 `0x1000_0000`);**尺寸与格式是 2D/3D 引擎各自的寄存器**
  (2D 的 `FB_WIDTH/HEIGHT/STRIDE/FORMAT` 经 `2D_SET_REG` 写,`GFX.md` §3;3D 的经 `3D_SET_REG` 写,
  `GFX.md` §10.3)。格式默认 **ARGB8888**(可选 RGB565)、行主序;
  参考模型默认 640×480；具体像素数由驱动参数决定，内核从常量区拿自己的 `N`/`W`。
  内核不需要知道帧缓冲几何:它从常量区参数拿自己的 `N`/`W`(§7-2 已关闭)。
- **2D 引擎的状态/错误**在 CP MMIO 的 `2D_STATUS`(0x68)/`2D_ERROR`(0x6C),编码见 `GFX.md` §7.2/§7.3。
  C++ 参考模型与仿真 SoC 均接入这些寄存器（见 §3.5）。
- **3D 引擎的状态/错误**在 CP MMIO 的 `3D_STATUS`(0x70)/`3D_ERROR`(0x74)，编码见 `GFX.md` §10.6/§10.7；
  当前只有模拟器实现（§3.6），RTL 未实现。
- **MMIO 基址定为 `0x0000_0000`**。
- **命令采用变长 `length_words`，驱动把每次写环补齐到 64B 边界**。短命令可按 `CMDS.md` §2.1 共用一行，各自保留命令头。
- **内核访问 MMIO 窗口 = 架构错误 `MMIO_ACCESS`**(`CMDS.md` §8.2 第 6 项):MMIO 属 CP/host,
  放行等于允许内核误写 `CP_RESET`/`DOORBELL`。

---

## 3. 模块接口(给 RTL 的信号级契约)

约定:`clk`/`rst_n` 全局;**单时钟域**(先跑通再谈分频);`*_req`/`*_rsp` 是一问一答的 valid/ready 握手;
下面每一行的宽度都已定死。

### 3.1 CP(命令处理器)

| 方向 | 端口 | 宽度/组成 | 说明 |
|---|---|---|---|
| in/out | `mmio_req/rsp` | AXI4-Lite | host 写门铃/队列指针、读状态与错误。**CMDS §7 的寄存器只有一份实现,位于 CP 内部**(契约 5) |
| in/out | `dma_req/rsp` | AXI4 | **全局内存**一侧:命令环读取、镜像加载、`READ_REG` 落地写、`PARAMS`/`SIGNAL`/信号量 |
| out | `sm_launch[1:0]` | `{pc[32], num_warps[4], flags[4], valid}` | CP 输出 warp 总数。SoC 按 `CMDS.md` §4.2 分配给两个 SM，SM 再翻译成每个 warp 的 `{launch, launch_pc, launch_warp}`(`launch_warp` = 启动时的 lane 掩码,典型全 1) |
| in | `sm_done[1:0]` / `sm_error[1:0]` / `sm_fault_pc[1:0]` | 1 / 4 / 32 | 完成与错误(ISA §2.5/§2.6);这三个**归 SM 所有**,CP 只转发到 MMIO 读口(契约 6) |
| out/in | `sram_load[1:0]` | `{load_en, load_bank, load_addr[13], load_data[32], load_last}` / `{load_done, err_ovf}` | `LOAD_KERNEL` 写指令 SRAM;**端口以 `hw/rtl/mem/instr_mem.sv` 为准**:13 bit **字**地址、`load_last` 定序、下一拍 `load_done` 脉冲、越界 `err_ovf` 粘滞 |
| out/in | `engine_cmd` / `engine_rsp` | `{valid, engine[1:0], opcode[7:0], len[15:0]}` + payload 流 `{wdata[32], wvalid, wlast}` / `{ready, status[2:0], error[7:0]}` | 转交 2D/GEMM 命令;`status` = `{ERROR, DONE, BUSY}`(CMDS §7/GFX §7.2),`error` = `2D_ERROR`/`GEMM_ERROR` 的码字 |
| out | `irq` | 1 | `IRQ_STATUS & IRQ_ENABLE` |

**契约**:
1. `LOAD_KERNEL` 只在 CP `IDLE` 且队列为空时执行(镜像在取指脚下,不支持原地改)。
2. LAUNCH 默认阻塞到"涉及的 SM 全部 `SM_DONE=1` 且 `SM_ERROR==0`"才处理下一条命令;带 `cmd_flags[2]=ASYNC_LAUNCH` 时改为非阻塞,完成监视器在 `SM_DONE` 时补信号量/IRQ,`WAIT`/`PARAMS`/下一次 `LAUNCH`/`FENCE` 仍等 kernel 空闲,`LOAD_KERNEL` 可写非活跃 I-SRAM bank(`CMDS.md` §4.3);
   `SM_DONE` 由 CP 在**分发时**清(warp 侧只读),否则第二个 kernel 会看到残留的 `SM_DONE=1` 而立刻"完成"。
2b. 命令头的 `wait_id` 可以依赖异步 SM 或 2D。CP 在两次轮询之间先处理已完成的生产者，串行更新信号量，再按原地址与门限重新读取。错误优先，失败的生产者不发成功信号。仿真 SoC 默认开启 GEMM。显式设 `HAS_GEMM=0` 时，收到 GEMM 描述符时直接报 `CMD_ERROR`，不向 2D 分发。

2c. 2D 默认同步等待 `2D_STATUS.DONE`;带 `cmd_flags[3]=ASYNC_2D` 时 CP 分发后立即推进,完成监视器在 `2D_STATUS.DONE` 补信号量/IRQ,错误/超时置 `CP_ERROR` 且不写信号量;下一条 2D/`WAIT`/`FENCE` 等它完成,`LAUNCH`/`PARAMS`/`LOAD_KERNEL` 可继续,`2D_FLUSH` 必须同步(`CMDS.md` §4.4)。
3. 依赖:`wait_id` 在分发前等 `SEM[id]`;`signal_id` 在完成后 `SEM[id] += 1`;超过 `TIMEOUT_CYCLES` ⇒ `TIMEOUT`。
4. 任一 SM 出错 ⇒ `CP_ERROR = SM_FAULT`,不写信号量、不执行依赖它的命令(ISA §2.5)。
5. **MMIO 访问模型(一份状态,两个访问口)**:CP 的状态机**直接读写自己的寄存器**(每拍可见,不经总线);
   host 与其它单元经 `mmio_req/rsp` 访问**同一个**寄存器文件。**不允许影子副本** —— 一份状态两个副本
   正是"host 改了 `CMD_TAIL` 而 CP 还在读旧值"这类 bug 的来源。
6. **寄存器的拥有者**:`SM*_ERROR`/`SM*_FAULT_PC` 归 SM,`2D_*`/`GEMM_*` 归引擎,CP 只把它们转发到 MMIO 读口;
   host 的"写任意值清零"由 CP 译码后**扇出到拥有者**(不是 CP 自己存一份可写的副本)。2D 引擎的寄存器空间
   只能经 `2D_SET_REG` 命令写(GFX.md §3),不走 MMIO。
7. **驱动写序**:同源 MMIO 写按发出顺序生效;驱动应等 `CMD_TAIL` 写的 `B` 响应之后再写 `DOORBELL`。

> **两种访问路径别混**:命令环、内核镜像、常量区、信号量都在**全局内存**里 ⇒ 只能走 `dma_req/rsp`(主口),
> 要用 64B 突发;而 CP 自己的寄存器(HEAD/TAIL/BASE/SIZE/ERROR/IRQ/配置)是**内部 flop**,既不进内存也不占
> DMA 带宽。把"常用寄存器"做成内部寄存器、只留一条 MMIO 口给外部,正是本设计的选择(理由见 §3.1 契约 5)。

### 3.2 SM(着色器核,实例 ×2)

| 方向 | 端口 | 宽度/组成 | 说明 |
|---|---|---|---|
| in | `launch` | `{pc[32], num_warps[4], flags[4]}` | 由 SoC 传入本 SM 的 warp 数，`flags` 已与镜像头交叉核对 |
| out | `imem_req` | `{pc[32], valid}` | 每周期最多 1 次取指;`valid` 限定"这一拍要读";SM 内部接 `mem/instr_mem.sv` 的取指口(取 `pc[13:2]` 当字地址) |
| in | `imem_rsp` | `{inst[32], valid}` | 指令 SRAM(预加载,无 icache);`valid` 比 `req` 晚 1 拍。SM 内部 4 个 warp 共用这一个口:轮转仲裁、同拍同 PC 共读一次(ISA §8) |
| in | `imem_load` | 见 §3.1 的 `sram_load`(含 `load_bank`) | `LOAD_KERNEL` 的预加载口(来自 CP),写非活跃 bank;端口定义以 `mem/instr_mem.sv` 为准 |
| in | `fetch_bank` | 1 | CP 的 `active_bank`;`launch` 那一拍随 `loaded_bank` 切换 |
| out | `dmem_req` | `{op[1], addr[32], wdata[32][8], mask[8]}` | 全局访存(8 lane 合并后的请求) |
| in | `dmem_rsp` | `{rdata[32][8], err}` | 合并读回;`err` 含对齐/越界 |
| out | `done` / `error[4]` / `fault_pc[32]` | 1 / 4 / 32 | `warp_alive == 0` 与错误码(CMDS §8.2) |

**契约**:
1. **发射**:每周期从"就绪"的 warp 里挑 1 个发射(FGMT);每 SM 每周期 1 条 warp 指令 = 最多 8 条 lane 指令。
2. **访存**:地址必须 4B 对齐(否则 `BAD_ALIGN`);被谓词屏蔽的 lane **不产生请求**;
   同地址合并为广播、连续地址合并为 burst(ISA §3.2 的四种情形)。
3. **共享内存**:每 SM 16KB、8 bank × 32b;`bar.sync` 或 `bar.sm` 之前写入的数据对本 SM 放行后的所有 lane 可见
   (由写合并缓冲的冲刷保证,§3.4)。
4. **分支与栈**:`ipdom` 写 recov 寄存器,`br.simt` 用后清 valid;发散压 8 深栈,`PC == recov_pc` 时切路径(ISA §2.3.3)。
5. **错误即停机**:ISA §2.6 的每条错误都置错误码 + `FAULT_PC` 并停止取指,不"尽力而为"。

### 3.3 矩阵引擎

**当前实现**　[双模式阵列](../hw/rtl/tensor/README.md)使用 64 个 INT8 乘法器、两组各 4 KiB 的分银行缓冲和 64 个 INT32 累加器。按 M、N 分块，K 分段。一般命令执行 8×8 外积，M=1 且 B 转置、K 为 8 的倍数、A 和 B 的行跨度按字对齐时改为 8 个八路点积。连续完整的 8 行在单段内可合并读取。全 K 能装入时，A 跨 N 块复用。读突发最多 128 拍，在 4 KiB 边界拆分。屏蔽尾行和尾列，C 仅在完成全部 K 段后写回。C++ 同步标量模型提供对照结果。RTL 仅支持对称量化，要求 word10–12 全零。

| 方向 | 端口 | 宽度/组成 | 说明 |
|---|---|---|---|
| in | `engine_cmd` | 见 §3.1(命令头 + payload 流) | 16 字内联描述符:A/B/C 基址、M/N/K、stride、dtype、零点、重量化(`CMDS.md` §6.11) |
| out | `dma_req/rsp` | AXI4 | 读 A/B、写 C(与 CP 的 DMA 一起进 §3.4 的仲裁) |
| out | `status` / `error` | `{ERROR, DONE, BUSY}` / 码字 | 经 §3.1 的 `engine_rsp` 回 CP,再由 CP 暴露到 MMIO `0x60`/`0x64` |

首版采用有符号 INT8 输入、INT32 输出，支持 `C_ACCUM` 和 `B_TRANSPOSED`。`REQUANT` 未实现，置位返回 `CMD_ERROR`。量化字段见 CMDS.md §6.11。跨引擎可见性依靠完成事件与 `FENCE`。

**外积供数**　默认开启 `WIDE_GEMM`，转置 B 段基址、实际行距和段长均按 8 B 对齐时使用 B 口，外积计算与写回时序不变。

**GEMV 供数**　默认启用 `WIDE_GEMV` 和 `PIPE_GEMV`。权重基址与行跨度按 8 B 对齐时使用 B 口读，满 8 列块的最后一列可每拍直接发射点积。单段、紧凑、整块、无累加并能确认权重与结果区域分离时，32 B 缓冲保存上一块输出，A 口写回与下一块 B 口读取并行。其余配置见[回退条件](../hw/rtl/tensor/README.md)。

**顶层接线**　按引擎号选择头、载荷和 ready。GEMM 使用 `eng_err_clr[1]`，2D 使用 `[0]`。最后一笔写响应成功后置 DONE。失败时引擎报告错误，CP 进入 `ENGINE_FAULT`，不递增信号量。

**推理路径**　[TinyGPT](TINYGPT.md) 经 CP 提交每层四个投影和末行词表投影。C 级由 SM 计算嵌入、归一化、激活量化、还原、残差、注意力与 GELU，KV 保存在 DDR。主机分词、加载、编排并从读回的 logits 采样。保留 B 级主机维护 KV 的对照入口。

### 3.4 内存子系统

| 方向 | 端口 | 说明 |
|---|---|---|
| in | `master_req/rsp`(多主) | CP、SM0、SM1 和 GEMM 在 A 口仲裁，2D 和矩阵引擎 共用 B 口读通道 |
| — | 写合并缓冲 | 每 SM 一个(8 项 × 32B 行):`st.g` 先入缓冲、按行按字合并;写引擎空闲时按行写出,`exit`/`bar.sync`/`bar.sm` 等它排空且写通路回空闲才算可见。正在交给写引擎的那一项不再接受合并 |
| — | 共享内存 / 指令 SRAM | 共享内存 16KB/SM;指令 SRAM 2×16KB/SM(双 bank)，[镜像装载限制](CMDS.md#64-load_kernel-与内核镜像头) 见命令手册。物理上 SM 私有(文件在 `hw/rtl/mem/`,由 SM 顶层实例化) |

**契约**:
1. **MMIO 从口不在这里**:4KB 的 MMIO 窗口由 **CP** 拥有(`cp` 的 AXI4-Lite 从口 + 寄存器文件,§3.1);
   内存子系统只负责 DDR/帧缓冲一侧的主口与写合并。
2. MMIO 访问不经过写缓冲(必须立即生效);DDR/帧缓冲访问可合并;总线错误 ⇒ `BUS_ERROR`。
3. 区域解码(MMIO 窗口 / 常量区 / 镜像区 / 信号量区 / 帧缓冲 / DDR)与"内核访问 MMIO = `MMIO_ACCESS` 错误"
   的判定口径见 `CMDS.md` §7.2/§8.2。

4. 仿真系统的 32 位 AXI 仲裁器连接 CP、SM0、SM1、GEMM，64 位 B 口写通道供 2D 使用，读通道在 2D 和矩阵引擎 间按突发轮转，直到 RLAST 握手才释放。
   读写各允许一笔事务。AR、AW 首次展示 VALID 后分别锁定主设备，直至各自握手。
   反压期间上游保持请求，仲裁器保持地址、ID、LEN、SIZE 和 BURST，READY 只转给对应主设备。
   新到达的 CP 请求在下一次仲裁时优先。读归属保持到 RLAST 握手，写归属保持到 B 握手。

5. SM 对 load 给出逐字需求掩码，在读握手时保存 WCB 及在途写覆盖的字。每个字优先取 WCB 的新值，其次为在途写，缺失字由 DDR 补齐。任一读拍或写响应失败时按 `CMDS.md` §8.2 报错。
6. 共享存储按 8 个 bank 独立同步读写。每轮每个 bank 服务一个字，同址读广播，同址写取最低 lane。无冲突请求从接受到响应为 2 拍，每多一轮增加 1 拍。
7. 全系统帧周期按上升沿计。A 口和 B 口分别累计 AR、AW 握手和实际传输字节，写字节按 WSTRB 计。A 口包含 CP 的单字访问，同拍 AR 和 AW 计两笔。

### 3.5 2D 引擎与 host 接口

2D 引擎的**参数、寄存器映射、顶点与帧缓冲格式全部由 `GFX.md` 定义**。
本文档只固定接口形状与边界:

- 命令 opcode `0x10–0x17`(`2D_FILL`/`2D_BLIT`/`2D_DRAW`/`0x15–0x17` 保留),
  各自的 `length_words`(6/9/8/4/2)与参数编码见 `GFX.md` §4;CP 只按 `length_words` 跳过并转交(C.P 不解释参数);
- 引擎寄存器**只能经 `2D_SET_REG`(0x13)写**(`GFX.md` §3),含帧缓冲几何、裁剪框、混合模式、颜色键;
- 读顶点输出缓冲前必须用 `wait_id` 等对应 LAUNCH 完成(跨引擎无缓存一致性,`CMDS.md` §10.3);
- **完成/错误**:完成且无错 ⇒ `SEM[id] += 1` + `IRQ_2D_DONE`;引擎错误 ⇒ `2D_ERROR`(权威)+ `CP_ERROR = ENGINE_FAULT`;
- **成熟度**: **C++ 参考模型已实现**(`2D-engine/gfx2d.cpp`),并有独立 Python 参考模型逐像素对拍
  (`tests/gfx2d_ref.py`,`make test` 第 ⑪ 节);**RTL 最小版已实现** `2D_SET_REG`/`2D_FILL`/`2D_BLIT`/`2D_DRAW`/`2D_FLUSH`
  (`hw/rtl/gfx2d/`，52 个 cocotb 用例 + 52 个 `gfx2d64` + 9 个 `soc_2d` 系统集成用例)，FILL/BLIT/DRAW 支持目标读 + `BLEND_MODE` 0/1/2，DRAW 使用 s32.16 边方程/top-left/bbox；v1 不含纹理与 `0x15–0x17`
  三条保留命令（§7-1）。

host 接口 = MMIO 寄存器表(`CMDS.md` §7)+ 命令环(§2)+ 信号量区(`CMDS.md` §10),三条路径的编码互不重叠。

### 3.6 3D 引擎(模拟器先行)

3D 引擎的**参数、寄存器、顶点/深度格式、光栅化与精度规则全部由 `GFX.md` §10 定义**；本文档只固定
接口形状与边界：

| 方向 | 端口/接口 | 说明 |
|---|---|---|
| in | `engine_cmd` | `0x1A–0x1C`；CP 只校验长度/保留位（`CMDS.md` §6.12） |
| out | `engine_rsp` | `{ERROR,DONE,BUSY}` + `3D_ERROR`，经 CP 暴露到 MMIO `0x70`/`0x74` |
| out | `dma_req/rsp` | 读顶点/深度、写颜色/深度；RTL 落地时接入 §3.4 仲裁 |
| out | `irq` | `IRQ_3D_DONE` = `IRQ_STATUS` bit5（`CMDS.md` §7.4） |

**契约**：

1. 顶点 `32B = 8×f32`；`vtx_addr` 4B 对齐（GFX §10.4.3），`vtx_count` 必须是 3 的倍数。
2. 完成：`3D_STATUS.DONE=1` 且 `BUSY=0` 且 `ERROR=0`；无错 ⇒ `SEM[id] += 1` + `IRQ_3D_DONE`。
3. 与 2D 一样**没有缓存一致性**；跨引擎可见性靠“完成 + `FENCE`”（`CMDS.md` §10.3）。
4. **RTL 未实现**：`hw/rtl` 里没有 3D 引擎，CP 译码里 `0x1A–0x1C` 仍是保留区；`axi_arb` 当前连接 CP、两个 SM 和 GEMM，2D 与矩阵引擎 共用 B 口读通道。接入 3D 时需要重新规划读写带宽和仲裁（GFX §8）。
5. **精度**：v1 是 FP32 确定性算法（GFX §10.10），参考模型与 C++ 模型逐位对拍；RTL 不能用
   double 中间量，也不能在未登记的情况下换成倒数近似。

---

## 4. 全局约定

| 项 | 约定 | 出处 |
|---|---|---|
| 时钟/复位 | 单时钟域;复位后 CP `IDLE`、`SM_KERNEL_MASK=0`、`SM_DONE=1`(无活跃 warp) | 本文档 + `CMDS.md` §7 |
| 端序 | 小端(指令与数据同) | `ISA.md` §4 |
| 数据宽度 | 32b;访存只支持字对齐(byte/half 见 §7-5) | `ISA.md` §3.2、`ISA.md` §10 |
| 错误语义 | 能用一个比较器换来的"报错即定位"一律换;**不静默继续** | `ISA.md` D14 |
| 性能模型 | 每 SM 每周期 1 条(FGMT);发散块两条路径串行;2D/3D 像素流水为固定功能，取舍见 `GFX.md` §8 | `ISA.md` §8.1、`GFX.md` §8 |
| 内存主口 | CP/SM/GEMM 32b AXI4 + 2D/GEMV 64b AXI;更宽主口/多 outstanding 列入 §7-14 | 本文档 §3.4、`GFX.md` §8 |
| 完成语义 | 只有 `exit` 之后的 `SM_DONE` 才算完成(不能用"发射完毕"代替) | `ISA.md` §2.5 |

**实测基线**：功能模拟器只用于验证发射模型与相对趋势，不作为签核数据；具体周期/像素数随实现
变化，不在本文档固化。RTL 综合后按 `ISA.md` §8 的方法重新标定。

---

## 5. 与其它文档的关系(权威归属)

| 内容 | 权威文档 | 其它文档只能引用 |
|---|---|---|
| 指令编码/语义、执行模型、分歧、SM 侧错误码 | **`ISA.md`** | CMDS 只引用 |
| 命令编码、MMIO 寄存器、信号量、CP 错误码、镜像头 | **`CMDS.md`** | ISA 只引用 |
| 系统组成、模块接口、地址归属、文档边界、待定项总表 | **`SPEC.md`**(本文档) | 计划 |
| 2D/3D 引擎(光栅/混合/深度/透视/纹理)与顶点/帧缓冲格式的最终定义 | **`GFX.md`** | ISA §7.2 的 `6×f32` 是它的一个用户,不是权威 |

> **同一件事只允许在一份文档里"定义"**:两处定义不一致时以本表为准,并把冲突登记到 §7。

---

## 6. 验证与工具链

在仓库根目录分别执行下列回归。配置生成和性能结果分别见 [配置指南](CONFIG.md) 和 [RTL 性能报告](../sim/run-sim/PERF.md)。

| 入口 | 覆盖内容 |
|---|---|
| `make -C sim/simulator check-config` | 公共接口、保留位范围、地址布局、汇编基址和头文件同步 |
| `cd sim/simulator && make test` | 文档审计(`tests/doc_consistency_check.py`:章节引用、目录锚点、变更记录编号、跨文档编码一致)+ ISA 表↔汇编器↔译码器往返(`isa_ref_check.py`)+ SIMT 栈状态机的独立实现(`stack_model_check.py`)+ 功能回归(`tests/run_tests.py`:错误路径、运行模式、2D/3D 引擎逐像素对拍、2D 清单用例、cube/pyramid/blocks/split demo、`sg` 编译器) |
| `cd tb && python3 run.py --all` | cocotb + Verilator 的全部 RTL 用例;`--werror` 打开严格 lint |
| `cd sim/simulator && make check-cli` / `cd sim/run-sim && make check-cli` | CLI 选项矩阵(`sw/frontend/tests/cli_matrix.py`):把 `--help` 里的每个选项在两个后端的真实二进制上跑一遍,断言退出码/输出/产物与错误路径 |
| `cd sim/run-sim && make check` | RTL 全系统仿真:CP + 2×SM + 内存子系统 + DDR 连起来跑 `clear`/`gouraud`/`matmul`/`abs`/`anim`、纯 2D 场景 + `sw/tests/gfx2d_ops/`、`sw/tests/hybrid_frame/` 清单,结果与参考模型逐位对拍 |

- **参考模型是独立的第二实现**:shader 核(`sim/simulator/shader/`)、2D 引擎(`2D-engine/gfx2d.cpp` + `tests/gfx2d_ref.py`)、3D 引擎(`3D-engine/gfx3d.cpp` + `tests/gfx3d_ref.py`)、CP(`src/cp.cpp`)、内存子系统(`sim/simulator/src/memory.cpp`)。RTL 与模型逐位对齐,不允许"自证":同一个 `.S` 内核在两套实现上跑,结果按位比较(`sim/run-sim/`)。
- **3D 的精度契约**：GFX §10.10 的 FP32 确定性算法由 C++ 与 Python 两个模型逐操作实现；`run_tests.py` 第 ⑭ 节逐像素/逐深度值对拍，**不设容差**。改运算顺序必须同时改两个模型并登记 ADR。
- **能机器检查的结论不写在文档里**:凡是能被 `make test` 的一条断言守住的东西,都写成断言(ISA 编码表、2D 命令长度、MMIO 偏移、错误码可达性)。
- **文档与实现同时改**:改编码/语义必须在同一次提交里改对应文档并追加变更记录(`ISA.md` 附录 B、`CMDS.md` 附录 B、`GFX.md` 附录 B、本文档附录 A)。

## 7. 待定项登记(跨文档汇总)

| # | 事项 | 现状 / 默认值 | 依赖 |
|---|---|---|---|
| 1 | 2D 引擎的纹理路径(`TEX_*` 寄存器、带 uv 的顶点)与 `0x15–0x17` 三条保留命令 | v1 实现五条命令 + **ARGB8888**/RGB565，不含纹理；保留 opcode 报 `BAD_PARAM` | `GFX.md` v2 |
| 2 | **帧缓冲尺寸/格式** | 已关闭:2D 的 `FB_WIDTH/HEIGHT/STRIDE/FORMAT` 经 `2D_SET_REG` 写（`GFX.md` §3）；3D 的同名寄存器经 `3D_SET_REG` 写（`GFX.md` §10.3）；`FB_BASE` 在 `CMDS.md` §7 | — |
| 3 | GEMM 的 `REQUANT`/FP16、`word13..15` 用途、引擎计数器 | 未实现时报 `CMD_ERROR` | 矩阵引擎实现 |
| 4 | 多 kernel 并发:参数块基址 + 指令 SRAM 槽位 | 指令 SRAM 已有 2 个 bank,可预加载下一个 kernel;同一时刻仍只有一个 active kernel,常量区只被一个内核占用 | ISA 扩展 |
| 5 | byte/half 访存与打包 | 只支持 32b 字对齐，量化先用移位拆装 4 个 INT8 | `ISA.md` §10 |
| 6 | ballot/vote(active mask → 寄存器) | 用逐 lane 迭代与谓词绕开 | `ISA.md` §10 |
| 7 | 中断的消费方式(轮询 vs 物理中断线) | `IRQ_STATUS`/`IRQ_ENABLE` 轮询 | 平台 |
| 8 | 命令环尾部的填充粒度 | 已关闭:`CMD_QUEUE_SIZE` 必须 **≥ 8 且为 8 的倍数**(尾部剩 4B 时没有合法 `NOP` 可填,`CMDS.md` §2.1) | — |
| 9 | 随机/故障注入回归的覆盖深度 | ISA §2.6 每类错误各有一例 | 工具投入 |
| 10 | **3D RTL**：CP 译码 `0x1A–0x1C`、`axi_arb` 新增第 4 主口（3D 预留）、`0x70/0x74`、`IRQ_3D_DONE` | C++/Python 模型已实现并逐位对拍；RTL 未实现（§3.6） | RTL 引擎 |
| 11 | 3D 近平面裁剪/guard-band、三角形带/索引、纹理与 uv、MSAA | 全部列入 `GFX.md` §10.9；`0x19`/`0x1D–0x1F`/`0x44–0xFF` 预留 | GFX v2 |
| 12 | 3D 精度契约的 RTL 落地（FP32 数据通路、`1/A`/`1/iw`） | v1 已是 FP32 确定性（GFX §10.10）；RTL 未实现 | RTL 引擎 |
| 13 | 2D/3D 引擎计数器（tested/covered、depth/color R/W、clear words） | 文档已给验收原则（GFX §8.1/§10.11）；模型尚未打印 | 模拟器/性能 |
| 14 | 内存主口加宽（64b/128b）与多 outstanding | 当前 32b、每 SM 单次在飞；高分辨率/高帧率需要更宽主口（GFX §8） | 架构扩展 |
| 15 | CP 流水线/多引擎并发 | 当前阻塞式顺序执行（CMDS §13-5） | 架构扩展 |

---

## 附录 A:变更记录

| # | 版本 | 变更摘要 |
|---|---|---|
| 1 | v0.1 → v0.2 | 帧缓冲尺寸/格式登记为待定项并写明当时的默认(RGBA8888、尺寸走常量区参数) |
| 2 | v0.3 | 与 `GFX.md` 闭环:§1 模块表补 2D 引擎的规格出处、§2 的帧缓冲几何改为"2D 引擎寄存器"、§3.5 按接口重写、§5 权威表定稿、§7-1/§7-2 改写与关闭;修正三处指向不存在章节的引用 |
| 3 | v0.4 | 2D 引擎与 `sg` 编译器落地回填(§1、§3.5、§6);§3.2 的 SM 取指口补 `valid` 与 1 拍回读延迟;§3.1 按 RTL 重写预加载口与 `engine_cmd` 流,并补 MMIO 访问模型契约 5–7;§7 第 8 项关闭(命令环填充粒度定在 `CMDS.md` §2.1) |
| 4 | v0.5 | 手册化:§6 改为"验证与工具链"(原开发流程叙述移至 `docs/HISTORY.md` §5),§7 待定项改为现状表,附录压缩为版本摘要,头部加读者指引 |
| 5 | v0.6 | §6 增加 RTL 全系统仿真入口(`sim/run-sim/`,22 个 RTL DUT 配置);内存子系统落到 RTL 后 `memory.cpp` 正式列为第二实现 |
| 6 | v0.7(本次) | §3.4 写合并缓冲的写出时机按 RTL 写清(不再有独立的冲刷请求端口);§6 用例数更新 |
| 7 | v0.8 | §3.2/§3.4 补实现约束:SM 内部 4 warp 共用一个取指口(轮转 + 同地址合并);写合并缓冲正在交出的那一项拒绝新合并 |
| 8 | v0.9 | 3D 入 SPEC:§1 模块表/状态矩阵/§3.6 3D 接口;§2 修正 ARGB8888 与 2D/3D 状态表述;§4 补 32b 主口假设;§5 权威表改 2D/3D;§6 补 3D 对拍与 FP32 契约;§7 增 10–15 待定项;性能/成本数值移出，改为设计原则 |
| 9 | v0.10 | 2D 最小 RTL 回填:§1 模块表/状态矩阵/§3.5 成熟度;`axi_arb` 扩到 4 主(CP/SM0/SM1/2D);明确 RTL v0 只做 SET_REG/FILL/FLUSH,BLIT/DRAW 仍只有模型 |
| 10 | v0.11 | P0 收口:2D ROP 8×32B;CP `FB_BASE` 侧带;`gfx2d` 增加 FILL 窗口校验;新增 `soc_2d` CP→2D 端到端 smoke;用例 119/154 |
| 11 | v0.12 | P1 读通路 + `2D_BLIT`:AXI4 读 master/4×32B 行 cache、ARGB↔RGB565、翻转/颜色键/非紧凑 stride/scissor;BLIT v1 仅 `BLEND_MODE=0`;`gfx2d` 20、`soc_2d` 2,用例 128/164 |
| 12 | v0.13 | P2 目标读 + 混合:ROP 读转发、`gfx2d_blend`(整数精确 SRC_OVER/ADD)、FILL/BLIT 支持 `BLEND_MODE` 0/1/2;DRAW 仍无 RTL;用例数不变 128/164 |
| 13 | v0.14 | P3 `2D_DRAW` + 重叠/AXI 错误:s32.16 边方程/top-left/bbox/重心颜色插值;BLIT 源/目标重叠 `BAD_PARAM`;AXI 读/写错误 `BUS_ERROR(7)`;25 个 gfx2d + 3 个 soc_2d,用例 133/170 |
| 14 | v0.15 | P4+P5 完整性与性能:新增 5 个 gfx2d 用例(保留 opcode、AXI 读/写错误、随机 scissor、共享边 top-left、性能阈值);ROP 总线错误 sticky;BLIT cache 命中直通和 DRAW 直通推进,BLIT 32×32 -36%、DRAW 16×16 -31%;修复翻转 BLIT 跨行/目标行未对齐的 ROP 早出队,新增 2 个回归用例;32 个 gfx2d + 3 个 soc_2d,用例 140/177 |
| 15 | v0.16 | 异步 2D:CP 新增 `CFLAG_ASYNC_2D=3`,2D 分发后不阻塞,完成监视器补 `SEM`/`IRQ_2D_DONE`,错误/超时置 `CP_ERROR`;下一条 2D/`WAIT`/`FENCE` gate,`2D_FLUSH` 必须同步;`hybrid_frame` 改为顶部同步 FILL + 底部异步 FILL 与顶部 shader 重叠,前端 `cmd ... async` 支持;CP 用例 24、`gfx2d` 33、`soc_2d` 3 |
| 16 | v0.17 | 2D Stage1 行快路径:FILL 32B 整行写、BLIT 整行 fetch+整行写;不改变 AXI 32-bit/8-beat;FILL 1480→1424、BLIT 3424→1634、DRAW 599→579;`gfx2d` 33/33、`soc_2d` 3/3;新增 VFlip 行快路径测试;64-bit AXI 未引入 |
| 17 | v0.18 | 专用 2D 64-bit 通道:CP/SM 保持 32-bit 3 主,2D 独立 64-bit 端口与双口 DDR;`gfx2d64` 33/33、`axi_width_up` 3/3;hybrid 10500 拍;全量 27 DUT/218 用例 |
| 18 | v0.19 | 2D 行路径覆盖扩展:BLIT COLKEY/HFlip/VFlip 走 32B 行快路径,FILL 支持任意宽度/非对齐/部分行;`gfx2d` 36/36、`gfx2d64` 36/36、`soc_2d` 3/3;全量 27 DUT/224、essential 148;hybrid 10304 拍,gfx2d_ops 8918 拍 |
| 19 | v0.20 | 64-bit 2D ROP 相邻 32B 行合并为一次 64B INCR(`awlen=7`);AW/B 事务数减半,FILL 32×32 720、FILL 64×36 1600、BLIT 32×32 1081、DRAW 16×16 527;hybrid 10304→9436、gfx2d_ops 8918→7630;`gfx2d` 36/36、`gfx2d64` 36/36 |
| 20 | v0.21 | BLIT 行预取:行写期间提前读下一段/下一行,4 行 cache 命中直通;修正多段 BLIT 行尾步进(非 HFlip 减 `(per_row-1)*32`);`gfx2d` 38/38、`gfx2d64` 38/38、`soc_2d` 3/3;BLIT 32×32 1634→1507、64-bit 1081→954;hybrid 9436→9422、gfx2d_ops 7630→7616;全量 27 DUT/228、essential 150 |
| 21 | v0.22 | BLIT ARGB8888→RGB565 行快路径:每 8 像素转 4 个 16b 目标,放入目标 32B 行的低/高半并逐字 strobe;`gfx2d` 39/39、`gfx2d64` 39/39、`soc_2d` 3/3;全量 27 DUT/230、essential 151 |
| 22 | v0.23 | BLIT RGB565→ARGB 行快路径:16B 源 chunk(8 px)→32B 目标行,按源 32B 行内偏移选低/高半,565→888 用 `(v*255+15)/31` / `(v*255+31)/63` 精确扩展;`gfx2d` 40/40、`gfx2d64` 40/40、`soc_2d` 3/3;全量 27 DUT/232、essential 152 |
| 23 | v0.24 | ROP 响应计数/在飞写:删除等待 B 的 `S_RESP`,`outstanding[1:0]` 允许 2 笔 B 在飞;全零 strobe 丢弃不分配 entry;64B pair 不跨 4KB;`gfx2d` 43/43、`gfx2d64` 43/43、`soc_2d` 3/3;FILL 1424→1297、FILL 64×36 3184→2897、BLIT 1507→1500、DRAW 579→555;hybrid 9422→9100、gfx2d_ops 7616→7168;全量 27 DUT/235、essential 155 |
| 24 | v0.25 | RV32F `fdiv`/`fsqrt` 进入 ISA 与工具链:核心 `fpu_op_t`/`decode` 增加两个操作,汇编器/反汇编、simulator `fp_r`、ISA/FPU 文档同步;新增 core `test_fdiv_fsqrt`;`fpu` 18/18、`core` 18/18、全量 27 DUT/236 |
| 25 | v0.26 | §3.4 明确 AXI 地址保持、响应归属及双端口拓扑。§3.5 更新 2D 回归范围。 |
| 26 | v0.27 | §2、§3 更新引擎接线、异步依赖、逐字旁路、共享存储延迟与仿真计数口径。 |
| 27 | v0.28 | 明确当前矩阵引擎连接状态、拟议 DMA 和清错接线，区分仿真地址窗口、运行时配置与模型实验预算。 |
| 28 | v0.29 | 记录单 MAC 实现、四主 AXI 仲裁、命令分派、写回与故障语义。 |
| 29 | v0.30 | 记录固定 8×8 阵列、片上复用、突发边界与 TinyGPT 联合推理分工。 |
| 30 | v0.31 | §3.3 增加 GEMV 切换条件、合并读取与 SM 前向的分工。 |
| 31 | v0.32 | SM 内屏障、双除法槽和可选加减通路。 |
| 32 | v0.33 | GEMV 宽读与写回重叠，B 口按突发共享，SM 可选四个除法槽。 |

> 每条改动的理由与跨文档冲突的处置过程见 `docs/HISTORY.md`;逐条提交记录见 `git log`。

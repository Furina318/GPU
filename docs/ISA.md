# SimpleGPU Shader 核指令集手册 (ISA.md)

版本 0.13 · 关联文档: SPEC.md(整体架构) / CMDS.md(命令集) / GFX.md(2D/3D 引擎语义) · **变更记录见 [附录 B](#附录-b-变更记录)**

**目录**

- [1. 设计目标与总体原则](#1-设计目标与总体原则)
- [2. 执行模型 (SIMT)](#2-执行模型-simt)
- [3. 编程模型](#3-编程模型)
- [4. 指令格式](#4-指令格式)
- [5. 指令集参考](#5-指令集参考)
- [6. 编码总表](#6-编码总表)
- [7. 内核示例](#7-内核示例--用真实内核验证-isa)
- [8. 微架构注释](#8-微架构注释与-rv32imf-的映射)
- [9. 设计决策记录 (ADR)](#9-设计决策记录-adr)
- [10. 已知限制与扩展路线](#10-已知限制与扩展路线)
- [附录 A: 汇编语法约定](#附录-a-汇编语法约定)
- [附录 B: 变更记录](#附录-b-变更记录)

> **读者指引**
>
> | 你要做的事 | 读 |
> |---|---|
> | 写/改 GPU 内核(汇编) | §2 执行模型 → §3 编程模型 → §5 指令参考 → §7 四个真实内核 → 附录 A 汇编语法 |
> | 实现 RTL 译码与 datapath | §4 指令格式 → §6 编码总表(逐条对照)→ §8 微架构注释 |
> | 查"为什么这条约束必须存在" | §9 决策记录(一句话结论)→ `docs/HISTORY.md` §1(完整论证与被否决的方案) |
> | 写编译器 / 参考模型 | §2.3 SIMT 栈 → §2.6 错误 → §5 全部语义;`sw/grammer.md` 是语法规范 |
>
> 每条语义都必须能被 RTL 与 Python golden model 无歧义实现:凡可能出现"未定义行为",要么给出精确定义,要么改成可检测的架构错误(§2.6)。

---

## 1. 设计目标与总体原则

本指令集服务于 SimpleGPU 的可编程 SIMT shader 核,承担三类负载:

1. **顶点变换**(2D 仿射变换,FP32)
2. **通用并行计算**(向量运算、矩阵分块等)
3. 未来扩展: 像素着色、通用计算内核

设计原则:

| 原则 | 说明 |
|---|---|
| RISC-V 风格 | 32 位定长编码、r0 恒零、lui+addi 构造大常量 —— 直接复用 RV32IMF |
| **语义兼容 ≠ 二进制兼容** | FP32 运算、除法余数、比较的**语义**与 RV32F/RV32M 一致,但**编码不兼容 RV** —— 统一 pred 字段与 R4 形式占用了 RV 的位域(§4)。RTL 复用的是运算逻辑,不是译码器 |
| SIMT 语义 | 每 lane 独立寄存器/谓词,共享 PC;分歧用硬件栈处理(见 §2) |
| 最小够用 | 指令集由目标内核反推而来(§7 的 clear/gouraud/matmul 三个),不设计用不上的指令;另加一个发散内核 abs 专门验证 SIMT 栈 —— 反推保证"没有多余指令",验证内核保证"没有漏掉机制" |
| FP 复用 | FP32 算术语义与 RV32F 一致,fma 单次舍入,datapath 逻辑直接复用现有 FPU |
| **可诊断优于未定义(暂定)** | 硬件能廉价检测的非法情形(栈溢出、未对齐访存、非法指令、barrier 用错)一律置错误标志并停机,不写成"未定义行为" |

**指令总数为 56 条 + 5 条伪指令**,分 10 类(§5、§6)。精确分布(供 RTL 译码表逐条核对):

| 类别 | 条数 | 位置 |
|---|---|---|
| 整数 ALU(含 RV32M 的 mul/div/rem) | 15 | §5.1 |
| FP32 算术 | 9 | §5.2 |
| 融合乘加(4 条 FP fma + 1 条整数 imad) | 5 | §5.3 |
| 比较 → 谓词(setp,18 种编码) | 1 | §5.4 |
| 立即数 ALU(addi/slli/slti/sltiu/xori/srli/srai/ori/andi) | 9 | §5.5 |
| 大立即数(lui) | 1 | §5.5 |
| 访存(ld.g/ld.s/st.g/st.s) | 4 | §5.6 |
| 控制与特殊(ipdom/bar.sync/bar.sm/exit/tmov/wmov) | 6 | §5.7 |
| 分支(br.simt) | 1 | §5.8 |
| Warp 归约与交换 | 5 | §5.11 |
| **合计** | **56** | 另有 `mov`/`not`/`neg`/`nop`/`j` 五条伪指令(§5.9) |

## 2. 执行模型 (SIMT)

### 2.1 基本概念

| 概念 | 定义 |
|---|---|
| **lane (线程)** | 最小执行单元。每个 lane 有独立的 32×32b 通用寄存器、4×1b 谓词 |
| **warp** | 8 个 lane 组成,共享一个 PC。**本设计的 warp 宽度 = 8**(决策记录 D1) |
| **SM** | 每 SM 4 个 warp;共 2 个 SM |
| **active mask** | 8b 硬件状态(每 lane 1b),标记当前指令实际生效的 lane。由 SIMT 栈自动维护 |
| **kernel** | 一次 LAUNCH 启动的执行单元 = 一组 warp |

**有效执行条件:** lane 执行一条指令 ⟺ (lane ∈ active_mask) ∧ (谓词为真,若有谓词)。即:

```
effective_mask = active_mask & pred_mask
```

其中 `pred_mask` = **该指令谓词字段决定的 lane 掩码**: 取 `[27:26]` 选的谓词(`00=p0`…`11=p3`),若 `[28]=inv` 则该 lane 取反(§4.1)。没有谓词字段的三类指令(`fma`、`lui`、`ipdom`)令 `pred_mask = 全 1`(§4.2)。

### 2.2 启动模型 (LAUNCH)

```
LAUNCH {kernel_pc, num_warps, flags}
```

- `num_warps` ≤ 8,且 **所有 warp 全部常驻**(不做多波次调度 —— 决策记录 D6)
- LAUNCH 由 **CP(命令处理器:负责取命令、分发到各引擎、跟踪完成;其寄存器与命令编码见 CMDS.md)** 执行;本文档只规定 CP 必须遵守的约束
- `flags[0] = USES_BARRIER`: 由汇编器从内核元数据写入(内核里出现过 `bar.sync` 就置位)
- 初版内核代码由 **CP 在启动前预加载到 SM 本地指令 SRAM**（每 SM 两个 16 KiB bank），不设指令缓存
- 每个 warp 获得全局编号 `wid` = 0..num_warps-1,可由 `wmov` 读取
- kernel 结束条件: 所有 warp 执行 `exit`
- **内核参数一律通过常量内存传递**(全局地址 0x0200_0000 区,用 ld.g 读取)—— 无寄存器 ABI 负担(决策记录 D8)

**warp 放置规则(硬性 —— bar.sync 可实现的前提):**

- CP **连续打包**: 先填满 SM0 的 4 个 warp 槽,再填 SM1。于是
  - `num_warps ≤ 4` → 必然单 SM 常驻
  - `num_warps ≥ 5` → 必然跨 SM
- 若 `flags` 声明 USES_BARRIER 而 `num_warps ≥ 5` → **CP 必须在分发前拒绝(置 LAUNCH_REJECT,§2.6)**,不得静默执行:静默执行的结果是各 SM 的 barrier 各自等自己那半边,永久死锁且难以定位

**指令 SRAM 预算**　每 SM 两个 16 KiB bank。每 bank 4096 个 32 位字。CP 从偏移 0 装入完整 SGK1 镜像，含 32 B 头时最多容纳 (16384 − 32) / 4 = **4088 条指令**。入口更靠后时相应减少。

[CP 装载路径](../hw/rtl/cp/cp.md#93-流式装载) 使用 13 位字数和 12 位末字地址。满容量时最后一条指令的字节偏移为 `0x3FFC`。[取指单元](../hw/rtl/core/fetch.sv) 将 `exit` 交给译码后停止预取，下一次启动重新使能。若末字是 `nop`，顺序取指到 `0x4000` 会触发 `ILLEGAL_INSTR`，`SM*_FAULT_PC` 报告 `0x4000`。见 [核心边界回归](../tb/tests/core/test_core.py)。

**warp 在本 SM 内的槽号:** CP 连续打包意味着 SM0 最多拿到 `wid` 0..3、SM1 从 4 开始取剩余的 warp,所以"本 SM 内第几个 warp" = **`wid mod 4`**。SM 内部的位图/表(如 `warp_alive`)都按这个槽号索引,不要直接用全局 `wid`。

**kernel 结束的判定:** 每 SM 维护 `warp_alive[3:0]` 位图(按槽号 `wid mod 4`,`bar.sync` 只用 ≤ 4 warp 的内核不会踩到跨 SM 的索引问题)。warp 执行 `exit` 时先冲刷自己的写缓冲,再清 `warp_alive[wid mod 4]`;位图全 0 → 置 `sm_done`(MMIO 可读)。CP 等所有涉及到的 SM 的 `sm_done` 齐了才放行后续命令。详见 §2.5。

### 2.3 分歧与收敛 (divergence & reconvergence)

本设计采用 **"显式 IPDOM + 硬件 SIMT 栈"**: 收敛点由汇编器/编译器用 `ipdom` 显式给出,硬件不做收敛推断、不做分支预测(D10)。

#### 2.3.1 br.simt 的三种情形(一律按 effective_mask 判定)

| 情形 | 条件 | 硬件动作 | 代价 |
|---|---|---|---|
| 均匀不跳 | 无 lane 满足 | PC ← PC+4,不动栈 | 0 |
| 均匀跳转 | 全部 lane 满足 | PC ← label,不动栈 | 0(与普通跳转完全相同) |
| **发散** | 部分 lane 满足 | 压栈(§2.3.2),active_mask ← 跳转 lane 集合,PC ← label | 1 次压栈 |

> 前两种合称**均匀分支**。内核应尽量生成均匀分支(§7 的四个内核里,循环控制全部由全体 lane 相同的标量计数器驱动),这样分支不付压栈与切 mask 的代价 —— 注意"不付栈代价"不等于"零指令": 按 §5.8 的规则,每条无法静态证明均匀的条件分支前仍有一条 `ipdom`(§8.1)。

#### 2.3.2 栈帧内容

| 字段 | 位宽 | 含义 |
|---|---|---|
| `recov_pc` | 32b | 收敛点地址(来自 `ipdom`,§5.7) |
| `fall_pc` | 32b | 分支指令的 PC+4 —— **未跳转 lane 继续执行的地址**(具体是 then 块还是 else 块入口,取决于汇编器把哪一块放在 fall-through 位置) |
| `mask_full` | 8b | 发散前的 active_mask |
| `mask_pending` | 8b | 尚未执行的 lane 集合 = 发散前的 active_mask & ~(跳转 lane 集合) |
| `pending` | 1b | 是否还有一条路径未完成 |

每帧 11B,硬件按 3×32b = 12B/帧打平 ⇒ **8 深栈 = 96B/warp**(每 SM 4 warp 共 384B,可忽略)。

#### 2.3.3 路径推进规则(精确到 PC 比较)

1. **发散**: 压栈(字段如上);`active_mask ← mask_full & ~mask_pending`,PC ← label。
2. **路径完成判据: 栈非空 且 PC == 栈顶 `recov_pc`**(只比 PC、不比 mask —— 这正是"immediate post-dominator"的含义)。
3. 路径完成时按 `pending` 分支:
   - `pending = 1`(第二条路径到达收敛点): **弹栈**,`active_mask ← mask_full`,PC 保持 `recov_pc` ⇒ recov_pc 处的指令以**完整 mask 执行一次**。
   - `pending = 0`(taken 路径到达收敛点): 若 `fall_pc == recov_pc`(未跳转路径是空块,例如无 else 的 if),则第二条路径其实也已经在收敛点 ⇒ 直接弹栈、`active_mask ← mask_full`、PC 保持 `recov_pc`;否则 `pending ← 1`、`active_mask ← mask_pending`、`PC ← fall_pc`,**且此刻不执行 recov_pc 处的指令**。
     > 这条空路径特例**不是正确性要求,而是省一拍的实现建议**: 照常切换(`PC ← fall_pc`,而它恰好就是 recov_pc)也能得到相同的架构结果,只是多花一拍去"切换到一条已经在收敛点的路径"。
4. 嵌套发散各自压自己的帧、LIFO 处理;**taken 路径恒先执行** ⇒ 同一内核的指令执行顺序是确定的(便于 RTL 与 golden model 逐指令对齐)。

#### 2.3.4 编译器侧的两条收尾约定

- taken 路径若不在 recov_pc 处自然结束,必须显式 `j recov_pc`(见下面示例的 `j end`);否则会一路顺序执行掉进 else 块。
- **发散块里的路径不得"跳过"自己的收敛点**(例如从 if 内部直接 `j` 到 if 之外的目标): 这条路径永远走不到 recov_pc,pending 永不归零,之后某处 PC 恰好等于 recov_pc 就会触发错误的路径切换。要跳出去,必须先把两条路径都汇到 recov_pc,再由 recov_pc 处的代码跳转 —— 由汇编器/编译器保证(需要 convergence barrier 的做法见 §10)。

**栈深与均匀分支(与上面两条独立):**

- 嵌套发散(if 里套 if)由栈深度 8 支持;**压栈时栈已满 = SIMT_OVF 架构错误**(§2.6),不是未定义行为
- **均匀分支不压栈**(§2.3.1 的前两种情形)—— 编译器应优先构造均匀分支;`j label`(@p0)恒为均匀分支,不需要收敛点(§5.9)

**典型 if/else 编译模式**(注意这里的谓词是"取反"用法: `p1` 为真的 lane 是 `r1 <= r2` 的 lane):

```
; if (r1 > r2) r3 = 1;  else r3 = 2;
        setp.le p1, r1, r2        ; p1 = (r1 <= r2) 的 lane
        ipdom end                 ; recov_pc = end(汇编器自动生成,见附录 A)
        br.simt else, end         ; p1 为真的 lane(taken)跳 else;其余落进 then 块
        addi r3, r0, 1            ; then 路径 = 未跳转 lane(r1 > r2 的 lane)
        j end                     ; 必须: 让 then 路径抵达 recov_pc
else:
        addi r3, r0, 2            ; else 路径 = taken lane(r1 <= r2 的 lane)
end:                              ; 两路径会合,完整 mask 继续(此处的指令只执行一次)
```

> **按 §2.3.3 走一遍**(顺序容易搞反,所以逐条写明):
> 1. `br.simt` 处部分 lane 满足 ⇒ 压帧 `{recov_pc = end, fall_pc = br.simt 的下一条 = then 块入口, mask_full = 全 mask, mask_pending = r1>r2 的 lane(未跳转者), pending = 0}`。
> 2. `active_mask ←` **taken lane(r1 ≤ r2)**,PC ← `else` ⇒ 先执行 `addi r3, r0, 2`。**注意 taken 路径在这个例子里是 else 块**,因为谓词写成了取反形式。
> 3. else 块顺序落到 `end` == recov_pc ⇒ `pending = 0` 且 `fall_pc != recov_pc` ⇒ `pending ← 1`、`active_mask ← mask_pending(r1 > r2 的 lane)`、`PC ← fall_pc`(then 块入口),**此时不执行 `end`**。
> 4. then 块执行 `addi r3, r0, 1`,再 `j end` ⇒ PC = `end` == recov_pc ⇒ `pending = 1` ⇒ **弹栈**、`active_mask ← 全 mask`、PC 保持 `end` ⇒ `end` 处以完整 mask 执行一次。

语法: `br.simt label[, reconv]` —— **`reconv` 默认值(PC+4)只对可证明均匀的分支合法**: 一旦发散,recov_pc = PC+4 意味着"收敛点就是未跳转路径的入口",taken 路径将无法抵达。因此汇编器对无法证明均匀的 `br.simt` **必须要求显式 reconv**(否则报汇编错误),并自动在它前面生成 `ipdom`(附录 A)。

> 这套规则有**两份互相独立**的可执行检查(都在 `make test` 里跑):
> ① **`sim/simulator/tests/stack_model_check.py`** —— 按本节规则从零实现一遍推进逻辑(不看 C++ 代码),再把"执行过的 PC 序列"与模拟器 `--trace` 逐条比对:`tests/nested7.S`(7 层嵌套发散)与 `tests/err_bar_div.S`(发散下的 `bar.sync`)都**逐条一致**;
> ② **`sim/simulator/tests/run_tests.py`** —— 在 §7.4 的 `abs`(混合符号 ⇒ 4 次压栈 / 8 次收敛 / 栈深 1)、`nested7`(7 次压栈 / 14 次收敛 / 栈深 7)上断言"每 lane 结果正确、收敛点只以完整 mask 执行一次、taken 路径先执行、均匀分支不压栈"。
> **分歧是这套 ISA 里最容易写错的部分,先让参考模型跑通再写 SystemVerilog,RTL 才有对照物** —— 这也是 §7.4 存在的意义。

### 2.4 barrier 语义

`bar.sync` 同步整个 kernel，并要求所有 warp 在同一 SM。用 `bar.sm` 可明确将参与者限定为当前 SM 本次启动的全部 warp。后者适合独立分组的内核以及含多个入口的镜像。每组只能通过本 SM 的共享区交换数据，跨 SM 无到达等待、访存排序或共享可见性保证。

两条指令使用同一硬件屏障，每个 SM 的所有参与者必须以相同次序到达，禁止部分 warp 提前退出。二者都有全掩码、空 SIMT 栈、不可谓词化和写缓冲冲刷要求。只有 `bar.sync` 自动设置镜像级单 SM 限制。以下为 `bar.sync` 的 kernel 级约束。

- **同步范围: 单 SM 内、本 kernel 的全部 warp** —— 由 §2.2 的放置规则保证(声明 USES_BARRIER 的 kernel 必须 `num_warps ≤ 4`,否则 LAUNCH 被 CP 拒绝)
- 附带内存栅栏: 该 warp 此前的 ld/st(shared 与 global)对 bar 放行后的所有 lane 可见
- 单实例 barrier(无 barrier ID);所有 warp 必须执行**相同次数**的 bar.sync
- **实现(每 SM 一套 `{arrived_count, generation}`)**: warp 抵达 bar.sync 时 ① 冲刷自己的 ld/st ② `arrived_count++` ③ 该 warp 挂起并被调度器记为 stall(让出分派,由其他 warp 掩盖延迟)。当 `arrived_count == 本 kernel 在该 SM 的常驻 warp 数` 时清零、`generation++`、释放本 SM 全部挂起 warp。单实例 barrier 的红利: **不需要 per-warp 到达位图**,一个计数器即可(代价见 D7: 无法支持"部分 warp 先同步"的命名 barrier)
- **发散路径中执行 bar.sync = 架构错误**(不是未定义行为): 硬件在 bar.sync 处检查 `active_mask == 8'hFF` 且 SIMT 栈为空,不满足则置 BAR_DIVERGENT(§2.6)并停止该 SM。理由: 死锁比报错难查一个数量级,而这个检查只需要一个比较器
- 同理,`num_warps` 与 `flags` 冲突由 CP 侧拒绝(§2.2)

### 2.5 结束语义

```
exit
```

- **warp 级指令,必须无谓词**(@p0);不允许部分 lane 提前退出(决策记录 D5)
- 附带全局内存栅栏: 该 warp 此前的所有 st.g 在 exit 之后全局可见 —— **这是 kernel 完成信号正确性的基础**
- **完成信号的实现**: 每 SM 维护 `warp_alive[3:0]`(按槽号 `wid mod 4` 索引,§2.2)。exit 先等自己的写缓冲(write-combine buffer,§8 内存子系统里的一级:全局写先入缓冲,容量若干项)冲刷完,再清 `warp_alive[wid mod 4]`;位图全 0 → 置 `sm_done`(MMIO 可读)。CP 等到全部涉及的 SM 的 `sm_done` 齐了,才释放依赖该 kernel 的信号量、才允许后续命令(如 2D 引擎读取顶点输出缓冲)执行
- **不得用"指令发射完毕"代替 exit**: 发射完毕不代表 st.g 已落到内存,那样 2D 引擎会读到未落盘的顶点 —— 这正是必须由 exit 携带栅栏的原因
- **错误状态不算完成**: 任一 SM 处于 §2.6 的错误态时,CP 视该 kernel 失败,不释放信号量(依赖它的命令不执行),避免"带着错误数据继续跑完整帧"

### 2.6 架构错误(architectural errors)

**原则: 能用一个比较器换来的"报错即定位"一律换取**(D14)。下表每一行都必须由 RTL 实现,并在参考模型中用同样的条件判定。

| 错误 | 触发条件 | 检测成本 |
|---|---|---|
| ILLEGAL_INSTR | 未定义 opcode / 保留字段非 0 / 非法 funct 组合 | 译码顺带 |
| SIMT_OVF | 压栈时栈深已达 8 | 计数器比较 |
| BAD_ALIGN | ld/st 地址 `[1:0] != 0`(§3.2) | 1 个比较器 |
| BAR_DIVERGENT | `bar.sync` 或 `bar.sm` 时 `active_mask != 8'hFF` 或 SIMT 栈非空 | 1 个比较器 |
| ERR_NO_RECOV | 发散时 recov 有效位为 0(汇编器漏生成 `ipdom`,§5.7) | 1 位比较 |
| LAUNCH_REJECT | `flags.USES_BARRIER` 且 `num_warps ≥ 5`(§2.2) | CP 侧 |

- **SIMT_OVF 在本配置下不可达(仿真实测)**: 压栈要求 taken 与 not-taken **都非空**,而 warp 只有 8 个 lane ⇒ 每压一层至少"消耗"一个 lane、`active_mask` 严格变小:从 8 lane 出发最多压 **7 层**(第 8 层只剩 1 个 lane,任何谓词都退化成均匀分支,不压栈)。`sim/simulator/tests/nested7.S` 用 7 层嵌套发散的实测结果是"7 次压栈 / 14 次收敛,栈最深 7/8" —— 与推导一致。所以 **8 深栈既是够用的、也是压不满的**;`SIMT_OVF` 保留为 RTL 自检(栈指针写错、栈深度参数被改小),不是内核能触发的错误。将来若把 `WARP_SIZE` 提到 16,这条错误的可达性才回来
- 上表只列 ISA 侧的错误。**SM 错误码的完整取值表在 CMDS.md §8.2**(还包含"内核访问 MMIO 窗口 = `MMIO_ACCESS`"、"访存越出内存映射区 = `NO_MEM_REGION`"这类只有在 ISA+CMDS 一起看时才成立的情形);参考模型另有 `INTERNAL`(实现自身的一致性检查失败,不是 ISA 错误)
- 一旦置位: 该 SM **停止取指并把错误码写进 MMIO 状态寄存器**(位定义由 CMDS.md 给出),由 host 读取并复位;绝不静默继续
- 错误状态对 CP 的意义见 §2.5(该 kernel 视为失败)
- 停机而不是"尽力而为"的理由: 目前项目的调试预算最贵,而安静的错误数据最终会表现为"帧缓冲里几个像素不对",定位成本是几十倍

## 3. 编程模型

### 3.1 寄存器

| 资源 | 每 lane | 说明 |
|---|---|---|
| 通用寄存器 r0..r31 | 32×32b | r0 恒为 0(写丢弃);无 ABI 约定 |
| 谓词 p0..p3 | 4×1b | p0 恒真、不可写;p1..p3 由 setp 写入 |

要点:

- **寄存器堆是统一的**: INT32 与 FP32 值共用 r0..r31(与 RV32F 一样用整数寄存器号寻址),**没有独立 FP 寄存器堆、没有 fp↔int 搬移指令** —— 这是复用 RV32IMF 数据通路的直接结果,也让 `ld.g` 可以直接把 FP32 位型装进寄存器(§7.2)
- **没有 call/ret、没有栈指针/返回地址寄存器**: 内核是单函数、不可递归(§3.2),32 个寄存器全部可用于计算。§7.3 的 matmul 使用 r1..r31，r0 固定为零
- **warp 启动时寄存器与谓词清零**: 32 个通用寄存器全部为 0,p0 = 真、p1..p3 = 假。这不是可以留白的细节 —— 发散时屏蔽 lane 仍会参与**没有谓词字段的指令**(如 `fma`)的计算,读到的就是这些初值;把初值定死,RTL 与 Python 参考模型才能逐位对齐(§7.2 的"垃圾值无害"论证依赖这一条,见 D18)
- **谓词是 lane 私有状态,不随 SIMT 栈保存/恢复**: 发散时各 lane 只在自己执行的那条路径上被 `setp` 更新,收敛后不同 lane 的同一谓词可能不同 —— 这是 lane 级语义,不是不一致(但正因为它不保存,§2.3.2 的栈帧才必须显式存两个 lane 集合)
- `r0` 写入被静默丢弃(包括 `lui r0`);`p0` 不可写,`@!p0` = 该指令对所有 lane 关闭(§5.10)

特殊值(经指令读入寄存器):

| 指令 | 值 |
|---|---|
| `tmov rd, tid` | lane 编号 (0..7) |
| `wmov rd, wid` | warp 全局编号 (0..num_warps-1) |

### 3.2 内存空间

| 空间 | 指令 | 地址 | 说明 |
|---|---|---|---|
| 全局 | ld.g / st.g | 32b 物理地址 | 帧缓冲、数据、常量区、内核代码(预加载后) |
| 共享 | ld.s / st.s | 独立地址空间,每 SM 16KB (0x0000..0x3FFF) | SM 内跨 lane/warp 通信 |

- **全部为 32 位字访问,无字节/半字**(决策记录 D3)。地址必须 4B 对齐,**未对齐 = BAD_ALIGN 架构错误**(§2.6),不是未定义行为
- **无本地内存/栈**: 寄存器即全部本地状态,不可递归(因此也不需要栈指针)
- 全局空间**无缓存**: 每次 ld.g/st.g 都要过 SM 内合并器 + 共享的 AXI4 主口 ⇒ **合并质量直接决定性能**,内核写法(相邻 lane 访问相邻字)是主要优化手段,而不是靠 cache
- **共享内存是 SM 内存储**: 同一 SM 跨 warp 的读写使用 `bar.sync` 或 `bar.sm` 建立可见性（§2.4）。同一 warp 内的 lane 也要同步或约定无竞争
- **共享 SRAM 与指令 SRAM 是两块独立存储**,各 16KB(§8);不要混淆
- **合并器行为**(warp 级访存指令):

| 情形 | 硬件动作 | 代价 |
|---|---|---|
| 8 个 lane 地址连续 | 合并为 1 次 32B burst | 1 次请求(理想情况,内核应对齐这个目标) |
| 8 个 lane 地址相同(常量加载) | 1 次请求,广播回所有 lane | 1 次请求(§7 的常量读、§7.3 的共享广播都靠它) |
| 部分 lane 被谓词/active mask 屏蔽 | 对剩余活跃 lane 的连续段做子 burst | 请求数 = 连续段数 |
| 地址分散 | 逐请求发出 | 最多 8 次(正确,仅慢) |

- **共享内存 bank**: 8 bank × 32b,bank = addr[4:2]。所有 lane 同地址 = 广播(1 拍);异地址同 bank = 冲突,串行化(正确,仅慢)。**bank 之间并行**:每拍每个非空 bank 服务一个地址,所以一次 warp 访存的轮数 = 最忙那个 bank 的不同地址数,冲突额外拍 = 轮数 − 1(不是各 bank 相加 —— 相加只在单口存储器上成立)。§7.3 的"lane 各写一列 + 全体广播读"布局就是为零冲突设计的

### 3.3 数值格式

| 类型 | 说明 |
|---|---|
| FP32 | IEEE-754 单精度。fadd/fsub/fmul/fma 舍入模式 round-to-nearest-even;fma 单次舍入;**与 RV32F 语义一致,直接复用现有 FPU** |
| fmin/fmax | 与 RV32F 一致(NaN 处理: 一个操作数为 NaN 时返回另一操作数) |
| **NaN 输出** | 任何 FP 运算算出 NaN 时,结果一律为**规范 NaN `0x7FC0_0000`** —— **不传播**输入 NaN 的 payload 与符号位(如 `0xFFC0_0001 + 1.0` 得 `0x7FC0_0000`,不是 `0xFFC0_0001`)。与 RV32F 一致;唯一的例外是 fmin/fmax(返回非 NaN 操作数)、以及 f2i(见下行)。不写死这条,同一个程序在"NaN 输入"的边界用例上会得到位模式不同的结果,RTL 与参考模型对不齐 |
| 次正规数 | **不做 flush-to-zero**,与 RV32F 一致(次正规数按 IEEE 计算)。这条要写死,否则 RTL 与参考模型会在极小值上永远对不齐 |
| f2i | FP32 → INT32,**向零舍入**;输入为 NaN 或超出 INT32 范围时**饱和**(NaN → 0x7FFF_FFFF,正溢出 → 0x7FFF_FFFF,负溢出 → 0x8000_0000),与 RV32F 的 `fcvt.w.s` 一致。饱和而不是未定义是刻意的:NaN 与溢出若放任,仿真里会表现为安静的错数据,而饱和只需两个比较器 |
| i2f | INT32 → FP32,RNE(按最近偶数舍入;绝对值 ≤ 2^24 时精确) |
| INT32 | 有符号/无符号算术,div/rem 与 RV32M 一致(除零: div = 全 1、rem = 被除数等) |
| **FP 除法/开方** | 支持 RV32F 的 `fdiv`/`fsqrt`: FP32、RNE、非 trapping;除零走 IEEE(±inf/NaN),负数开方得规范 NaN。实现复用 `hw/rtl/fpu/fdiv.v`/`fsqrt.v`,按 lane 发射，默认每 SM 两个除法槽、一个开方槽，同类槽全忙时反压。**无 FP64/FP16** |
| 异常 | **全部非 trapping** —— 不产生异常、不设 FP 陷阱标志位。这是谓词化 `fma` 安全性的前提(D4): 允许对不活跃 lane 算出垃圾值 |
| 边界一致性 | 上述所有"边界行为"必须与 Python golden model 使用同一套规则(尤其 NaN、次正规、f2i 饱和),否则分层回归会在边界用例上长期红 |

> 2D 引擎内部用定点做**屏幕空间的边方程/覆盖判定**(GFX.md §5.2 定为 s32.16),但**顶点与颜色本身始终是 FP32**
> (GFX.md §2.1:顶点格式 `6×f32`)。所以这里没有任何"FP32 ↔ s16.15 转换"要 shader 核做:
> 转换只发生在 2D 引擎写像素那一步(GFX.md §6.3)。**shader 核只做 FP32**。

### 3.4 常量约定

内核经 LAUNCH 启动后从驱动写入的常量区读取参数。汇编器接受 `lui r9, CONST_BASE_HI` 与 `lui r10, FB_BASE_HI`，将 [硬件默认地址](CONFIG.md) 的高 20 位填进指令。默认分别对应 `0x0200_0000` 与 `0x1000_0000`。运行时改写 `FB_BASE` 不会修改已编译的立即数。参数示例为

```
[0]=数据基址 [4]=元素个数 [8]=步长 ...   ← 内核与驱动的约定,文档化为内核注释
```

## 4. 指令格式

**先看字段预算(为什么长这样):** 32 位里必须放下 `opcode[6:0]`、统一谓词字段 `pred[3b]`(这就是 SIMT 每指令谓词化的代价)、目的寄存器 `rd[5b]`,只剩 **17 位**留给功能码与立即数。本文档里所有"看起来奇怪"的地方都源自这个预算。

- **pred 恒在 bits[28:26]**: `[28]=inv(取反)`,`[27:26]=psel(00=p0, 01=p1, 10=p2, 11=p3)`。位置恒定 ⇒ "是否谓词化、是否取反"只需看固定的三位,译码不必按格式分派
- **两处例外(指令没有谓词字段)**,理由各自成立:
  - `fma` 家族(R4 型): 4 个寄存器字段 + opcode 已把 32 位占满(D4)
  - `lui` / `ipdom`(U 型): 立即数要覆盖整个 4KB 对齐地址空间与代码空间,把 3 位 pred 让给立即数才够(§4.2)
- **保留位必须为 0**: 违反 = ILLEGAL_INSTR(§2.6),不算未定义行为

### 4.1 指令格式(共七种:R / I / S / U / B / R4 / setp)

```
┌─R 型 (opcode 0110011)──────────────────────────────────┐
│31..29│28..26│25│24..20│19..15│14..12│11..7│6..0│
│funct4[3:1]│ pred │funct4[0]│ rs2 │ rs1 │funct3│ rd │op │
└────────────────────────────────────────────────────────┘
  funct3=000 → 整数 ALU(funct4 共 16 槽,用 15,留 1 个给扩展)
  funct3=001 → FP32  (funct4 共 16 槽,用 9)
  funct3=010 → Warp 归约与交换(用 5)

┌─I 型 (opcode 0010011 立即数 ALU / 0000011 载入)────────┐
│31..29│28..26│25..20│19..15│14..12│11..7│6..0│
│imm[8:6]│ pred │imm[5:0]│ rs1 │funct3│ rd │op │
└────────────────────────────────────────────────────────┘
  imm9 = sext({imm[8:6], imm[5:0]}) → −256..+255

┌─S 型 (opcode 0100011 存储)─────────────────────────────┐
│31..29│28..26│25│24..20│19..15│14..12│11..7│6..0│
│imm[8:6]│ pred │imm[5]│ rs2 │ rs1 │funct3│imm[4:0]│op │
└────────────────────────────────────────────────────────┘
  imm9 同 I 型;rs2 = 要写入内存的数据

┌─U 型 (opcode 0110111 lui / 1010111 ipdom)──────────────┐
│31..26 (6b)│25..12 (14b)│11..7│6..0│
│        imm[19:0]        │ rd │op │        ← 无 pred 字段
└────────────────────────────────────────────────────────┘
  lui:   rd = sext(imm20) << 12
  ipdom: recov_pc = PC + sext(imm20) << 2

┌─B 型 (opcode 1100011 br.simt)──────────────────────────┐
│31..29│28..26│        25..7 (19b)         │6..0│
│imm[21:19]│ pred │        imm[18:0]         │op │  ← rd/funct3 位并入立即数
└────────────────────────────────────────────────────────┘
  target = PC + sext(imm22) << 2

┌─R4 型 (opcode 1010011,无 pred 字段)────────────────────┐
│31..27│26..25│24..20│19..15│14..12│11..7│6..0│
│ rs3 │funct2│ rs2 │ rs1 │funct3│ rd │op │
└────────────────────────────────────────────────────────┘
  funct3=000 → FP32 fma 家族(funct2 选 4 条)
  funct3=001 → 整数 imad(funct2 必须 00)

┌─setp (opcode 0001011)──────────────────────────────────┐
│31..29│28..26│25│24..20│19..15│14..12│11..7│6..0│
│ cond │ pred │ 0 │ rs2 │ rs1 │family│pdest│op │
└────────────────────────────────────────────────────────┘
  cond[31:29]:   000=eq 001=ne 010=lt 011=ge 100=le 101=gt(110/111 保留)
  family[14:12]: 000=有符号整数 001=无符号整数 010=FP32(其余保留)
  pdest[11:7]:   00001=p1 00010=p2 00011=p3(rd[4:2] 必须为 0,其余值 ILLEGAL_INSTR)
```

### 4.2 立即数范围与"lui 为什么没有谓词"

| 用法 | 位宽 | 范围 | 用途 |
|---|---|---|---|
| I/S 型 imm9 | 9b 有符号 | −256..+255 | 结构体内小偏移、指针步进(±255B 足够覆盖 24B 顶点、32B 共享 tile 槽) |
| U 型 lui | 20b 有符号,`<<12` | −0x8000_0000 .. +0x7FFF_F000 | **全部 4KB 对齐的 32 位物理地址** |
| U 型 ipdom | 20b 有符号,`<<2`,PC 相对 | PC ± 2MB | 代码空间只有 16KB(§2.2),富余 128 倍 |
| B 型 br.simt | 22b 有符号,`<<2`,PC 相对 | PC ± 8MB | 同上 |

`lui` 的三个必用常量都能一条指令装出来:`0x0200_0000`(常量区)= `lui rd, 0x2000`、`0x1000_0000`(帧缓冲)= `lui rd, 0x10000`、`0x8000_0000`(DDR)= `sext(−2^19)<<12`。

> **lui 为什么必须放弃谓词字段**: U 型要同时容纳 `rd[5b]` 与立即数,而 32 位减去 opcode 与 rd 只剩 20 位;若保留 3 位 pred,立即数只剩 17 位,`sext(imm17)<<12` 最大到 `0x0FFF_F000` —— **连帧缓冲基址 0x1000_0000 都够不到**,§7 的 `lui r10, 0x10000` 会直接汇编失败。而"条件地装一个常量"在任何内核里都没有用处,所以这 3 位是纯收益。
>
> **br.simt 为什么反而是 22 位**: 它没有 `rd`、也不需要 `funct3`,`[25:7]` 这 19 位可以整块并入立即数(`br.simt` 本来就不需要 rd/funct3,所以这 19 位全部可用)。两条 PC 相对指令范围不同(±8MB vs ±2MB)不影响正确性,两者都远大于代码空间。

### 4.3 三条编码规则(汇编器/编译器必须遵守)

1. **`fma` 的写回粒度是 active_mask,不是谓词**: 由于 FP 运算非 trapping、无副作用,对不活跃 lane 算出垃圾值是安全的(D4)。但反过来说,**需要比 active_mask 更细的条件累加时不能用 fma**(它没有谓词字段,无法逐 lane 关闭): 应改用带谓词的 `fmul` + `fadd`,或把该计算重排进真正的发散分支。
2. **移位量的 RV trick**: slli/srli/srai 的移位量 = `imm[4:0]`;srli 与 srai 共用 funct3=101,由 `imm[5]`(0/1)区分;`imm[8:6]` 必须为 0。
3. **非法组合一律 ILLEGAL_INSTR**: R 型 funct3=011..111、setp 的保留 cond/family、U 型的保留位、`fma` 的非法 funct2 等。

## 5. 指令集参考

### 5.1 整数 ALU(R 型,funct3=000,funct4 选择)

| 指令 | funct4 | 语义 | 说明 |
|---|---|---|---|
| `add rd, rs1, rs2` | 0000 | rd = rs1 + rs2 | |
| `sub rd, rs1, rs2` | 0001 | rd = rs1 - rs2 | |
| `and rd, rs1, rs2` | 0010 | 按位与 | |
| `or rd, rs1, rs2` | 0011 | 按位或 | |
| `xor rd, rs1, rs2` | 0100 | 按位异或 | |
| `sll rd, rs1, rs2` | 0101 | 逻辑左移 | 移位量 = rs2[4:0] |
| `srl rd, rs1, rs2` | 0110 | 逻辑右移 | |
| `sra rd, rs1, rs2` | 0111 | 算术右移 | |
| `slt rd, rs1, rs2` | 1000 | 有符号比较 | |
| `sltu rd, rs1, rs2` | 1001 | 无符号比较 | |
| `mul rd, rs1, rs2` | 1010 | 32×32→32 | 与 RV32M 一致 |
| `div rd, rs1, rs2` | 1011 | 有符号除法 | 与 RV32M 一致 |
| `divu rd, rs1, rs2` | 1100 | 无符号除法 | |
| `rem rd, rs1, rs2` | 1101 | 有符号余数 | |
| `remu rd, rs1, rs2` | 1110 | 无符号余数 | |

### 5.2 FP32 算术(R 型,funct3=001,funct4 选择)

| 指令 | funct4 | 语义 |
|---|---|---|
| `fadd rd, rs1, rs2` | 0000 | rd = rs1 + rs2 (FP32, RNE) |
| `fsub rd, rs1, rs2` | 0001 | rd = rs1 - rs2 |
| `fmul rd, rs1, rs2` | 0010 | rd = rs1 × rs2 |
| `fmin rd, rs1, rs2` | 0011 | min(与 RV32F 一致) |
| `fmax rd, rs1, rs2` | 0100 | max(与 RV32F 一致) |
| `f2i rd, rs1` | 0101 | FP32 → INT32,向零舍入(rs2 必须为 r0);NaN/溢出的饱和行为见 §3.3 |
| `i2f rd, rs1` | 0110 | INT32 → FP32, RNE;**rs2 同样必须为 r0**(转换类没有第二个源操作数,rs2 非 0 视为保留字段非 0 ⇒ `ILLEGAL_INSTR`) |
| `fdiv rd, rs1, rs2` | 0111 | rd = rs1 ÷ rs2 (FP32, RNE);除零按 IEEE 产生 ±inf/NaN |
| `fsqrt rd, rs1` | 1000 | rd = √rs1 (FP32, RNE);**rs2 必须为 r0**;负数得规范 NaN |

### 5.3 融合乘加(R4 型,opcode 1010011,无谓词)

**funct3 = 000 —— FP32**(舍入: 单次,与 RV32F 的 fmadd 家族语义一致):

| 指令 | funct2 | 语义 |
|---|---|---|
| `fma.f32 rd, rs1, rs2, rs3` | 00 | rd = rs1×rs2 + rs3(单次舍入) |
| `fmsub.f32 rd, rs1, rs2, rs3` | 01 | rd = rs1×rs2 - rs3 |
| `fnmsub.f32 rd, rs1, rs2, rs3` | 10 | rd = -(rs1×rs2) + rs3 |
| `fnmadd.f32 rd, rs1, rs2, rs3` | 11 | rd = -(rs1×rs2) - rs3 |

**funct3 = 001 —— 整数**(funct2 必须为 00):

| 指令 | 语义 |
|---|---|
| `imad rd, rs1, rs2, rs3` | rd = rs1×rs2 + rs3(32 位截断,无舍入概念) |

> **为什么值得多这 1 条指令(D12)**: "基址 + 索引×步长,且乘数已经在寄存器里"这种模式在目标内核里出现 3 次(gouraud 2 次: in/out 指针;早期 matmul 1 次: C 行基址)。写成 `mul`+`add` 是 2 条指令,还要多占一个临时寄存器。硬件上乘法器与加法器本来都有,`imad` 只是把两级串起来,不新增功能单元,面积增量≈0。
> **反例同样重要**: clear 内核故意不用 imad —— 那里的乘数是常量 8/4,单独装进寄存器反而多一条指令,`slli`+`add` 两指令等价 ⇒ imad 的收益来自"乘数已经在寄存器里"的场景(§7.2 的 stride、§7.3 的 N)。这说明加指令也要按数据流判断,不能只看"能省一条"。

### 5.4 比较 → 谓词(setp,opcode 0001011)

`setp.<cond> pdest, rs1, rs2` —— 对 **effective_mask 内的所有 lane** 求值;被谓词屏蔽的 lane 的 pdest **保持原值**(不写)。字段编码见 §4.1: `cond` 在 `[31:29]`、`family` 在 `funct3[14:12]`、`pdest` 在 `rd[11:7]`。

family × cond = **18 种合法编码**:

| cond | 有符号整数(000) | 无符号整数(001) | FP32(010) |
|---|---|---|---|
| eq | `setp.eq` | `setp.eq` | `setp.feq` |
| ne | `setp.ne` | `setp.ne` | `setp.fne` |
| lt | `setp.lt` | `setp.ltu` | `setp.flt` |
| ge | `setp.ge` | `setp.geu` | `setp.fge` |
| le | `setp.le` | `setp.leu` | `setp.fle` |
| gt | `setp.gt` | `setp.gtu` | `setp.fgt` |

- **FP 比较是 IEEE 有序比较**: 任一操作数为 NaN 时 `feq`/`flt`/`fle`/`fge`/`fgt` 全为**假**;**`fne` 定义为 `!feq`**(NaN 时为**真**,等价于 RV32F 的 `feq.s` 再取反)。把这个写死,否则 NaN 路径上 RTL 与参考模型必然分叉
- **没有 le/gt 时的等价写法**(汇编器可利用): `a <= b` ≡ `setp.ge p, b, a`(交换操作数),`a > b` ≡ `setp.lt p, b, a`
- **谓词化 setp 的一条实用性质**: 被屏蔽 lane 的 pdest 不更新 ⇒ `@p2 setp.lt p1, a, b` 等价于 `p1 = p2 ? (a<b) : p1` —— "条件写入"。在没有 `andp`/`orp`(§10)的情况下,这是拼复合条件的主要手段。
- pdest 只能是 p1..p3(p0 恒真、不可写,D9);写 p0 或使用保留位 ⇒ ILLEGAL_INSTR(§2.6)

### 5.5 立即数与常量

**I 型立即数 ALU(opcode 0010011)** —— 共 **9 条**指令,落在 **8 个 funct3 槽**(101 由 `imm[5]` 区分 srli/srai):

| 指令 | funct3 | 语义 |
|---|---|---|
| `addi rd, rs1, imm9` | 000 | rd = rs1 + sext(imm9) |
| `slli rd, rs1, shamt` | 001 | 移位量 = imm[4:0],imm[8:5] 必须为 0 |
| `slti rd, rs1, imm9` | 010 | 有符号 |
| `sltiu rd, rs1, imm9` | 011 | 无符号(注意: 立即数先符号扩展再按无符号比较,与 RV 相同,易踩) |
| `xori rd, rs1, imm9` | 100 | |
| `srli rd, rs1, shamt` | 101 | imm[5]=0;imm[8:6] 必须为 0 |
| `srai rd, rs1, shamt` | 101 | imm[5]=1;imm[8:6] 必须为 0 |
| `ori rd, rs1, imm9` | 110 | |
| `andi rd, rs1, imm9` | 111 | |

**大立即数(U 型,opcode 0110111,无谓词字段、无 funct3)**

| 指令 | 格式 | 语义 |
|---|---|---|
| `lui rd, imm20` | U 型: `imm20[19:14]` 在 [31:26]、`imm20[13:0]` 在 [25:12]、`rd` 在 [11:7]、opcode `[6:0]`（§6.1） | rd = sext(imm20) << 12 |

- **没有谓词字段**(理由见 §4.2);`lui` 立即数写的是 `地址 >> 12`(即 imm20 字段本身),不是地址:要装 `0x1000_0000` 就写 `lui rd, 0x10000`
- 同格式的另一条指令是 §5.7 的 `ipdom`(它把 imm20 当 `(收敛点 − PC) >> 2` 用)
- 用途: 装 4KB 对齐的基址 —— 常量区 `0x0200_0000`、帧缓冲 `0x1000_0000`、DDR `0x8000_0000`、共享内存基址。§7 四个内核的所有 `lui` 都属于这一类
- **非 4KB 对齐的常量需要 2~3 条指令**: addi 的立即数只有 9 位,`lui r, hi+1` + `addi r, r, lo-4096` 只覆盖低 12 位落在 [3840, 4095] 的情形,其他情况要 `lui` + `slli` + `ori` 组合。**因此内核不应现算大常量,而应把参数与常量放进常量内存用 `ld.g` 读**(D8)。`lui` 的立即数按位拼接,不等于"一条指令装任意 32 位常量"
- 反过来,这也是 9 位立即数(而非 12 位)最实际的代价: 它不影响 §7 的目标内核(偏移都在 ±255B 内),但会惩罚"手工构造位模式"的写法 —— 而常量内存路线正好避开它

### 5.6 访存

| 指令 | opcode | funct3 | 语义 |
|---|---|---|---|
| `ld.g rd, imm9(rs1)` | 0000011 | 000 | rd = 全局[rs1 + imm9] |
| `ld.s rd, imm9(rs1)` | 0000011 | 001 | rd = 共享[rs1 + imm9] |
| `st.g rs2, imm9(rs1)` | 0100011 | 000 | 全局[rs1 + imm9] = rs2 |
| `st.s rs2, imm9(rs1)` | 0100011 | 001 | 共享[rs1 + imm9] = rs2 |

- 地址 = 每 lane 的 rs1 + imm9,其中 **imm9 是字节偏移**(有符号,−256..+255,§4.2),**必须 4B 对齐**(未对齐 = BAD_ALIGN 架构错误,§2.6;检测它只需要一个比较器)
- **谓词为假的 lane 不产生访存请求**(不是"请求了但丢弃")—— 这既让尾部屏蔽不会越界访问(§7.2),也直接减少合并器的请求数
- 载入与存储都是 **warp 级**: 8 个 lane 各自给出地址,由合并器按 §3.2 的规则归并
- 没有 `ld.g` 的"立即数偏移超过 9 位"的兜底: 大偏移要先用 `addi`/`imad` 把地址算进寄存器(内核里指针步进的写法就是这个原因)

### 5.7 控制与特殊

| 指令 | opcode | funct3 | 布局 | 说明 |
|---|---|---|---|---|
| `ipdom imm20` | **1010111** | — | U 型(**无谓词**) | `recov_pc ← PC + sext(imm20)<<2`。**只对紧随其后的第一条 br.simt 生效**,用后硬件清"recov 有效位"。汇编器自动生成(附录 A),均匀分支不需要 |
| `bar.sm` | 0101011 | 101 | I 型 | 当前 SM 的全部参与 warp 同步，字段约束同 `bar.sync`，见 §2.4 |
| `bar.sync` | 0101011 | 001 | I 型 | rd/rs1/imm 必须为 0,谓词必须 p0。语义与实现见 §2.4 |
| `exit` | 0101011 | 010 | I 型 | 同上。语义与完成信号实现见 §2.5 |
| `tmov rd, tid` | 0101011 | 011 | I 型 | rd = lane 编号 0..7(rs1 必须 r0) |
| `wmov rd, wid` | 0101011 | 100 | I 型 | rd = warp 全局编号 0..num_warps-1(rs1 必须 r0) |
| — | 0101011 | 000 / 110..111 | — | **保留**(ILLEGAL_INSTR) |

- **为什么 `ipdom` 独占一个 opcode(D19)**: 它与 `bar.sync`/`bar.sm`/`exit`/`tmov`/`wmov` 共用 `0101011` 时,`ipdom` 的 U 型立即数占 `[31:26]+[25:12]`,而 `[14:12]` 正是 funct3 的位置 —— **"用 funct3 选指令"与"imm20 覆盖到 bit 12"互相排斥**:按 funct3 译码则 imm20 低 3 位必须为 0,收敛点只能落在 32B 对齐地址上。所以 `ipdom` 独占 `1010111`(RV 的 custom-0 槽),U 型格式统一为 imm20,`0101011` 留给 5 条 I 型控制指令;代价是多占 1 个 opcode(还有 118 个空位)。完整论证见 `docs/HISTORY.md` §1 D19
- `ipdom` 只能是 U 型的无谓词形式:3 位谓词字段已被并入立即数(§4.2)⇒ "`ipdom` 的谓词必须为 p0"由编码本身保证,不需要额外检查
- **recov 有效位的意义**: 如果没有它,一条忘了配 `ipdom` 的 `br.simt` 会悄悄沿用上一条 `ipdom` 的收敛点,得到"能跑但收敛点错"的内核 —— 这是最难查的一类 bug。加一位 valid、用后即清,使这类错误变成"发散时 recov 无效 → ERR_NO_RECOV 立即暴露"(§2.6)

### 5.8 分支(opcode 1100011)

| 指令 | opcode | 格式 | 语义 |
|---|---|---|---|
| `br.simt label[, reconv]` | 1100011 | B 型: `pred`([28]=inv,[27:26]=psel)在 [28:26]、`imm22` 在 [31:29]+[25:7]、**无 rd、无 funct3**(§6.1) | 谓词为真的 lane 跳到 `PC + sext(imm22)<<2`;`reconv` 给出收敛点(汇编器据此生成 `ipdom`) |

```
br.simt label[, reconv]        ; 谓词字段 = 分支条件([28]=inv, [27:26]=psel)
```

- effective_mask 中谓词为真的 lane 跳转,其余 lane 顺序执行
- 均匀(全部满足/全部不满足)→ 普通跳转,不动栈;发散 → 压 SIMT 栈,精确规则见 §2.3.3
- **reconv 的默认值(PC+4)只对可证明均匀的分支合法**: 一旦发散,`recov_pc = PC+4` 意味着"收敛点就是未跳转路径的入口",taken 路径永远无法抵达。因此汇编器对**无法静态证明均匀**的 `br.simt` 必须要求显式 reconv,否则报汇编错误(附录 A)。把 PC+4 当通用默认是最危险的一处简化:示例里始终显式写了 `, end`,仅凭文字提示很容易读成"PC+4 也行"
- 目标地址 = `PC + sext(imm22)<<2`,范围 ±8MB(§4.2);**PC 相对 ⇒ 同一份内核代码可预加载到任意 SM 的指令 SRAM,无需重定位**
- `j label`(伪指令,@p0)恒为均匀分支,永远不需要收敛点,也不会压栈

### 5.9 伪指令

伪指令**不占编码空间**(只是汇编器记法),所以可以放心给足,免得为了可读性去新增真指令:

| 伪指令 | 展开 | 备注 |
|---|---|---|
| `mov rd, rs` | `add rd, rs, r0` | |
| `not rd, rs` | `xori rd, rs, -1` | 9 位立即数放得下 −1,所以"按位取反"不需要真指令 |
| `neg rd, rs` | `sub rd, r0, rs` | |
| `nop` | `addi r0, r0, 0` | |
| `j label` | `br.simt label`(@p0,不带收敛点、不生成 `ipdom`) | 恒为均匀分支 |

### 5.10 谓词语法

```
@p1  add  r3, r1, r2    ; lane 执行当且仅当 p1[lane]=1
@!p1 st.g 0(r10), r12   ; p1[lane]=0 才执行
add  r3, r1, r2         ; 无前缀 = @p0 = 不谓词化
```

- `@!p0` = 永假 = "关闭该 lane 的此指令",合法且有用(例如占位、调试时整体关掉某条指令)
- 取反位 `[28]` 是**逐 lane** 的: `@!p1 add ...` 在 p1=0 的 lane 上执行、p1=1 的 lane 上不执行
- **没有谓词逻辑运算**(andp/orp/notp,§10): 复合条件用"谓词化 setp 的条件写入"来拼(§5.4)

### 5.11 Warp 归约与交换 (R 型，funct3=010)

| 指令 | funct4 | 运算 |
|---|---|---|
| `reduce.add.f32 rd, rs1, rs2` | 0000 | 按 lane 编号升序依次执行 fadd |
| `reduce.max.f32 rd, rs1, rs2` | 0001 | 按同样顺序执行 fmax |
| `shfl.idx rd, rs1, rs2` | 0010 | 从 lane rs2 取值 |
| `shfl.down rd, rs1, rs2` | 0011 | 从 lane tid + rs2 取值 |
| `shfl.xor rd, rs1, rs2` | 0100 | 从 lane tid XOR rs2 取值 |

- 所有源操作数取指令开始时的值，允许 rd 与任意源重合。只读写 effective_mask 中的 lane。空掩码无操作，其他 funct4 保留。
- 归约以首个有效 lane 的 rs2 为初值，逐个纳入所有有效 lane 的 rs1，每步按 §3 的 FP32 规则舍入，结果广播给所有有效 lane。连续分组可用 rd = rs2 保持标量累加顺序，r0 可提供 +0。全负数求最大值可用负无穷作初值。
- 交换的 rs2 是各目标 lane 自己的无符号 32 位数，计算源编号时不截断也不回绕。若源超界或未参与，目标取自己的 rs1。交换按位复制，广播 lane 0 用 `shfl.idx rd, rs1, r0`。
- 只同步当前 warp 的参与者，不提供跨 warp 屏障或访存排序。

## 6. 编码总表

| opcode[6:0] | 格式 | 内容 |
|---|---|---|
| 0000011 | I | ld.g(000) / ld.s(001) |
| 0001011 | setp | 比较→谓词(18 种编码) |
| 0010011 | I | addi(000) slli(001) slti(010) sltiu(011) xori(100) srli/srai(101) ori(110) andi(111) |
| 0100011 | S | st.g(000) / st.s(001) |
| 0101011 | I | 控制: bar.sync(001) exit(010) tmov(011) wmov(100) bar.sm(101);funct3 = 000 / 110..111 保留 |
| 0110011 | R | funct3=000 整数 ALU(funct4 选 15 条) / funct3=001 FP32(funct4 选 9 条) / funct3=010 Warp 操作(5 条) |
| 0110111 | U | lui(**无谓词**) |
| 1010011 | R4 | funct3=000 fma.f32 家族(4 条) / funct3=001 imad(1 条);**均无谓词** |
| 1010111 | U | ipdom(**无谓词**;RV 的 custom-0 槽,标准 RV 不使用) |
| 1100011 | B | br.simt |
| 其余 118 个 opcode | — | **保留**(opcode 字段 7 位 = 128 个编码,已用 10 个: 见上表的 9 个 + ipdom 的 1010111): 译码为 ILLEGAL_INSTR,留给 §10 的扩展 |

### 6.1 位域占用核对表(逐格式,证明无重叠)

这张表是 §4 那次审计的结论: **每一行的位宽合计都 = 32,且没有任何一位被两个字段同时占用**。建议 RTL 译码器直接按这张表写,并在单元测试里对每条指令做"位域往返"(assembler → 二进制 → disassembler)。

| 格式 | 字段(高位 → 低位) | 位宽合计 |
|---|---|---|
| R | funct4[3:1] 31..29 · pred 28..26 · funct4[0] 25 · rs2 24..20 · rs1 19..15 · funct3 14..12 · rd 11..7 · op 6..0 | 3+3+1+5+5+3+5+7 = 32 |
| I | imm[8:6] 31..29 · pred 28..26 · imm[5:0] 25..20 · rs1 19..15 · funct3 14..12 · rd 11..7 · op 6..0 | 3+3+6+5+3+5+7 = 32 |
| S | imm[8:6] 31..29 · pred 28..26 · imm[5] 25 · rs2 24..20 · rs1 19..15 · funct3 14..12 · imm[4:0] 11..7 · op 6..0 | 3+3+1+5+5+3+5+7 = 32 |
| U | imm[19:14] 31..26 · imm[13:0] 25..12 · rd 11..7 · op 6..0(**无 pred、无 funct3**) | 6+14+5+7 = 32 |
| B | imm[21:19] 31..29 · pred 28..26 · imm[18:0] 25..7 · op 6..0(**无 rd、无 funct3**) | 3+3+19+7 = 32 |
| R4 | rs3 31..27 · funct2 26..25 · rs2 24..20 · rs1 19..15 · funct3 14..12 · rd 11..7 · op 6..0(**无 pred**) | 5+2+5+5+3+5+7 = 32 |
| setp | cond 31..29 · pred 28..26 · 0 25 · rs2 24..20 · rs1 19..15 · family 14..12 · pdest 11..7 · op 6..0 | 3+3+1+5+5+3+5+7 = 32 |

### 6.2 预留的扩展编码(与 §10 路线一一对应)

| 预留位置 | 用途 |
|---|---|
| opcode 0101111 | atomics(与 RV32A 同位,沿用编码习惯) |
| opcode 0000111 / 0100111 | 字节/半字访存(与 RV 的 LOAD-FP/STORE-FP 同位,那里正好空着) |
| opcode 1011011 | ballot/vote 与谓词逻辑(andp/orp/notp) |
| opcode 1011111 / 1101011 / 1111011 | 其余 RV custom 槽(自定义指令的常规去处;`ipdom` 已经用了 custom-0 = 1010111) |
| R 型 funct3=011..111 | 更多整数运算(clz/ctz/abs/min/max 等) |
| R4 型 funct3=010..111 | 更多融合运算,以及 FP 的 fabs/fneg |
| setp 的 cond=110/111 | 更多比较条件(为 FP16 等做准备) |
| R 型 funct4=1111(整数)/1001..1111(FP) | 单操作数扩展槽(fabs/fneg 等;fdiv/fsqrt 已用 0111/1000) |

## 7. 内核示例 —— 用真实内核验证 ISA

**四个内核就是这套 ISA 的验收标准**(§1 的"最小够用"是反推出来的): 完整可汇编版本在 `sw/kernels/`(`clear.S` / `gouraud.S` / `matmul.S`),用 `python3 sw/assembly.py sw/kernels/x.S --format image -o x.bin` 出镜像。

> ⚠️ **§7.1–§7.3 的代码块是"结构示意",不是可直接汇编的源码**: 里面用 `... (kk=1..7 同模式) ...` 这类占位行代表"重复 N 条同类指令"(否则 matmul 要写 60 多行重复的 ld.s/fma)。**把示意直接抄成 `.S` 会汇编失败**(汇编器对未知助记符一律报错,不会静默跳过 —— 静默跳过会产出一个"能汇编但算错"的内核,那更糟)。可汇编的完整版本只以 `sw/kernels/*.S` 为准,那里已经把每一行展开写全。

- **执行前提**: 所有通用寄存器在 warp 启动时清零、p0..p3 为 (真,假,假,假)(§3.1)—— 这条写死之后,"屏蔽 lane 拿陈旧值算垃圾"这类行为才是可复现的,否则 RTL 与参考模型在未初始化寄存器上永远对不齐
- **覆盖面**(如实列出未覆盖项,而不是笼统说"覆盖全部")。分类与 §1 的十类一一对应,便于逐条核对:

| 类别(§1 的条数) | 被内核覆盖 | **未被内核覆盖,必须另做定向单元测试** |
|---|---|---|
| 整数 ALU(15) | `add` `sub` `and` `or` `xor` `mul` `srl`(`anim`) | `sll` `sra` `slt` `sltu` `div` `divu` `rem` `remu`(8 条) |
| FP32 算术(9) | `fadd` `fsub`(§7.4 取负)`fmul`(§7.2) | `fmin` `fmax` `f2i` `i2f` `fdiv` `fsqrt`,以及 NaN/次正规/f2i 饱和/除零/负数开方的边界向量 |
| 融合乘加(5) | `fma.f32`(§7.2/§7.3)、`imad`(§7.2) | `fmsub.f32` `fnmsub.f32` `fnmadd.f32`(符号组合必须逐条测) |
| setp(1 条指令 / 18 种编码) | 条件 `eq` `ne` `lt` `ltu` `flt` | 有符号 `ge` `le` `gt`，无符号 `eq` `ne` `geu` `leu` `gtu`，FP 的 `feq` `fne` `fge` `fle` `fgt`(13 种编码) |
| 立即数 ALU(9) | `addi` `slli`、`srli` `andi` `srai` | `slti` `sltiu` `xori` `ori`(4 条) |
| 大立即数(1) | `lui` | — |
| 访存(4) | `ld.g` `st.g` `ld.s` `st.s`、合并 burst、共享广播 | 子 burst、bank 冲突、BAD_ALIGN 错误路径 |
| 控制与特殊(6) | `ipdom` `bar.sync` `exit` `tmov` `wmov` | `bar.sm`、SIMT_OVF / BAR_DIVERGENT / ERR_NO_RECOV 等**错误路径**,栈深 2 与 8 |
| 分支(1) | `br.simt`(均匀与发散两种情形) | — |
| Warp 归约与交换(5) | — | §5.11 的五条指令，见 `tb/tests/core/test_core.py` |

> 合计 56 条里 **29 条**被示例内核实际执行过，其余 **27 条**另做定向测试(setp 按"1 条指令、18 种编码"计,其中 5 种编码被覆盖，`eq`/`ne`/`lt` 走有符号、`ltu` 走无符号、`flt` 走 FP)。
>
> 这张表的数字是**跑出来的,不是估的**:`sim/simulator --check` 每个内核跑完会打印"指令分布",五个内核的并集即上表(复算脚本见本节末的可执行自检清单)。
>
> **`sw/kernels/` 里还有一个演示内核** `anim.S`(斜条纹背景 + 弹跳菱形块 ⇒ `sim/simulator` 的
> `make anim`):它的价值在"把 ISA 用满"(尾部谓词、循环展开、环绕距离用 `and` 取模)与
> "给人看",详细用法见 `sw/demo/README.md`。2D 引擎的像素工作不再由逐像素内核承担,改由
> `sw/tests/gfx2d_ops/` 的清单用例驱动(见 `sw/frontend/README.md`)。

- **clear/gouraud/matmul 三个内核的分支在每个 warp 内均匀**(循环控制由全体 lane 相同的标量计数器驱动),所以它们**完全不碰 SIMT 栈**;§7.4 专门给一个真发散的 kernel 来验证栈
- **本文档的可执行自检**(改 ISA 或改内核后跑 `cd sim/simulator && make test`):
  - `tests/isa_ref_check.py` —— **文档 §5 的指令表 ↔ 汇编器 ↔ 译码器 三方对照 + 位域往返**:逐条按文档写的操作数形式生成汇编、编码,再用译码器反汇编回来核对 `opcode`/`funct3`/`funct4`/`funct2`/`setp` 的 cond 与 family;还会报出"哪条指令只有散文、没有编码表行"(§5 的 `lui`/`br.simt` 就是这么查出来的)
  - `tests/stack_model_check.py` —— §2.3.3 的分歧/收敛状态机(独立实现),与模拟器的 PC 序列逐条比对
  - `tests/run_tests.py` —— 四个内核的结果校验 + §2.6 的每条架构错误 + 运行模式,共 56 项
  - `tests/*.S` —— 错误路径与栈压力的测试内核(`err_misalign`/`err_bar_div`/`err_deadlock`/`err_recov`/`err_mmio`/`nested7`/`spin`)

### 7.1 clear: 帧缓冲填充 + 逐帧变色(谓词 + 合并访存 + 均匀循环)

[clear.S](../sw/kernels/clear.S) 的常量区前五个字依次为像素数 N、ARGB8888 初始颜色、像素步长、帧号、速度。每个 warp 用一次合并读取得首行 32 B，在私有共享区广播参数。该区从 `wid*32` 开始，无跨 warp 依赖。

颜色按 32 位无符号算术计算。设 `t = frame * speed`，RGB 三通道分别在初始值上加 `t`、`2t`、`3t` 后取三角波，alpha 保持原值。三角波取输入的低 9 位，在 0..255 上升，在 256..511 下降。用 `slli 23` 和 `srai 31` 将 bit 8 扩展为全字掩码，异或后保留低 8 位即可。

每轮 8 个 lane 的像素编号连续，整个 warp 是否继续只取决于下一轮的首像素编号。这个条件在 warp 内一致，省去了预先计算轮数的除法。步长必须等于 `num_warps*8`，单位为像素。最后一轮逐 lane 屏蔽越界写入，N 为零时全部屏蔽。

```text
first = wid * 8
idx = first + tid
do
    if idx < N: store(fb_base + idx * 4, color)
    first += stride_elems
    idx += stride_elems
while first < N
```

[anim.S](../sw/kernels/anim.S) 对方形、边长为 2 的幂的画布使用列遍历。令 `S = max(W, stride_elems)`。当 S 是 2 的幂、N 为 `8*S` 的整数倍且在 1..2²⁶ 之间时，每个 lane 在列内按 S 步进，横坐标固定。每组展开八步，同行的 8 个 lane 连续写入。W 大于总 lane 数时，完成一列后向右移动 `stride_elems` 列继续。

条纹相位的低 6 位放在寄存器高 6 位，`setp.lt` 与零比较即可判断相位 bit 5。低 26 位从 `(y-by) & (W-1)` 开始，随行号一起递增，每次取低位后与 `max(box_size-dx, 0)` 比较即可判断是否位于菱形内部。其余配置回到逐像素路径，用谓词屏蔽越界写入。

### 7.2 gouraud: 顶点变换(FP32 + 谓词化访存 + imad)

[实际内核](../sw/kernels/gouraud.S) 保留每个顶点 6 个 FP32 字的布局。每个 warp 对齐到 32 B 的 8 个紧密顶点占 192 B，恰好 6 行。内核先用连续地址把它们搬进本 warp 独占的共享区，再按 `tid*24` 读取 x、y，变换后写回原位置，最后连续写出 6 行。颜色四个字保持原位。各 warp 使用 `wid*256` 为起点，互不依赖，无需跨 warp 屏障。只剩部分顶点或步长不等于 24 字节时，改用逐字段的谓词访存。

下面用逐字段路径说明矩阵运算和谓词屏蔽。两个路径共用相同的浮点运算顺序。

```
; gouraud.s — 2D 仿射变换顶点 + 颜色透传(多 warp 通用)
; 常量: [0]=in_base [4]=out_base [8]=N [12]=m00 [16]=m01
;       [20]=m10 [24]=m11 [28]=tx [32]=ty [36]=stride_bytes(=24)
; 顶点: {x,y,r,g,b,a} 6×f32 = 24B;输出同布局,写入顶点输出缓冲
; 驱动契约: N ≤ num_warps*8(本内核不做 grid-stride 循环)
        lui   r9, CONST_BASE_HI
        ld.g  r10, 0(r9)          ; in_base
        ld.g  r11, 4(r9)          ; out_base
        ld.g  r12, 8(r9)          ; N
        ld.g  r20, 12(r9)         ; m00
        ld.g  r21, 16(r9)         ; m01
        ld.g  r22, 20(r9)         ; m10
        ld.g  r23, 24(r9)         ; m11
        ld.g  r24, 28(r9)         ; tx
        ld.g  r25, 32(r9)         ; ty
        ld.g  r13, 36(r9)         ; stride_bytes
        tmov  r14, tid
        wmov  r15, wid
        slli  r15, r15, 3
        add   r14, r14, r15       ; idx = tid + wid*8(多 warp 分工;只用 tid 会让多 warp 重复写同一顶点)
        setp.ltu p1, r14, r12     ; idx < N(尾部屏蔽)
        imad  r16, r14, r13, r10  ; in 指针  = in_base  + idx*stride_bytes ← 乘数已在寄存器 ⇒ imad 省一条 mul 和一个临时寄存器
        imad  r17, r14, r13, r11  ; out 指针 = out_base + idx*stride_bytes
        @p1   ld.g  r30, 0(r16)   ; x(被屏蔽 lane 不产生请求 ⇒ 无越界访问)
        @p1   ld.g  r31, 4(r16)   ; y
        fmul  r28, r30, r22       ; m10*x
        fma.f32 r28, r31, r23, r28 ; m11*y + m10*x   ← 屏蔽 lane 在算垃圾(见下面前提)
        fadd  r28, r28, r25       ; + ty → y'
        fmul  r27, r31, r21       ; m01*y
        fma.f32 r30, r30, r20, r27 ; x*m00 + m01*y → x'
        fadd  r30, r30, r24       ; + tx
        mov   r31, r28
        @p1   st.g  0(r17), r30
        @p1   st.g  4(r17), r31
        @p1   ld.g  r30, 8(r16)   ; r
        @p1   st.g  8(r17), r30
        @p1   ld.g  r30, 12(r16)  ; g
        @p1   st.g  12(r17), r30
        @p1   ld.g  r30, 16(r16)  ; b
        @p1   st.g  16(r17), r30
        @p1   ld.g  r30, 20(r16)  ; a
        @p1   st.g  20(r17), r30
        exit
```

**必须说清的两个前提(缺一个都会静默算错)**:

1. **屏蔽 lane 会拿"没被加载的寄存器"参与 FP 运算**: `@p1 ld.g` 让屏蔽 lane 不产生请求 ⇒ 它们的 r30/r31 是陈旧值(由 §3.1 的"启动清零"保证可复现),后面几条 `fmul`/`fma`/`fadd` 照样在算 —— 注意 **`fma` 没有谓词字段**,无法逐 lane 关闭。这**只有在 (a) FP 非 trapping 且无副作用、(b) 结果最终被 `@p1` 屏蔽的 `st.g` 挡住,这两条同时成立时才无害**。内核作者必须自己确认结果不会绕过谓词写回(例如不要把它写进共享内存给别的 lane 用)
2. **索引里必须带 `wid`**:只用 `tid` 时,num_warps > 1 会让所有 warp 处理同一批顶点(重复写同一片输出),而 N > 8 的顶点被静默丢掉

**合并效果**。在 32 B 对齐的缓冲区中，8 个相隔 24 B 的 x 字段分布在 6 行。逐字段搬运 6 个分量会发出 36 个行读请求，整行路径只需 6 个。单个 warp 的 8 个 lane 同时访问共享区内的 x 或 y 时，同一 bank 有两个不同地址，需分两轮服务。

**这个内核验证了什么**: FP32 三条算术路径与 `fma` 单次舍入、谓词化载入/存储(尾部不越界)、`imad` 地址计算、常量内存读取、每 lane 独立的地址计算。

### 7.3 matmul: 32×32×32 FP32(共享内存 + barrier + FMA + 合并访存)

[matmul.S](../sw/kernels/matmul.S) 固定 M = N = K = 32，A 列主序，B、C 行主序。常量区字节偏移 0、4、8 给出 A、B、C 基址，偏移 12、16、20 保留 M、N、K。偏移 24 写 `num_warps*8`，为 0 时兼容旧参数块，由 warp 0 搬完整个 B。使用 1..4 个 warp，按顺序计算前 `num_warps*8` 行。跨 warp 共享 B，需单 SM 启动。

| 共享区字节范围 | 内容 | 搬运与读取 |
|---|---|---|
| [0,4096) | B 的 32 行 | warp w 从第 w 行开始，按 warp 数步进。每行分四笔 32 B 读取 |
| [4096,8192) | 每个 warp 的 8 行 A | 各 warp 独占 1 KiB。固定 k 时，8 个 lane 搬入连续的 8 个行分量。计算时按行广播 |

每个 warp 先借自己的 A 区首行分发常量，再覆盖为 A 数据。搬入 A、B 时将 k 映射到 `k ^ 24`，使顺序读取共享区时仍按 24..31、16..23、8..15、0..7 累加，保留原有逐次 FP32 舍入顺序。搬完只执行一次 `bar.sync`。之后两个区域只读，直至退出。

一个 warp 分两组各计算 4 行。每个 lane 负责列 `tid + 8*j`，其中 j 为 0..3。每组用 r1..r16 保持 16 个累加器，用 r17..r20 读取 A、r21..r24 读取 B。每个 k 对应一个 4×4 外积。

```text
for row in [8*wid, 8*wid+4]:
    acc[4][4] = 0
    for t in 0..31:                         # 汇编按四个 t 展开
        a[i] = A_shared[wid][t][row%8+i]   # i = 0..3，warp 内广播
        b[j] = B_shared[t][tid+8*j]        # j = 0..3，lane 连续
        acc[i][j] = fma(a[i], b[j], acc[i][j])
    C[row+i][tid+8*j] = acc[i][j]          # 每条 st.g 合并为 32 B
```

共享读和 FMA 交错发射。每组写回 16 次，省去在共享区转置 C 的步骤。完整矩阵需读 A 和 B 各 128 笔、常量 4 笔，写 C 128 笔。镜像为 32 B 头部和 226 条指令。实测数据见[性能分析](../sim/run-sim/PERF.md)。

### 7.4 abs: 逐 lane 条件(真实发散 —— 验证 SIMT 栈)

§7.1-§7.3 的分支**全部均匀**,一个都没碰 SIMT 栈;而栈是整套 ISA 里最难、最容易错的部件(所以 §7.4 专门放了真发散内核来验它)。验收必须有一个真发散的 kernel:

```
; abs.s — y[i] = |x[i]|,用 if/else 逼出真实发散(relu 是同形写法:把 neg 块换成 `mov r14, r0`)
; 常量: [0]=base [4]=N(元素为 FP32);驱动契约: N ≤ num_warps*8
        lui   r9, CONST_BASE_HI
        ld.g  r10, 0(r9)          ; base
        ld.g  r11, 4(r9)          ; N
        tmov  r12, tid
        wmov  r13, wid
        slli  r13, r13, 3
        add   r12, r12, r13       ; idx = tid + wid*8
        setp.ltu p1, r12, r11     ; 尾部屏蔽
        slli  r13, r12, 2
        add   r13, r13, r10       ; 元素地址 = base + idx*4
        @p1   ld.g  r14, 0(r13)   ; x
        setp.flt p2, r14, r0      ; p2 = (x < 0) —— 与 +0.0f 比较(r0 的位型就是 +0.0f)
        ipdom join                ; 由汇编器自动生成,这里写出来是为了看见代价
        @p2   br.simt neg, join   ; ← 真正的发散点:x < 0 的 lane 走 neg,其余走 fall-through
        j join                    ; then 路径(x ≥ 0)什么都不做,直接去收敛点
neg:
        fsub  r14, r0, r14        ; x < 0 ⇒ -x
join:                             ; 两条路径在此会合;此处的指令只以"完整 mask"执行一次
        @p1   st.g 0(r13), r14
        exit
```

**这个内核要验证的 6 件事**(与 §2.3.3 的规则一一对应):

| # | 断言 | 为什么容易做错 |
|---|---|---|
| 1 | `br.simt` 部分 lane 跳转时压栈,帧内容 = `{recov_pc, fall_pc, mask_full, mask_pending, pending}` | 帧少一个字段时单层看不出来,嵌套必错 |
| 2 | taken 路径(`neg`)**先**执行 | 顺序反了结果仍"看起来对",但与 golden model 对不齐 |
| 3 | `neg` 路径落到 `join` 时 `pending = 0` ⇒ `pending ← 1`、切回未跳转 lane(x ≥ 0)并跳到 `fall_pc`(即 `j join`),**此时不执行 `join`** | 这里多执行一次会让 store 提前发生 |
| 4 | 未跳转 lane 执行 `j join` 落到 `join` 时 `pending = 1` ⇒ 弹栈,`active_mask` 恢复全 1 | 忘了弹栈会让后续指令一直以半个 mask 执行 |
| 5 | `join` 处的 `st.g` 以完整 mask 执行**一次** | |
| 6 | 全 lane 同号时**不压栈**(均匀分支,走 §2.3.1 的第二种) | 用全正、全负两个向量各跑一遍即可覆盖 |

- **嵌套发散**(if 里套 if)按同一模式再套一层即测栈深 2;栈深 8 的边界用 8 层嵌套的合成内核做压力测试(§2.6 的 SIMT_OVF 路径)
- `setp.flt p2, r14, r0` 是"与 +0.0f 比较": 若 x 是 −0.0f,`flt` 结果为假(−0.0 == +0.0),即"−0 不算负" —— 与 IEEE 语义一致,而这类边界值必须出现在测试向量里,否则实现者很容易写出"看符号位"的错误版本
- **逐 lane 迭代次数不同的循环也能正确执行**(只要收敛点设在循环出口): 但这会让每次迭代都付压栈/切换代价,这正是 §7.1 坚持用标量循环次数的原因,也是 §10 要加 ballot/vote 的原因

## 8. 微架构注释(与 RV32IMF 的映射)

| 模块 | 实现建议 |
|---|---|
| lane 数据通路 | 每个 lane 具有整数 ALU。每个 SM 的 4 个 warp 共享通用 FPU，按 warp 和 lane 标签返回标量结果。`EXTRA_FADD=1` 为奇数槽的 FP32 加减提供独立通路 |
| 寄存器堆 | 每 warp: 8 lane × 32 × 32b = 1KB,每 lane 独立 2R1W bank —— 无跨 lane 端口,设计简单 |
| **寄存器初值** | warp 启动时清零全部通用寄存器与 p1..p3(§3.1)。实现可以是 launch 时花几个周期刷寄存器堆,或每 lane 加一位 valid、读未写过的寄存器返回 0。目的只有一个: 让"屏蔽 lane 拿着没加载的寄存器参与运算"产生的垃圾值是**确定值**,否则 RTL 与参考模型永远无法逐位对齐 |
| fma 三操作数 | 2 周期读操作数(rs1/rs2 第 1 周期,rs3 第 2 周期)或 3 读口;in-order 核只需停一拍,多 warp 交错掩盖 |
| 合并器 | warp LSU 内比较 8 个 lane 地址 → 生成 burst 请求队列;同地址→广播;屏蔽 lane 剔除 —— §3.2 的四种情形直接对应四段逻辑 |
| SIMT 栈 | 每 warp 8 深 × `{recov_pc, fall_pc, mask_full, mask_pending, pending}`(≈3×32b/帧,§2.3.2);"路径完成"就是一个"PC == 栈顶 recov_pc"比较器 + `pending` 状态机 |
| recov 寄存器 | 每 warp 一个 32b recov + 1 位 valid;`ipdom` 写入并置 valid,`br.simt` 用后清 valid;发散时 valid=0 ⇒ ERR_NO_RECOV(§2.6) |
| barrier | 每 SM 一个屏障实例。RTL 用 `warp_bar` 记录到达情况，并用 `bar_pending` 等待写回完成（§2.4） |
| 错误状态 | 每 SM 一个错误码寄存器 + 停机逻辑(§2.6 的表);MMIO 可读、host 可复位 |
| 调度 | 4 warp 轮流分派(**FGMT**,fine-grained multi-threading:每周期从"就绪"的 warp 里挑一个发射,访存/barrier 挂起的 warp 让出);其余 warp 掩盖延迟 —— GPU 的核心思想 |
| 写缓冲 | 每 SM 一个小的全局写合并缓冲(write-combine buffer,8 项 × 32B 行):`st.g` 先入缓冲、按地址合并;**`exit`、`bar.sync` 和 `bar.sm` 负责冲刷**(§2.4/§2.5 的可见性保证都依赖它)。正在交给写引擎的那一项**不再接受合并** —— 它的数据已经拍进写引擎的寄存器,之后再合进来的字永远写不出去 |
| 取指 | 每 SM 的 4 个 warp 共享**一个**指令 SRAM 读口:每周期最多发 1 次读(轮转仲裁,不允许某个 warp 饿死);同一拍里 PC 相同的 warp **共用这一次回读**(同地址合并),不重复读 —— 内核入口、`bar.sync` 放行之后、锁步循环都属于这种情况 |
| 指令存储 | CP 预加载内核到 SM 指令 SRAM，每个 bank 为 16 KB，两个 bank 支持预加载，无 icache |
| 共享存储 | 每 SM 16 KB，8 个独立的 32 位单端口 bank，按 `addr[4:2]` 选 bank（§3.2）。与指令 SRAM 分开 |

### 8.1 性能模型(设计目标值 —— 不是实测值)

写内核的人需要知道"什么贵",所以给出目标值。这些数字是设计意图,**首次综合/仿真后必须回来标定**,并把实测值补在本表里(否则它会变成一份没人信的文档)。

| 项 | 目标 | 说明 |
|---|---|---|
| 分派 | 1 条指令/周期/SM | 4 warp 轮转(FGMT);每 warp 一条指令覆盖 8 lane ⇒ 目标 8 lane-指令/周期 |
| 均匀分支 | 不压栈、不切 mask | 但每条条件分支前仍有 1 条 `ipdom`(汇编器生成)—— 所以 §2.3.1 说的"零开销"指的是**不付栈的代价**,不是零指令 |
| 发散分支 | 压栈 1~2 周期,两条路径**串行**执行 | 发散块的墙钟时间 ≈ 两条路径时间之和,所以内核应尽量均匀 |
| FP32 算术 | 加减乘/比较/转换全流水;`fdiv`/`fsqrt` 迭代多周期 | 迭代单元按槽位反压，靠多 warp 掩盖延迟 |
| `div`/`divu`/`rem` | 多周期(迭代式除法) | 尽量放在循环外。§7.1 使用首像素比较省去除法 |
| `ld.g`/`st.g` | 合并成 burst 时 1 次请求;分散时最多 8 次 | 延迟靠多 warp 掩盖(§3.2 四种情形) |
| `ld.s`/`st.s` | 无冲突及广播各需 1 轮，同 bank 异地址串行化 | 模块接口延迟为 1 拍加服务轮数，见 SPEC.md §3.4 |
| 指令 SRAM | 32 B 头下可加载 4088 条 | §7.3 的 matmul 静态 226 条，4 warp 时动态每 warp 1,991 条 |

**当前功能模拟器实测**　基线 `1dcd87b`，4 warp 常驻 SM0，默认 Kconfig。下表的周期只覆盖 SM 执行，统计单位为每 warp 发射一条指令。共享存储冲突计时按各非空 bank 的额外地址数求和，真实硬件各 bank 并行。全局访存行数单列，不直接折算成周期。

| 内核 | 输入 | 模型周期 | warp 指令 | 32 B 全局行请求 | barrier 到达次数 |
|---|---|---:|---:|---:|---:|
| clear | `--fb 32x1` | 240 | 240 | 8 | 0 |
| gouraud | 32 个顶点 | 280 | 280 | 60 | 0 |
| abs | 32 个元素 | 72 | 72 | 16 | 0 |
| anim | 64×64 | 5,236 | 5,236 | 520 | 0 |
| matmul | 32×32×32 | 7,964 | 7,964 | 388 | 4 |

复跑时在 `sim/simulator` 下执行 `make run KERNEL=matmul ARGS="--warps 4"`，换成 clear 时补 `--fb 32x1`。matmul 做 32,768 个标量 MAC，相当于每条 warp 指令平均完成 4.11 个标量 MAC。四个 warp 各到达同一次屏障。全系统 RTL 的 [39,465 个工作周期](../sim/run-sim/PERF.md) 还包含提交、等待与真实访存延迟。不能据此推断另一种精度和形状的加速倍数。

> **内核优化的优先级(收益/成本排序)**: ① 提高访存合并度 → ② 用均匀分支替掉发散分支 → ③ 消除共享 bank 冲突 → ④ 用 `imad`/`fma` 合并指令 → ⑤ 把 `div`/`rem` 移出循环。这也解释了为什么 §7.3 的 A 列主序和 tile 布局值得在文档里写清楚: 它们属于第 ①③ 类收益,改一行布局就能换来成倍的访存效率。

## 9. 设计决策记录 (ADR)

每项决策的一句话结论。**完整的取舍理由、被否决的备选与代价分析**见 `docs/HISTORY.md` §1;正文里凡是"为什么不能这么做"的约束,出处都在这里。

| # | 决策 | 一句话理由(详细论证见 HISTORY) |
|---|---|---|
| D1 | warp = 8 lane | 简单规模;4 warp × 8 lane = 32 线程/SM,与 `<<<num_warps, 8>>>` 对齐 |
| D2 | `pred` 统一在 [28:26],I/S 型 imm 压缩为 9b | 谓词化是每条指令都要用的东西,位置恒定 ⇒ 译码一条路径;代价是 I/S 立即数只有 ±255 |
| D3 | 仅 32 位字访问 | 合并器简化一个数量级;字节打包用逻辑指令 |
| D4 | `fma` 无谓词字段 | R4 型没有空位;active mask 已屏蔽已退出的 lane,前提是 FP 非 trapping、无副作用 |
| D5 | `exit` 必须均匀 | 非均匀退出语义复杂;尾部处理走谓词 |
| D6 | 全部 warp 常驻,无多波次 | barrier = kernel 级同步,概念清晰;代价是每 kernel ≤ 8 warp(用 barrier 时 ≤ 4) |
| D7 | 单实例 barrier + 同 SM 约束 | 硬件只需一个到达计数器;命名/跨 SM barrier 留待扩展 |
| D8 | 参数走常量内存 | 无 ABI 负担,合并器广播读零额外硬件;代价是每次读参数都过访存路径 |
| D9 | `setp` 目标仅 p1..p3 | p0 硬连线恒真;`@!p` 覆盖取反需求 |
| D10 | `br.simt` 显式收敛点操作数 | 硬件不做分支预测、不做收敛推断;代价是每条条件分支前多 1 条 `ipdom` |
| D11 | 无 atomics / ballot | 初版内核不需要。连续像素可直接用 warp 首像素控制回跳，见 §7.1 |
| D12 | 整数 `imad`(R4 型 funct3=001) | 硬件复用已有乘加器,面积增量≈0;目标内核里出现 3 次 |
| D13 | `setp` 用 R 型字段位置:`cond[31:29]` + `family=funct3` + `pdest=rd` | 早期的图示有两处位域重复占用、无法译码;改后顺带把比较条件扩到 6 个 |
| D14 | 非法情形一律做成**可检测的架构错误** | 栈溢出/未对齐/发散中 barrier 都能用 1~2 个比较器检出;"未定义行为"在仿真里表现为安静的错数据 |
| D15 | SIMT 栈帧含 `fall_pc` 与 `mask_pending` | 缺 `fall_pc` 无法恢复嵌套发散的 else 入口;缺 `mask_pending` 无法反推未执行 lane |
| D16 | `lui`/`ipdom` 放弃谓词字段,换 20 位立即数 | 保留 pred 则立即数够不到 0x1000_0000;而"条件地装常量"没有用途 |
| D17 | LAUNCH 带 `flags`,CP 校验 barrier | 让"`bar.sync` 要求 num_warps ≤ 4 且同 SM"从口头约定变成可强制的分发前置条件 |
| D18 | warp 启动时寄存器与谓词清零 | 让屏蔽 lane 的垃圾值确定化,参考模型才能逐位对齐 |
| D19 | `ipdom` 独占 opcode `1010111` | 与 `bar.sync` 共用 opcode 时,funct3 与 imm20 低 3 位互斥 ⇒ 收敛点只能 32B 对齐 |
| D20 | GEMM 使用独立 CP 命令 | 保留现有 SIMT 指令。INT8 命令和当前标量模型见 CMDS.md §6.11，专用阵列待验证 |

> 跨文档待定项见 CMDS §13;顶点格式已由 GFX §2.1 定死(`6×f32 = 24B`),shader 核侧没有任何定点转换(§3.3)。

## 10. 已知限制与扩展路线

**限制(故意为之,每一条都写清后果):**

- 无字节/半字访存;无本地内存/栈(不可递归,因此也没有栈指针);无异常陷阱(非法情形改为可检测的架构错误,§2.6)
- 无 FP64/FP16;浮点只有 FP32(含 `fdiv`/`fsqrt`)
- 每 kernel ≤ 8 warp（`bar.sync` 要求 ≤ 4 且同 SM，`bar.sm` 仅同步本 SM）;SIMT 栈深 8;每 bank 4096 字（含镜像头）
- 无 atomics、无 ballot/vote、无 tex.sample、无 icache（镜像大小受 §2.2 限制）
- **发散块内的路径不能"跳出去"**(必须先汇到收敛点,§2.3.4)—— 解除它需要 convergence barrier 或每 lane PC
- `fabs`/`fneg` 需要掩码,而掩码的构造代价取决于对齐: `fneg` 的 0x8000_0000 恰好 4KB 对齐(`lui rX, -0x80000`)+ `xor` = 2 条指令;**`fabs` 的 0x7FFF_FFFF 不是 4KB 对齐**,按 §5.5 要 2~3 条指令 ⇒ 在循环里很贵。这也是把 fabs/fneg 放进扩展路线的原因(或者把两个掩码预置在常量内存里、用 `ld.g` 读一次复用)

**推理路径的现有限制**　首版 TinyGPT 使用现有指令。每字存 4 个 INT8，先左移目标字节至最高位，再算术右移 24 位完成符号扩展。打包时每字由一个 lane 写入。`f2i` 向零截断，实现最近偶数舍入需检查余数、符号与整数奇偶。归约屏障限同一 SM。算子迁移顺序和数值误差见 [推理验收](TINYGPT.md)。

**可选 ISA 扩展**　以下顺序只用于 ISA 设计讨论。

| 优先级 | 扩展 | 为什么排这里 | 代价 |
|---|---|---|---|
| 1 | ballot / vote(active mask → 寄存器、any/all) | 归约类内核的钥匙,也是"逐 lane 循环"的钥匙 —— §7.1/§7.4 的写法都是被它的缺失逼出来的;硬件上只是把 active mask 读出来 | 极小 |
| 2 | 谓词逻辑 andp / orp / notp | 目前只能靠"谓词化 setp 的条件写入"(§5.4)凑复合条件,表达力有限 | 小(谓词 ALU) |
| 3 | **多字向量访存** | 实测访存与 bank 冲突后再决定是否扩展，需定义部分 lane 屏蔽、对齐与越界语义 | 中，需调整 SRAM 与合并器 |
| 4 | fabs / fneg | 像素着色迟早要用;当前连 fabs/fneg 都得绕常量内存 | 小(逻辑/符号位) |
| 5 | byte/half 访存 + 打包/解包 | 纹理与帧缓冲的按通道访问;D3 的简化正是从这里省下来的;也是 INT8 量化的前提(与第 6 条配合) | 合并器要处理混合宽度 |
| 6 | **点积 / warp 级 mma(可选)** —— 建议先做 4 路 INT8 点积(类 `dp4a`),需要时再上 `mma` | **只在量化推理成为主负载时才做**(D20): 8×8 阵列 @200MHz ≈ 12.8 GMAC/s,比现在的 SIMT 核快 ~12×;但同样的峰值用独立矩阵引擎取得更省事 —— `mma` 要同时动寄存器堆、共享内存读口数、调度与分歧语义,还得强制"必须均匀执行"(与 `bar.sync` 同规则的错误检查) | 大(新功能单元 + 共享多读口 + 新的 warp 协作语义) |
| 7 | atomics(建议 opcode 0101111,与 RV32A 同位) | 输出累加归约、直方图 | 中等,需定义内存序 |
| 8 | convergence barrier / 每 lane PC | 解除"发散块内不能跳出去"的限制(可参考 NVIDIA Volta 的每线程 PC) | 大(栈机制重构) |
| 9 | 命名 barrier / 跨 SM barrier / 多波次调度 | 解除 warp 数上限与 SM 绑定 | 大(调度器 + 同步) |
| 10 | FP16、tex.sample、local memory | 纹理/矩阵负载与栈式分配 | 各自独立,可按需插入 |

> 第 3 条与第 6 条的关系:先做多字访存(便宜、收益面广);核内矩阵运算只在 INT8 量化成为主负载时才谈 —— 若只是想让 GEMM 变快,正确答案是独立矩阵引擎(D20、`CMDS.md` §6.11)。

## 附录 A: 汇编语法约定

```
寄存器: r0..r31(小写 r), 谓词: p0..p3
谓词前缀: @p1 / @!p1(省略 = @p0)
标签: name:
分支:
    br.simt target[, reconv]      ; 谓词字段即分支条件
      - 汇编器为每条"无法静态证明均匀"的 br.simt 生成前置 ipdom(§5.7)
      - 均匀分支(如 @p0 的 j)不生成 ipdom
      - 可能发散却省略 reconv ⇒ 汇编错误(§5.8)—— 这是最容易被放过的一条
伪指令: mov / not / neg / nop / j label(§5.9)
立即数: 十进制或 0x 十六进制
    - I/S 型立即数为 ±255,**单位是字节**(定义与范围表见 §4.2,§5.6 只用不改)
    - lui 的立即数是 20 位、按 sext(imm20)<<12 解释 ⇒ 只写 4KB 对齐的值
    - 任意 32 位非常量需要 2~3 条指令构造(§5.5): 能放进常量内存就别现算
特殊操作数: `tid`(0..7)、`wid`(0..num_warps-1)—— 只能作为 `tmov`/`wmov` 的第二个操作数(§3.1、§5.7)
注释: ; 或 #
内核元数据: 需带 {entry, uses_barrier},供 CP 生成 LAUNCH 的 flags 并做校验(§2.2、D17)
MMIO: CP 状态、错误码、`sm_done` 的地址与位定义见 CMDS.md(本文档只规定语义)
```

## 附录 B: 变更记录

| # | 版本 | 变更摘要 |
|---|---|---|
| 1 | v0.1 → v0.2 | 修正 `setp` 位域重复占用(D13)与 `ipdom` 共用 opcode(D19);`f2i` 的 NaN/溢出行为按 RV32F 饱和语义定死;非法情形统一改为可检测的架构错误(D14) |
| 2 | v0.3 | 新增反推验证:四个内核逐条核对、动态指令统计与 IPC 实测(§7、§8.1);补 `divu` 的必要性论证与循环写法的修正 |
| 3 | v0.4 | 与 GFX.md 闭环:顶点格式定为 `6×f32`(§3.3/§7.2 只引用);清除对计划文档的功能性引用;修正指向不存在小节的两处引用 |
| 4 | v0.5 | 手册化:§9 的 ADR 压缩为结论表(完整论证移至 `docs/HISTORY.md` §1),删去正文里的版本考古叙述,附录只保留版本摘要 |
| 5 | v0.6 | 共享内存冲突代价口径写清:8 bank 并行,轮数 = 最忙 bank 的不同地址数(§3.2、§8.1),对应 RTL `shared_mem.sv`;模拟器的 `Σ(...)` 明确标为保守计费 |
| 6 | v0.6(本次) | 实现回填:`wmov` 取的是**全局** `wid`(SM1 的基址 = `WARPS_PER_SM`),与 §1 的 `MAX_WARP_ID`、§2.2 的"SM 内槽号 = `wid mod 4`"一致;正文规则不变 |
| 7 | v0.7 | §8 补取指口与写缓冲两条实现约束:4 warp 共享 1 个指令 SRAM 读口、同拍同 PC 只读一次;写缓冲正在交出的那一项拒绝新合并 |
| 8 | v0.8(本次) | 修正 §7.1 `clear` 内核的取色注释:`RGBA8888` → **ARGB8888**（与 GFX §2.2 的帧缓冲位型、`0xFF00FF00` 不透明绿一致）；规则本身无变化 |
| 9 | v0.9 | 浮点除法/开方纳入 ISA：R 型 funct4=`0111` 的 `fdiv`、`1000` 的 `fsqrt`（rs2 必须为 r0）；补充 §3.3/§5.2 语义、§4.1 槽位、§6.2 扩展路线、§7 覆盖与 §10 限制；汇编器/模拟器/核心译码同步 |
| 10 | v0.10 | §2.2、§3.1、§7 和 §8 更新部分 SM 启动、寄存器占用、顶点整行搬运、B 块协作搬运、C 块写回和同步。 |
| 11 | v0.11 | 同步镜像与可执行代码预算、符号基址和当前五内核发射统计。明确 INT8 拆包及最近偶数舍入要求。 |
| 12 | v0.12 | §5.11 增加两条有序 FP32 归约和三条 lane 交换指令，明确有效掩码、累加初值和越界规则。 |
| 13 | v0.13 | §2.4 和 §5.7 新增 SM 局部屏障 `bar.sm`，保留 `bar.sync` 的镜像级限制。 |

> 每条改动的理由与被否决的方案见 `docs/HISTORY.md`;逐条提交记录见 `git log`。

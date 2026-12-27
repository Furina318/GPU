# 设计决策与变更历史(存档)

版本 1.2 · 本文件**不是手册**,是"为什么这么定"的档案馆:在线手册(ISA / CMDS / GFX / SPEC / grammer)只讲**现在成立的规则**,

需要追溯取舍过程、被否掉的方案、跨文档冲突的处置时查这里。逐条提交历史见 `git log`。

| 版本 | 总结 |
|---|---|
| 未发布 | [流式推理](../sw/ai/README.md#rtl-安静流式输出)在收到设备 ID 后逐字符输出。新增受控角色与目标物评估。SM 以有效掩码发射运算，复用按列比例与偏置，[GEMV](../hw/rtl/tensor/README.md#单行模式)边读取第八列边计算点积。 |
| 未发布 | [SM 前向算子](../sw/ai/sm/README.md#其余算子的分工)按行并行 LayerNorm 和激活量化，按列分组还原投影并计算 GELU。新增四种调度的 RTL 差分，支持[固定词表继续训练和留出故事对照](../sw/ai/README.md#扩大语料并评估续写)。 |
| 未发布 | [注意力优化](../sw/ai/sm/README.md#注意力分工)在 warp 私有共享区复用概率，双 SM 并行预填充，单步解码按头分工。保留五种调度用于差分，并支持可重放的温度和 top-p 采样。 |
| 未发布 | [双模式矩阵引擎](../hw/rtl/tensor/README.md)合并连续行突发，同一组 64 个乘法器执行外积或点积。[TinyGPT 前向](../sw/ai/sm/README.md)用常驻镜像执行其余算子，KV 驻留 DDR。增加文本输入、指令模拟器和逐周期两种后端及离线逐层对拍。 |
| 未发布 | [TinyGPT 联合生成](../sw/ai/PERF.md#14-在线联合推理)沿用单 MAC 的命令格式。使用 [8×8 阵列](../hw/rtl/tensor/README.md)复用每个 32 位读回字，控制转置布局和分段的成本。每个请求提交 272 条命令，第 64 条揭示 CP 忽略已回卷 TAIL 的问题。修复硬件与 C++ 的队尾判断，驱动可自然循环提交。 |
| 未发布 | 修正 [2D 清错位序](GFX.md#72-状态寄存器) 和 [满 16 KiB 镜像装载](../hw/rtl/cp/cp.md#93-流式装载)。取指单元在交付 `exit` 后停止预取，真实越界时报告故障 PC。新增容量边界、末字退出与越界、双 SM 启动和清错隔离四项回归。 |
| v0.42 | `1dcd87b` 统一 [硬件接口与 Kconfig](CONFIG.md)，增加只读性能日志，修复减少 warp 数后残留预取，优化命令提交、矩阵乘和动画。与 `4b16441` 比较的 [性能分析](../sim/run-sim/PERF.md) 区分测试台与内核贡献。 |
| v0.41 | `4b16441` 修复 SM 部分行旁路、屏障、错误恢复、异步依赖和镜像双缓冲，按实际 warp 数启动 SM1。取指端本地跳转不再遗留分支响应。共享存储按 bank 同步访问，gouraud 连续搬运顶点，anim 预读调色板，matmul 分工读取 B，并经共享区重排后整行写出 C。全系统测试台改按上升沿计周期，旧记录中每个全系统时钟计了两次，独立模块回归口径不变。 |
| v0.40 | 流水线写回/取指状态合并：①`exu` 的 FPU/MDU 完成直接进入 `E_WB` 写回拍，LSU/单拍 ALU 采用组合写回，正常路径删除 `E_DONE`；`E_DONE` 仅保留给非法指令收尾；`core` 的 `ex_en` 增加 `!wb_valid` 门控，避免写回拍重复发射；②`core` 删除 `W_DEC`：`dec_out.valid` 在 `W_IDLE` 直接锁存 `dec_lat` 并对非 illegal/barrier/exit 指令提前发 `ex_en`，`W_EXEC` 用 `!ex_en` 防重复发射，fetch 在 `dec_in_v` 时不再覆盖；③周期收益（同 SoC 二进制，W_DEC 前→后）：clear 1750→1624（-7.2%）、gouraud 5684→5656（-0.5%）、matmul 113652→108892（-4.2%）、abs 1064→1036（-2.6%）、anim 47306→39816（-15.8%）、hybrid 9422→8176（-13.2%）；FP 指令边际 18→17 拍/条；④`core` 18/18、`fpu` 18/18、全量 27 DUT/236、SoC check、lint 59 modules、doc consistency 通过；收益明显，保留本次修改 |
| v0.39 | RV32F `fdiv`/`fsqrt` 进入 ISA:①`core_pkg` 增加 `FPU_FDIV=100_0000`/`FPU_FSQRT=110_0000`,`decode` 增加 funct4=0111/1000,fsqrt 要求 rs2=r0;②汇编器 `fdiv`/`fsqrt`(两操作数)/反汇编、simulator `fp_r` 与译码、ISA §3.3/§4.1/§5.2/§6.2/§7/§10 同步;③新增 core `test_fdiv_fsqrt`(10/4、sqrt4、10/0、sqrt(-1));④`fpu` 18/18、core 18/18、全量 27 DUT/236、`simulator test` 122/122、ISA/doc consistency 通过 |
| v0.38 | FMA 近中点 1-ulp 舍入修复：①`fma_unit` 的 stage1 仍保留 64 位对齐窗口/24 位 drop/27 位 far，但在 stage2 `full_signed` 上注入 `deep_corr=±1`（按 p/c 残余项符号），使减法借位/加法进位能穿过窗口低位零；②仍是 3 级流水，只增加 3 位有符号组合修正，无额外节拍；③移除旧的 directed-only `p_cross_exact` 补 1 ulp 逻辑（已由 `deep_corr` 覆盖）；④三条反例 `0x3FC99F64/0x40E91C42/0xBFBE2A7E` 在 RNE/RTZ/RDN/RUP 全部正确，`test_fma_random` 不再跳过近中点向量；`fpu` 18/18、全量 27 DUT/235 用例、`--werror` 通过；⑤`make -C sim/run-sim check` 的 clear/gouraud/abs/anim/matmul + `gfx2d_ops` + 2d-demo + hybrid 全通过 |
| v0.37 | 2D 应用场景进 RTL:①`sw/demo/gfx2d_scene.h` 抽出场景的几何/命令序列/参考模型(不依赖模拟器头文件),`sw/demo/gfx2d.cpp`、RTL 测试台的 `--scene gfx2d`、`gfx2d_scene::Ref` 三处共用一份定义;②run-sim 新增 `--scene`(与 `--image/--kernel` 互斥),按帧把 2D 命令推进 CP 命令环、真实 2D 引擎执行,`--json`/`--dump`/退出码与清单路径一致,`make scene2d` 与 `check` 的 `2d-demo` 项;③精灵地址从 `0x4000_0000` 移到 `fb_base+0x10000` —— RTL DDR 模型只有 `1<<23` 字并按低位索引,高地址会和帧缓冲起点别名(读到整屏底色);④发现 RTL 2D BLIT 在"目标起点 x 为 8 的倍数、宽度 16"时丢每 8 像素组第 2、5 个像素(宽度 8 或起点不对齐不丢,与 COLKEY/scissor 无关),最小复现在工作区 `temp/rtl_repro/`(未入库),场景把精灵 x 取奇数规避,修好后去掉 `gfx2d_scene.h` 里的 `\| 1`;⑤60 帧 RTL 全过、约 10173 拍/帧;CLI 矩阵新增 `scene`/`scene-unknown`/`scene-mutex`/`scene-json` 四项 |
| v0.36 | ROP 响应计数/在飞写：①全零 `line_wr_strb` 直接 ready 丢弃，不分配 Entry；②64-bit pair 增加 `line_mem[out_idx][6:0] != 7'h7F`，64B burst 不跨 4KB；③删除 `S_RESP`，`outstanding[1:0]` 在 AW/B 上独立加减，允许 2 笔 B 在飞，`flush_done` 等待 outstanding 清零；④新增 4KB 边界、全 COLKEY 无写、B 背压 3 个回归；`gfx2d` 43/43、`gfx2d64` 43/43、`soc_2d` 3/3、全量 27 DUT/235、essential 155；FILL 32×32 1424→1297（-8.9%）、FILL 64×36 3184→2897（-9.0%）、BLIT 32×32 1507→1500、DRAW 16×16 579→555；hybrid 9422→9100（相对最初 14112，-35.5%）、gfx2d_ops 7616→7168（相对最初 9268，-22.7%） |
| v0.35 | 2D 优化阶段总结：①基线（Stage1 前，32-bit 单口）FILL 32×32 1480、BLIT 32×32 3424、DRAW 16×16 873、hybrid 14112、gfx2d_ops 9268；②当前（2D 专用 64-bit + 行快路径 + ROP 64B 合并 + 顶点行取数）FILL 1424（-3.8%）、BLIT 1507（-56.0%）、DRAW 549（-37.1%）、hybrid 9422（-33.3%）、gfx2d_ops 7616（-17.8%）；③普通 BLIT chunk 由 `S_BLIT_LINE_*` 的 8/16 px 行 chunk 覆盖，剩余逐像素路径只用于 blend/非对齐/scissor，避免重复实现与面积；④Fetch 采用 4×32B 行 cache + 行预取 + DRAW 顶点 32B 行取数，单 outstanding 已能覆盖顺序访问，真正多 outstanding 需改 AXI 队列，当前不是瓶颈；⑤全部 gfx2d 40/40、gfx2d64 40/40、soc_2d 3/3、全量 27 DUT/232、全部六内核/清单、lint 58 modules、doc consistency 通过 |
| v0.34 | DRAW 顶点行取数：①顶点读取从每 word 一次请求改为按 32B 行取回，`S_DRAW_VTX_WAIT` 一次搬 8 个 word；②按 `(vtx_addr[4:2]+word_idx[2:0])&7` 处理行内偏移，18 word 通常 3–4 次请求；③修正跨 32B 行时 `vbuf` 错位；④DRAW 16×16 579→549 拍（-5.2%）；`gfx2d` 40/40、`gfx2d64` 40/40、`soc_2d` 3/3 |
| v0.33 | DRAW 颜色插值倒数化：①每个三角形在 `S_DRAW_SETUP` 计算一次 `d_inv_area=(1<<48)/d_area`；②每像素四通道由 `(num + area/2)/area` 的 4 次 64 位除法改为 `(num*inv + 2^47)>>48` 的 4 次乘法；③常量/渐变/共享边/car 高光用例全过；`gfx2d` 40/40、`gfx2d64` 40/40、`soc_2d` 3/3；DRAW 16×16 仍 579 拍，收益主要在去掉每像素 4 个 64 位除法器/组合深度 |
| v0.32 | DRAW 边方程增量化：①`gfx2d_cmd` 在 `S_DRAW_SETUP` 用 `edge64` 计算 bbox 首像素的 e0/e1/e2 并保存 `d_row_e*`；②`draw_advance` 行内用 `e -= dy*65536`、行首用 `e = row_e + dx*65536` 更新，去掉每像素 3 次 64 位乘法；③新增 64 位 `d_dx*/d_dy*` 步进与行首寄存器，面积换组合深度；④`test_draw_constant_triangle`、gradient、shared-edge、car highlight 全过；`gfx2d` 40/40、`gfx2d64` 40/40、`soc_2d` 3/3；DRAW 16×16 仍 579 拍，收益主要在关键路径/乘法器数量，需综合确认面积 |
| v0.31 | BLIT RGB565→ARGB 行快路径：①`blit_line_conv` 扩为 2b（1=ARGB→565，2=565→ARGB）；②`blit_line_src_step` 为 16B/32B，565→ARGB 每源行拆两个 16B chunk；③按 `blit_line_src[4]` 选源行低/高半，`rgb565_to_argb` 精确扩展并 alpha=255；④目标每 chunk 写 32B、strobe 全开；⑤新增 `test_blit_565_to_argb_line_path`（16×2）；`gfx2d` 40/40、`gfx2d64` 40/40、`soc_2d` 3/3；全量 27 DUT/232、essential 152 |
| v0.31 | 2D 引擎应用层 demo：新增 `sw/demo/gfx2d.cpp`（纯 2D 命令：`SET_REG`/`FILL`/`BLIT`(颜色键/FLIP_X/Y)/`FLUSH`，精灵随帧移动、底色随帧变化，`FLUSH` 的 `sig=0` 供下一帧 `WAIT`，内置独立 CPU 参考模型逐帧比对）；`sw/demo/demo.hpp` 增加"纯 2D 模式"（`Spec.image` 留空 ⇒ 跳过镜像/`LOAD_KERNEL`/`PARAMS`/`LAUNCH`，只跑 `extra_cmds`），新增 `detail::ensure_dir()` 自动建 `--ppm-dir`，纯 2D 统计行改报命令数；`sim/simulator/Makefile` 加 `gfx2d` 目标并把 demo 目标文件改成独立规则（`demo.hpp` 改动会重编）；`run_tests.py` 新增 ⑨b 四条断言（122/122）；文档补 `sw/demo/README.md` §2、根 README、simulator README §6、GFX §9.3 |
| v0.30 | BLIT ARGB→RGB565 行快路径：①`gfx2d_cmd` 对 `SRC_FMT=ARGB8888`、`FB_FORMAT=RGB565` 的 BLIT 允许整行快路径，快路径条件放宽为 `b_sfmt==0 && fb_format==1`（无 HFlip/颜色键/scissor），源仍 8 px/32B；②`argb_to_565` 使用与参考一致的 `(v*31/63+127)/255` 舍入，8 px 打成 4 个 16b；③按 `blit_line_dst[4]` 放到目标 32B 行的低/高半，避免第二段覆盖第一段；④新增 `test_blit_argb_to_565_line_path`（16×2，两段/两行）；`gfx2d` 39/39、`gfx2d64` 39/39、`soc_2d` 3/3；全量 27 DUT/230、essential 151 |
| v0.29 | BLIT 行预取：①`gfx2d_cmd` 在 `S_BLIT_LINE_WRITE` 提前向 `gfx2d_fetch` 请求下一段/下一行，`blit_pf_pending/valid` 跟踪，下一 `S_BLIT_LINE_FETCH` 直接使用；②修复多段 BLIT 行尾源步进：非 HFlip 行尾需减 `(per_row-1)*32`，HFlip 加；③新增 16×2 ARGB 多段/跨行与 HFlip 多段回归；④`gfx2d` 38/38、`gfx2d64` 38/38、`soc_2d` 3/3；BLIT 32×32 1634→1507、64-bit 1081→954；hybrid 9436→9422、gfx2d_ops 7630→7616；全量 27 DUT/228、essential 150 |
| v0.28 | 64-bit 2D ROP 行合并：①`gfx2d_rop` 在 `DATA_W=64` 时检测相邻 `line+1` 的两个 pending 32B 行，一次 `awlen=7`/8 beat 写 64B；②S_IDLE 快照两行，S_AW 同时清两个 vld，W 前后半来自两个 entry；③FILL 32×32 1424→720、FILL 64×36 3184→1600、BLIT 32×32 1634→1081、DRAW 16×16 579→527；ARGB FILL 8×4 AW 4→2、8×8 8→4，BLIT 8×2 AW 2→1；④hybrid 10304→9436 拍、gfx2d_ops 8918→7630 拍；⑤`gfx2d` 36/36、`gfx2d64` 36/36、`soc_2d` 3/3；全量 27 DUT 通过 |
| v0.27 | 2D 行路径覆盖扩展：①BLIT 行快路径允许 COLKEY 与 HFlip/VFlip，ARGB 整字/RGB565 半字颜色键、行内 32B 反转；②FILL 支持任意宽度、非对齐和部分行，按逐字节 strobe 合并，不再要求 x/w/stride 32B 对齐；③新增 `test_blit_colkey_line_path`、`test_fill_unaligned_partial_lines`、`test_fill_single_pixel_unaligned`，`gfx2d` 36/36、`gfx2d64` 36/36、`soc_2d` 3/3；④全量 27 DUT/224、essential 148，lint 58 modules；⑤hybrid 10500→10304 拍、gfx2d_ops 9268→8918 拍；HFlip 多行用例 5356→4346ns |
| v0.26 | 专用 2D 64-bit 通道：CP/SM 保持 32-bit 3 主 AXI，2D 独立 64-bit 端口；新增 `axi_ram_dual`（A 32-bit / B 64-bit 共享 DDR）与 `gfx2d DATA_W=64`；hybrid 12922→10500 拍（-18.7%）；全量 27 DUT/218 用例，lint 58 modules |
| v0.25 | 64-bit AXI 评估:①新增 `hw/rtl/mem/axi_width_up.sv`(32↔64 位宽转换,读 FIFO/写合并)与 `axi_ram_model.DATA_W`;②`gfx2d`/`gfx2d_rop`/`gfx2d_fetch` 增加 `DATA_W`,`gfx2d64` 33/33、`axi_width_up` 3/3;③全总线 64-bit 接入 SoC 后标量内核回退约 7–13%(clear 1862→2002、matmul 115480→127554),原因是 32B 行请求经适配器增加握手/FIFO 延迟且 shader 访存不受益;④已回退默认 SoC 到 32-bit,64-bit 适配器保留为独立可测 RTL,后续若启用应只给 2D 专用端口/通道,不做全总线升级 |
| v0.24 | 2D Stage1 行快路径:①`gfx2d_rop` 增加 32B 整行写口(`line_wr_*`),FILL 在 ARGB 8 px/RGB565 16 px 对齐时每行一次提交;②BLIT 增加 `S_BLIT_LINE_FETCH/S_BLIT_LINE_WRITE`,`gfx2d_fetch` 输出整行 `rsp_line_data`,同格式/无翻转/无颜色键/32B 对齐/无 scissor 时整行搬运,否则回退逐像素;③FILL 32×32 1480→1424(-3.8%),BLIT 32×32 3424→1634(约 -52%),DRAW 16×16 599→579;④新增 VFlip 行快路径回归(`test_blit_flip_y_line_path`),`gfx2d` 33/33、`soc_2d` 3/3、全量 25 DUT 通过;hybrid 13020→12922(-0.75%,SoC AXI/CP 开销占比高);64-bit AXI 未引入 |
| v0.23 | 异步 2D + 混合帧加速:①`cmd_flags[3]=ASYNC_2D` 仅 2D 命令,CP 分发后继续执行 `LOAD_KERNEL`/`PARAMS`/`LAUNCH`,完成监视器补 `SEM`/`IRQ_2D_DONE`,下一条 2D/`WAIT`/`FENCE` gate,`2D_FLUSH` 必须同步;②前端 `cmd ... async` 与 `submit_2d(flags)` 贯通;③`hybrid_frame` 改为底部 36 行异步 FILL + 顶部 12 行 shader(修正 `clear` 的 `stride_elems=32` 契约,去掉多余顶部 FILL)+ BLIT,更新黄金图,RTL 13020 拍 vs 原 14112(-7.7%);④CP 新增 4 个异步 2D 用例(完成/信号、引擎错误、超时、FLUSH 拒绝异步),CP 24/24;⑤文档补 CMDS §4.4/GFX §9.4/SPEC 契约 2b。CP 24、gfx2d 32、soc_2d 3,essential 144、全量 181 |
| v0.22 | 清单 v2 + 混合帧用例:`.kmeta` 增加 `schema 2`(`image`/`param`/`launch`),`fe::run_manifest` 从"先铺 mem 再依次提交 cmd"改为**按文件顺序**执行三类动作,`fe::Backend` 增加 `kernel_image()` 由两后端各自实现(模拟器 `submit_load_kernel`+`submit_params`+`submit_launch`,RTL `gpu.load_kernel`+`gpu.launch`)。新增 `sw/tests/hybrid_frame/`:2D `FILL` 底 + `clear` 内核着色带 + 2D `BLIT` 精灵 + 整帧黄金图,同一清单在 simu/RTL 逐字一致,RTL 14112 拍(9544+3818+750),两侧 `make check` 覆盖。实测判据:2D `FILL`≈`1100+2.75N`、shader `clear`≈`1750+3.5N`、2D `BLIT`≈6.6 拍/像素 ⇒ 引擎能表达的 fill/blit 在任何尺寸都快 1.27–1.31× |
| v0.21 | `clear` 从"静态纯色填充"改为**逐帧变色**:常量区新增 `frame`(偏移 12)/`speed`(偏移 16),内核用三条 1:2:3 速率的三角波算 RGB(`tri(x)=x<256?x:511-x`,无分支写法 `xor` 条件取反),第 0 帧仍等于 `base_color`(`--param 4=…` 语义不变)。`cases_builtin.h` 增加 `clear_color`/`frame_clear` 参考模型,`verify_clear` 改为校验整帧而非前 `lanes` 个像素。RTL 60 帧逐帧逐位通过;周期 clear 1226→1862(32×1,含 690 拍 LOAD)。另修 `sim/run-sim/Makefile` 缺 `sw/{kernels,verify,driver,api}/*.h` 依赖导致改内核参考模型后不重编的问题 |
| v0.20 | 2D 翻转 BLIT 跨行修复:①`gfx2d_rop` 的空闲 entry 改为取最低索引,出队 entry 跳过当前/下一次写入行;②BLIT 目标行起点非 32B 对齐时按行 flush,避免同一 32B 行在 fetch 气泡中被提前快照;③新增 `test_blit_flip_x_multiline`/`test_blit_flip_x_unaligned_dst`,`gfx2d` 32/32、essential 12 DUT/140、全量 25 DUT/177;`make check` 六内核 + `gfx2d_ops` 全部通过 |
| v0.19 | P4+P5 2D 完整性与性能:①新增 5 个 gfx2d 用例——保留 opcode `0x15–0x17` ⇒ `BAD_PARAM`、AXI 读/写错误注入 ⇒ `BUS_ERROR`、随机 FILL+scissor 逐像素对拍、两个共享对角线三角形的 top-left 单次着色、32×32 FILL/BLIT 与 16×16 DRAW 性能阈值;②`gfx2d_rop` 的 `wr_err` 改为 sticky,避免命令在 flush 完成时错过单拍总线错误;③P5:BLIT 行 cache 命中直通、跳过 `S_BLIT_WAIT`,写完成直接推进省掉 `S_BLIT_ADV`;DRAW 覆盖失败/裁剪跳过直接推进,写完成直接推进省掉 `S_DRAW_ADV`;BLIT 32×32 5352→3424 拍(-36%),DRAW 16×16 873→599 拍(-31%),FILL 32×32 1480 拍。回归 `gfx2d` 30/30、`soc_2d` 3/3、essential 12 DUT/138、全量 25 DUT/175;lint 57 modules、doc consistency 通过 |
| v0.18 | CLI 选项回归：新增 `sw/frontend/tests/cli_matrix.py`（两后端共用，56/50 条用例）与 `make check-cli` 目标，把 `--help` 里每个选项在真实二进制上跑一遍并断言退出码/产物/错误文本；随之修掉五个真问题：①`--h` 被当成 `-h`（`fe::parse` 按短名优先匹配，改为长名/短名分开查）②`--manifest` 相对路径只按 cwd 解析（新增 `resolve_manifest`，按 cwd → 仓库根 → exe 旁三级查找，清单内相对文件仍按清单目录解析）③rtl 缺 `--fb-out`、`--dump` 语义与统一约定不符（改为 `A,L[,FILE]`、可重复、支持 stdout）④rtl 的 `--json` 无清单时静默通过（改为 exit 1）、`--ppm-dir` 目录不存在时静默失败（改为逐段 mkdir）⑤rtl 的 CP 超时返回 3（校验不符）而不是 1（命令/CP），现按 `CP_ERROR` 映射（`ENGINE_FAULT`=2，其余=1）并打印 TIMEOUT；两个 README 与 `sw/frontend/README.md` 同步更新 |
| v0.17 | 前端统一 + 测试收敛：①新增 `sw/frontend/`（`cli.h` 选项表/解析/help、`image_path.h` 镜像查找、`manifest.h` `.kmeta` 解析、`runner.h` 清单执行与 JSON 报告），`sim/simulator` 与 `sim/run-sim` 共用同一套命令行（`--image/--param/--check/--max-cycles/--manifest/--json/--update-golden`）、同一套退出码（0 通过 / 1 用法·IO·命令·CP / 2 SM·引擎 / 3 校验不符）；旧名 `--params/--verify/--no-verify/--cycles/--trace` 保留为别名并告警；②新增 `sw/tests/gfx2d_ops/` 2D 清单用例（`sprite.bin` + `.kmeta` + 黄金图），一条命令在两个后端逐字一致，`make check` 覆盖；③移除 `car`/`balls` 示例（`sw/demo/{car,balls}.cpp`、`sw/kernels/{car,car_vtx,balls}.S` 及 `kernel_specs.h`/`cases_builtin.h`/Makefile/测试中的引用），2D 覆盖改由清单用例承担；④`fe::parse` 统一短选项归一化（`-d` ⇒ `--debug`）；⑤文档同步更新（根 README、两个 sim README、SPEC/ISA/GFX、`sw/demo/README.md`、新增 `sw/frontend/README.md`） |
---

**后续设计评估**　D20 中的 16×16 估算使用历史 SIMT 数据。当前 [TinyGPT 实验](../sw/ai/PERF.md#15-同资源-gemv-与合并读取)按相同乘法器数量、输入容量和总线比较固定外积、仅合并读以及合并读与 GEMV，分开报告逻辑开销和实测周期。

## 1. ISA 设计决策记录(ADR D1–D20)

下表是 ISA 每项设计取舍的完整理由。手册 §5/§6 只给规则,这里给"为什么",以及与备选方案的比较。

| # | 决策 | 理由 / 代价 |
|---|---|---|
| D1 | warp = 8 lane | 小规模;32 lane 调试代价陡增。8 lane 也正好让"4 warp × 8 lane = 32 线程/SM"与编程模型里的 `<<<num_warps, 8>>>` 对齐。升级路径:提高 vlen |
| D2 | `pred` 统一在 [28:26],I/S 型 imm 压缩为 9b | 编码统一 > imm 宽度:谓词化是 SIMT 每条指令都要用的东西,位置恒定让译码只有一条路径。代价:(a) I/S 立即数只有 ±255;(b) 非 4KB 对齐常量的构造变贵 ⇒ 常量一律走常量内存;(c) U 型因此必须放弃谓词字段。**已否决的备选**:2b pred + imm10(丢掉 `@!p`,而 `@!p` 正是"条件写入"写法的基础);按格式分别放 pred(省一位却把译码分派复杂化) |
| D3 | 仅 32 位字访存 | 合并器简化一个数量级;字节打包用逻辑指令。代价:RGBA8888 的按通道写要读-改-写(所以 clear 直接写整字);字节/半字访存排在扩展路线 |
| D4 | `fma` 无谓词字段 | R4 型没有空位;active mask 自动屏蔽已保证正确性(前提:FP 非 trapping、无副作用)。代价:**比 active_mask 更细的条件累加不能用 fma**,必须退回带谓词的 `fmul`+`fadd` 或重排成分支 |
| D5 | `exit` 必须均匀 | 非均匀退出的语义复杂,初版不做;尾部处理走谓词。代价:内核无法让"已完成的 lane 提前退出"来省时间 |
| D6 | 全部 warp 常驻,无多波次 | 使 barrier = kernel 级同步,概念清晰。代价:每 kernel ≤ 8 warp(用 barrier 时 ≤ 4) |
| D7 | 单实例 barrier + 同 SM 约束 | 命名 barrier / 跨 SM barrier 留待扩展。红利:硬件只需一个到达计数器 |
| D8 | 参数走常量内存 | 无 ABI 设计负担;合并器广播读,零额外硬件。代价:每次读参数都要过访存路径 ⇒ 内核应一次性 `ld.g` 到寄存器复用 |
| D9 | `setp` 目标仅 p1..p3 | p0 硬连线恒真;`@!p` 覆盖取反需求 |
| D10 | `br.simt` 显式收敛点操作数 | 收敛点由编译器/汇编器给出,硬件不做分支预测、不做收敛推断。代价:每条条件分支前多 1 条 `ipdom` |
| D11 | 无 atomics / ballot | 初版内核不需要;列于扩展路线。**连带后果值得记住**:没有 vote ⇒ 循环次数必须由标量算出 ⇒ `divu` 从"可选"变成"必需" |
| D12 | 新增整数 `imad`(R4 型 funct3=001) | "基址 + 索引×步长"在目标内核里出现 3 次(gouraud 2 次、matmul 1 次),用 mul+add 要 2 条指令且多占临时寄存器;硬件复用已有乘加器 ⇒ 面积增量≈0。已否决备选:让汇编器做 mul+add 合并(需要证明目标寄存器死亡,不如一条真指令干净、可读) |
| D13 | `setp` 改用 R 型的字段位置:`cond[31:29]` + `family=funct3` + `pdest=rd` | v0.1 的 setp 图有 bit 28/27(family 与 pred)与 bit 24..20(op 与 rs2)两处重复占用,**无法译码**。修完顺带把条件扩到 6 个(le/gt/feq/fne 全部到位),代价为 0 —— 用到的都是原本空着的位 |
| D14 | 非法情形一律做成**可检测的架构错误**,不写"未定义行为" | 栈溢出、未对齐、发散中 barrier、漏 `ipdom` 都能用 1~2 个比较器检出。理由:调试预算最贵,而"未定义行为"在仿真里表现为安静的错数据。代价:每 SM 一个错误码寄存器 + 停机逻辑 |
| D15 | SIMT 栈帧含 `fall_pc` 与 `mask_pending` | 缺 `fall_pc` 则嵌套发散无法恢复 else 入口;缺 `mask_pending` 则因 taken 路径会改写谓词而无法反推未执行 lane。代价:帧从 3 字段变 5 字段(≈3×32b),8 深栈也只有 ~96B/warp |
| D16 | `lui`/`ipdom` 放弃谓词字段,换 20 位立即数 | 保留 pred 则立即数只剩 17 位,`sext(imm17)<<12` 连 0x1000_0000 都够不到;而"条件地装常量"没有任何用途 ⇒ 3 位 pred 是纯损失。代价:这两条指令不可谓词化 |
| D17 | LAUNCH 带 `flags`,CP 连续打包并校验 barrier | 让"`bar.sync` 要求 num_warps ≤ 4 且同 SM"从口头约定变成可强制的分发前置条件;否则多 SM 的 barrier 会静默死锁。代价:LAUNCH 多一个字段、CP 多一条校验 |
| D18 | warp 启动时寄存器与谓词清零 | 让"屏蔽 lane 参与运算"的垃圾值确定化,参考模型才能逐位对齐。代价:launch 时清寄存器堆(或每 lane 一位 valid) |
| D19 | `ipdom` 独占 opcode `1010111`(RV custom-0 槽),不再与 `bar.sync`/`exit`/`tmov`/`wmov` 共用 `0101011` | 共用时 funct3 既要选指令、又落在 `ipdom` 立即数的 `[14:12]` 里 —— **两者互斥**:按 funct3 译码则 imm20 低 3 位必须为 0,收敛点只能落在 32B 对齐地址,文档里 6 处 `ipdom` 全部不可译码。`ipdom` 写的是 warp 级的 recov 寄存器,和写 `rd` 的 `tmov`/`wmov` 本就不是同类。代价:多占 1 个 opcode(还有 118 个空位),换来 U 型格式统一为 imm20 |
| D20 | **GEMM 不进 shader ISA,走独立矩阵引擎** | 设计点不匹配:SIMT 核实测 3.10 个发射槽/MAC ⇒ 2 SM 峰值约 1.0 GMAC/s(FP32);而矩阵引擎按 16×16 INT8 脉动阵列估算可达 51.2 GMAC/s,差 ~50×,而且引擎自包含(不改 ISA、验证方式是"与 numpy 全对")。反观"往核内加矩阵指令":同样的峰值要同时动寄存器堆、共享内存读口数、调度、分歧语义四样东西,还要新增"warp 协作指令必须均匀执行"的语义约束,集成与验证成本高一个量级。目标内核 clear/gouraud/relu 与 2D 引擎都不需要矩阵运算 —— matmul 的定位是 **ISA 验收**,不是性能目标。**何时重新考虑**:若 INT8 量化推理成为主负载,按扩展路线先做多字访存,再点积/mma,而不是一步上 warp mma |
| D21 | **3D 插值改为 FP32 确定性算法** | 原实现用 `double` 中间量、最后截 FP32；好处是参考模型/C++ 容易逐位一致，代价是 **RTL 不可复现**（不会用 double，逐像素除法在 RTL 上不现实）。GFX v0.5 起把 3D 的顶点变换、重心权重、深度、透视校正颜色全部改为 FP32：每个乘/加/除后立即舍入，运算顺序写死，C++ 用 `-ffp-contract=off`，Python 用 `fadd/fmul/fdiv` 逐操作舍入。收益：两个模型仍逐位对拍，RTL 可以用 FP32 数据通路实现；代价：3D 输出与旧 golden 有末位差异，2D 的 `e/A` 不受影响。**已否决的备选**：保留 double + RTL 容差（会让“逐位”只对模型成立，等于放弃 RTL 的可复现性）；把 3D 权重改成定点（改动面更大，且与“FP32 顶点”不一致） |

---

## 2. 跨文档冲突与处置(历史)

早期几份文档对同一件事各写一套。下表记录冲突与最终归属,结论已写进正文,**保留在此仅为存档**。

| # | 冲突 | 各方说法 | 处置 |
|---|---|---|---|
| 1 | MMIO 基址 | 计划文档 `0x0000_0000`;CMDS v0.1 建议 `0x4000_0000` | 采用 `0x0000_0000`,现由 SPEC §2 确认为地址权威 |
| 2 | 命令长度 | 计划文档"固定 64B 一条";CMDS v0.1 变长 `length_words` | **保留变长格式**(自描述、便于扩展),但要求驱动把每条命令填充到 64B 边界 ⇒ 环指针运算仍然简单 |
| 3 | 帧缓冲基址 | 计划文档"基址/尺寸/格式可配置";CMDS v0.1 `FB_BASE` 固定只读 | `FB_BASE` 改为 R/W,复位值 `0x1000_0000`;**尺寸/格式归 2D 引擎寄存器**(GFX §3) |
| 4 | `0x0200_0000` 区用途 | 计划文档"内核代码 + 常量内存";ISA 常量区基址固定 `0x0200_0000` | 定义子布局:常量块占前 4KB,镜像自 `+0x1000` 起 |
| 5 | 矩阵引擎命令 | 计划文档有 GEMM 引擎与分块命令;CMDS v0.1 无 GEMM opcode | 预留 `0x18–0x1F`,v0.3 定义 `0x18 = GEMM` |
| 6 | 顶点格式 | 计划文档 `{x, y(s16.15), r, g, b, a, u, v)}`(定点);ISA 示例内核用 `6×f32 = 24B` | **由 GFX §2.1 定为 `6×f32 = 24B`**(AoS),定点顶点格式否决;CMDS 侧只影响顶点缓冲的地址与大小计算 |
| 7 | 2D 引擎状态/错误在哪看 | CMDS 原有 `IRQ_2D_DONE`,但没有寄存器能读出"引擎忙/完成/出错" | `2D_STATUS`(0x68)/`2D_ERROR`(0x6C)落在 CP MMIO,与 `GEMM_STATUS`/`GEMM_ERROR` 同约定;`CP_ERROR` 增 `8 = ENGINE_FAULT` |

---

## 3. 被否决的做法(不要重新提议)

| 做法 | 否决理由 |
|---|---|
| 固定 64B 命令格式 | 变长格式更省带宽且自描述;用"驱动补齐到 64B"同时拿到环指针算术的简单性 |
| 定点顶点(`s16.15`) | 文档必须与已跑通的内核一致(gouraud 用 24B FP32 顶点);定点化把格式转换成本塞进通用核,而它属于固定功能单元 |
| 把常用 MMIO 寄存器另存一份副本在 CP 内 | 副本必然带来"host 改了而 CP 读旧值"这类并发 bug。正确做法是**一份状态 + 两个访问口**(内部状态机直接读写,外部经 AXI4-Lite 从口访问同一份),见 SPEC §3.1 契约 5–7 |
| 往 shader ISA 里加矩阵指令 | 见 D20:同样的峰值要同时动寄存器堆、共享内存读口数、调度与分歧语义;正确答案是独立矩阵引擎 |
| 用 `CMD_HEAD` 的命令流写路径做"异常恢复" | 命令流在 ERROR 态本来就执行不了;`CMD_HEAD` 只允许 host 直写(命令流写它报 `CMD_ERROR`),恢复走 `CP_RESET` |
| 微码化重写 CP 状态机 | 5 bit 状态编码只值 5 个触发器;少状态 = 多 flag,面积不减,还会丢掉可调试性与验证基线 |

---

## 4. 逐版本摘要

| 版本 | 摘要 |
|---|---|
| v0.1 | 四份架构文档首次落定:ISA 初版、CMDS(寄存器与命令编码)、SPEC(系统组成与地址归属)、计划文档对齐 |
| v0.2 | 修正 ISA 的 setp 位域重复占用(D13)与 `ipdom` 共用 opcode(D19);CMDS 定死 MMIO 基址、队列格式、错误码编码方式、LAUNCH flags 其余位、`sm_mask` 语义 |
| v0.3 | GFX.md 落定(顶点/帧缓冲格式、四条 2D 命令编码、光栅化与混合规则、`2D_STATUS`/`2D_ERROR`);清除对 `PLAN.md` 的功能性依赖;修正一批"引用了不存在的章节"的编号漂移 |
| v0.4 | 2D 引擎从占位变为可运行实现(含参考模型与逐像素对拍);sg 语言编译器 `sw/compiler.py` 落地;SPEC 的 CP/SM/引擎/内存接口按 RTL 实现回填(含 `sram_load` 预加载口、流式 `engine_cmd`、契约 5–7);`CMD_QUEUE_SIZE` 约束由"4 的倍数"改为"≥8 且 8 的倍数"并以"命令路径报错 / host 直写忽略"区分写路径;`CMD_HEAD` 收紧为 host-only;修复 CP 取指行缓存在 `CMD_HEAD` 回退后读到旧命令字节的缺陷 |
| v0.5 | 修复两处 SM 内核缺陷(由「abs 在 4 warp 卡死」牵出): ①`exu` 的 FPU/MDU 逐 lane 扫描恒从 lane0 起步, 发散后 taken 子集不含 lane0 时永远发不出第一条 op ⇒ 整条 warp 静默死等(表现为 CP 侧 `TIMEOUT`);改为按 `mask & ~已写回` 找待处理 lane, 并补"无待处理 lane 直接进 WB"的出口。②LSU 的 lane 掩码原先直接取指令掩码 `mask_lat`, 谓词化 `ld.g`/`st.g` 会带着被谓词关掉的 lane 一起访存(违反 ISA §2.4「谓词为假的 lane 不产生访存请求」, 尾部屏蔽会越界);改为 `pred_used ? mask_lat & pred_d : mask_lat` |
| v0.6 | 3D 引擎(模拟器先行):`0x1A–0x1C`(`3D_SET_REG`/`3D_CLEAR`/`3D_DRAW`)、MMIO `0x70/0x74`、中断位 5 `IRQ_3D_DONE`;顶点为**裁剪空间齐次 8×f32**(x,y,z,w,r,g,b,a),引擎自己做透视除法+视口、背面剔除(屏幕空间带符号面积)、深度测试(LESS/LEQUAL + 写入)、透视校正插值(插 `c/w` 与 `1/w` 再相除);光栅化/混合/格式转换复用 2D 的逐像素规则。**刻意不做近平面裁剪**(`w<=0` 整块丢弃并计 `tris_rejected`),因为半实现的裁剪无法逐位对拍。验证由 `tests/gfx3d_ref.py`(独立重写)+ `run_tests.py` 第 ⑭ 节逐像素/逐深度值对拍,RTL 侧尚无 3D |
| v0.7 | SM 微架构优化(P0-1):`exu` 的 FPU/MDU 从"逐 lane 发一条、等一条结果"改为"8 lane 连续发射 + `{warp,lane}` tag 回填"。`fpu_id` 由 warp 号扩展为 `{warp,lane}`,结果按 tag 路由;`mdu` 的乘/除/完成队列透传 lane tag,避免除法早结束时完成顺序与发射顺序不一致。实测 4 warp:`clear` 1254→1226、`gouraud` 6112→5706、`matmul` 156248→115480 拍(FP 单条边际 78→38 拍)。新增 cocotb 用例 `test_mdu_per_lane_tags` 与`test_fp_issue_cycle_budget`(只保留关键/通用项) |
| v0.8 | CP 加载/测试结构优化:①`LOAD_KERNEL` 行双缓冲——两个 16 字 buffer + prod/cons toggle,读引擎在写当前行时预读下一行,每行从"16 拍读 + 16 拍写"串行降到约 18 拍/行(重叠);②测试目录按 `core/`、`mem/`、`cp/`、`fpu/` 重整,默认 `make test` 收敛到 11 个关键 DUT / 105 个用例,叶子模块用例走 `make test-all`(23 个 DUT)。CP 仍是 in-order/阻塞式执行;曾试 1 级命令 lookahead,但驱动按 §2.1 把命令补齐到 64B 后,HEAD 的下一条是 padding NOP 而不是真实命令,depth-1 预取只能命中 NOP,故回退(避免死代码);完整的异步 LAUNCH + 双 I-SRAM bank 需要独立的完成监视器和 bank 元数据,留作下一步 |
| v0.9 | CP 异步 LAUNCH + 双 I-SRAM bank:①`instr_mem` 扩成 2×16KB,CP 维护 `active_bank`/`loaded_bank`,`LOAD_KERNEL` 写非活跃 bank;②新增 `cmd_flags[2]=ASYNC_LAUNCH`,LAUNCH 只分发不阻塞,完成监视器在 `SM_DONE` 时补信号量/IRQ、SM 报错/超时置 `CP_ERROR`;`WAIT`/`PARAMS`/下一次 `LAUNCH`/`FENCE` 在 kernel 运行时会等完成,`LOAD_KERNEL` 可并发预加载;③镜像元数据改为 per-bank。新增 CP 用例 `test_async_launch_preloads_next_bank`、`test_async_launch_sm_fault`、`test_async_launch_timeout`;默认集 108 个用例 |
| v0.10 | 3D 插值改为 FP32 确定性算法（D21）：C++ `gfx3d.cpp` 与 Python `gfx3d_ref.py` 逐操作同步，`-ffp-contract=off`；GFX/SPEC 同步补 §5.6/§8.1/§10.10/§10.11、SPEC §1.1 状态矩阵与 §3.6 3D 接口，修正 §1 排除表、§9.3 car 计量、ARGB8888 与 2D 状态表述 |
| v0.11 | 2D 引擎最小 RTL 落地：新增 `hw/rtl/gfx2d/{gfx2d_regs,gfx2d_cmd,gfx2d_rop,gfx2d}.sv`，只做 `2D_SET_REG`/`2D_FILL`/`2D_FLUSH`；`gfx2d_rop` 为 4×32B、按 32b 字合并、带 4-bit 字节 strobe（RGB565 半字），不复用 SM 的 WCB（WCB 只有字掩码）；`gfx2d` 作为 `axi_arb` 第 4 个 master（`NUM_M=4`），CP 的 `eng_*` 与 `2D_STATUS/2D_ERROR` 真接引擎。新增 cocotb `gfx2d` 9 个用例（ARGB/RGB565/半字 strobe/scissor/错误/空 FLUSH）；全系统 `clear/gouraud/matmul/anim` 仍逐位通过（1226/5706/115480/54636），全量 24 DUT/151 用例。**未做**：BLIT/DRAW、混合模式 1/2、目标读、CP→2D 真实 FILL 的端到端用例、FB_BASE 窗口校验；2D 仍是单命令、一个 active 事务/像素流 |
| v0.12 | P0 收口:①`gfx2d_rop` 扩到 8×32B,entry 保持到 AW 握手后再释放,`max_used` 可观测到 8;②CP 的 `FB_BASE` 以只读侧带 `fb_base_o` 送 2D,FILL 增加目标窗口校验;③新增 `soc_2d` CP→2D 端到端 FILL smoke(host 命令环→CP→gfx2d→axi_arb→DDR,查像素/SEM/IRQ/状态);④`cp.sv` 注释精简(1555→1452 行,纯注释 200→97),逻辑不变。回归 `gfx2d` 11、essential 12 DUT/119、全量 25 DUT/154;四内核复跑通过(1226/5706/115480/54636) |
| v0.13 | P1 读通路 + `2D_BLIT`:①新增 `gfx2d_fetch`(AXI4 读 master、4×32B 行 cache、1 outstanding);②`gfx2d_cmd` 增加 BLIT 状态机、源/目标格式转换、FLIP_X/Y、颜色键、非紧凑 stride、scissor;v1 仅 `BLEND_MODE=0`;③ROP 在 BLIT fetch 气泡期间保持 entry 到 flush/full,避免同一 32B 行拆成多次 AW;④`gfx2d`/`gfx2d_wrap`/`gpu_system` 接 AXI 读口;⑤新增 9 个 gfx2d BLIT 用例与 1 个 `soc_2d` BLIT smoke。回归 `gfx2d` 20、`soc_2d` 2;essential 12 DUT/128、全量 25 DUT/164;四内核复跑通过(1226/5706/115480/54636) |
| v0.14 | P2 目标读 + 混合：①`gfx2d_rop` 增加 `rd_addr/rd_hit/rd_data/rd_be` 读转发，目标行命中且字节完整时直接读 pending 数据；②新增 `gfx2d_blend`，用整数公式精确实现 `SRC_OVER`/`ADD`（ARGB 8 位分母 255，RGB565 5/6 位分母 65025）；③`gfx2d_cmd` 增加 FILL/BLIT 的 target-read/blend 状态，支持 ARGB8888/RGB565 目标读、RGB565 半字读改写、`gfx2d_fetch` 命令级 invalidate；④`gfx2d` 接 ROP 读口；BLIT 仍仅 v1 功能，DRAW 仍未实现。回归 `gfx2d` 20/20、`soc_2d` 2/2；用例 128/164 |
| v0.15 | P3 `2D_DRAW` + 重叠/AXI 错误：①`gfx2d_cmd` 增加 DRAW 状态机，顶点经 `gfx2d_fetch` 读取，s32.16 边方程/top-left/bbox/重心颜色插值；②DRAW 复用 FILL/BLIT 的目标读/混合/ROP 路径，car 高光几何与常量/渐变三角形对拍；③BLIT 源/目标矩形重叠 ⇒ `BAD_PARAM`；④AXI 读/写错误统一映射 `BUS_ERROR(7)`；⑤新增 5 个 gfx2d 用例与 1 个 `soc_2d` DRAW smoke，`gfx2d` 25/25、`soc_2d` 3/3，用例 133/170；`sim/simulator` car demo 118/118 通过 |
| v0.16 | car/balls/warning 收尾：①`car.cpp` 高光几何从整车顶缩到前车窗（`bx=car_x+2`、`by=car_y+3`、`bw=5`、`bh=3`），`--view` 不再出现白色大块；②新增逐像素圆球 demo `sw/kernels/balls.S`+`sw/demo/balls.cpp`，8 球反弹 + HSV 变色，`make balls` 120 帧、约 50.8k 周期/帧；③`sim/simulator` 回归加入 balls，119/119；④`abs`/`balls` 加入 RTL 便捷别名/`check`（abs 4 warp 1044 拍、33 行请求；balls 64×64 467708 拍/帧、16991 行请求，均逐位一致）；⑤修 `mdu`/`fma_unit` 的 CSA `UNOPTFLAT` 误报与 `fpu_arbiter` 的 `WIDTHTRUNC`，`tb/run.py --all --werror` 25 DUT 通过 |

---

## 5. 文档约定(给维护者)

1. 手册只写**当前成立的规则**;决策过程写在本文件。
2. 每条规则引到具体章节(`§N.M`),交叉引用必须指向**当前存在的**编号。
3. 文档与实现必须同时改;改动摘要进各文档的"变更记录"表(编号唯一递增)。
4. 反引号里的仓库路径必须真实存在;不得把已删除的计划文档当活跃权威引用。

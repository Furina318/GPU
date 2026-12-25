# FPU(+fdiv/fsqrt 数据通路)

RTL 的单精度运算单元提供的操作多于 shader ISA 暴露的子集。
`fma` 是融合单元;`fdiv`/`fsqrt` 现在由 ISA 的 `fdiv`/`fsqrt` 指令发射(RV32F 子集),按有效 lane 发射。每个 SM 默认两路除法、一路开方，同类单元全忙时反压。它们也被单元测试驱动。

## 模块

| 文件 | 职责 | 延迟 |
|---|---|---|
| `fpu_pkg.sv` | `fpu_req_t` / `fpu_rsp_t` packed 结构:请求 payload 与写回 payload;`valid/ready`、`fpu_id` 仍单独端口 | — |
| `fpu.v` | 顶层:按 `req.op` 选择单元、仲裁 `4 + DIV_SLOTS` 个写回口、`flush` 冲刷、`fflags` 汇总 | 各单元不同,见下 |
| `fpu_decoder.v` | FP32 拆成 `{sign, exp[8:0], sig[23:0]}` 并给出 `zero/subnormal/normal/inf/nan/snan/qnan` 分类位;纯组合 | 0 |
| `fma_unit.v` | 融合乘加(3 级流水):Booth+Wallace 乘积 → 对齐/粘滞位 → 规范化/次正规化与舍入;`FADD/FSUB/FMUL/FMADD/FMSUB/FNMADD/FNMSUB` 都在这里 | 3 |
| `fquick.v` | 一周期单元:`FCLASS`/`FMIN`/`FMAX`/`FLT`/`FEQ`/`FLE`/`FSGNJ*` | 1 |
| `fcvt.v` | `FCVT_W_S`/`FCVT_WU_S`/`FCVT_S_W`/`FCVT_S_WU`;`f2i` 用向零舍入 + 饱和(NaN/溢出 ⇒ 饱和值,ISA §5.2) | 多周期 |
| `fdiv.v` | SRT 除法;单槽、`busy` 期间反压(`issue_valid & ~busy`) | 迭代 |
| `fsqrt.v` | radix-4 SRT 开方,选位表在 `sqrt_srt_table.vh` | 迭代 |
| `frm.v` | 舍入:5 种模式由 `fpu_config.vh` 的 `` `RNE/RTZ/RDN/RUP/RMM `` 编码 | 组合 |
| `fpu_arbiter.v` | 默认 6 路写回仲裁:按**年龄**(age order)选出最早的有效结果,不按端口号;参数 `NUM_PORTS`/`ID_WIDTH` | 组合 |
| `fpu_config.vh` | 操作码常量(`FADD_S`…)、舍入模式、`fflags` 位序(`NV/DZ/OF/UF/NX`)与 `fcsr` 字段位置 | — |

## 顶层接口

```systemverilog
fpu #(ID_WIDTH=5, DIV_SLOTS=2) (
  clk, rst,
  valid, ready,                 // 请求握手(保持独立)
  fpu_pkg::fpu_req_t  req,     // {op, rm, src1, src2, src3} packed
  flush, flush_id,              // 冲刷:丢弃 ID 匹配的在途结果(分支误预测/异常)
  fpu_id,                       // 乱序核的指令 ID,写回时原样带回
  fpu_valid, fpu_id_o,          // 写回 valid / id
  fpu_pkg::fpu_rsp_t  fpu_rsp   // {result, fflags} packed
);
```

- **ID 随结果返回**:FGMT/乱序调度靠 `fpu_id_o` 把结果配回指令,顶层不允许重排 ID。
- 每个除法槽只在自身 ID 匹配 `flush_id` 时丢弃在途请求，其余槽可以继续计算。当前 SM 将 FPU 的 `flush` 固定为 0。
- **`fflags`**:`{NV, DZ, OF, UF, NX}` 5 位,与 RISC-V 的 `fcsr` 低 5 位同序。

## 与 ISA 的边界

- [指令集](../../../docs/ISA.md#52-fp32-算术r-型funct3001funct4-选择) 提供 `fadd/fsub/fmul/fmin/fmax`、四种融合乘加、`f2i/i2f` 与 `fdiv/fsqrt`。浮点比较通过 `setp` 写谓词。内部 `FCLASS`、`FSGNJ*` 和无符号转换单元不对应当前独立的 shader 助记符。
- [SM 执行单元](../core/core.sv)将活跃掩码与指令谓词相交，用结果选择 FPU 和 MDU 的第一个 lane、后续发射与待完成集合。空掩码不发请求，仍正常完成写回阶段。无谓词字段的指令只看活跃掩码。
- 普通浮点运算采用最近偶数舍入，`f2i` 向零截断并饱和。单元测试可覆盖多种舍入模式，shader 无 `fcsr` 写指令。除法请求优先使用编号最低的空闲槽。每槽保留独立标签和舍入结果，获得写回授权才释放。设 `DIV_SLOTS=1` 可比较原单路配置。SM 默认使用两槽，`make -C sw/ai bench-quant DIV_SLOTS=4` 可比较四槽。增加槽数可容纳更多在途除法，仍共享发射与结果仲裁。每个槽都是完整的 FP32 除法单元。
- [TinyGPT 数值约定](../../../docs/TINYGPT.md#4-投影和数值约定) 需要最近偶数舍入的 INT8 量化。不能直接把 `f2i` 用作 round-even。LayerNorm 可用 `fsqrt` 和 `fdiv`，exp 与 tanh 需要另行实现并对拍。

## 验证

| DUT | 用例文件 | 覆盖 |
|---|---|---|
| `fpu_decoder` | `tb/tests/fpu/test_fpu_decoder.py` | 定向 + 字段扫掠 + 随机 + 与 Python 分类器逐位比对 |
| `fcvt` | `tb/tests/fpu/test_fcvt.py` | 定向 + 随机(含饱和、NaN、±0) |
| `fpu_arbiter` / `fpu_arbiter_5` / `fpu_arbiter_6` | `tb/tests/fpu/test_fpu_arbiter.py` | 4、5、6 口配置、年龄序、随机 |
| `fpu` | `tb/tests/fpu/test_fpu_top.py` | 逐运算对拍 Python 参考 `tb/harness/lib/fp32.py`(精确 `Fraction` 的 binary32 模型,融合运算不会二次舍入)、随机向量、5 种舍入、次正规/平局、`fflags` 约定 |

跑法:`cd tb && python3 run.py --dut fpu`(其余 DUT 同理,见 `tb/README.md`)。

## 可选的第二条 FP32 加减通路

[core.sv](../core/core.sv) 和 [gpu_system.sv](../../../sim/run-sim/rtl/gpu_system.sv) 的参数 `EXTRA_FADD` 默认为 0。启用后，本地槽 1、3 的 FADD、FSUB 和有序浮点求和的加法交给独立端口。其他操作仍由主 FPU 处理。两边独立轮转，每拍各可接收一个标量请求。独立端口把减法映射为翻转第二个输入的符号，复用固定加法操作的 `fma_unit`，保留舍入、次正规数和特殊值处理。两个端口都按原有的 warp 和 lane 标签写回。

一个 warp 必须收齐本条 FP 指令的结果后才能发起下一条。同一指令的所有 lane 走同一个端口，因此不会同时向同一个 warp 返回两份结果。若未来允许每 warp 多条 FP 指令在途，需要增加写回仲裁。当前分配是静态的，两条加法指令同时来自同奇偶性的槽时仍会竞争同一端口。实际面积和最高频率需要综合与时序分析。

运行 `make -C tb dut DUT=core_fadd` 复用整个 SM 测试集，运行 `make -C sw/ai bench-norm-add` 测量单行归一化。关闭附加通路的对应目标为 `DUT=core` 和 `bench-norm`。

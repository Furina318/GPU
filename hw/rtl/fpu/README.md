# FPU(+fdiv/fsqrt 数据通路)

RTL 的单精度运算单元提供的操作多于 shader ISA 暴露的子集。
`fma` 是融合单元;`fdiv`/`fsqrt` 现在由 ISA 的 `fdiv`/`fsqrt` 指令发射(RV32F 子集),逐 lane 串行,执行期间 `busy` 反压。它们也被单元测试驱动。

## 模块

| 文件 | 职责 | 延迟 |
|---|---|---|
| `fpu_pkg.sv` | `fpu_req_t` / `fpu_rsp_t` packed 结构:请求 payload 与写回 payload;`valid/ready`、`fpu_id` 仍单独端口 | — |
| `fpu.v` | 顶层:按 `req.op` 选择单元、仲裁 5 个子单元的写回口、`flush` 冲刷、`fflags` 汇总 | 各单元不同,见下 |
| `fpu_decoder.v` | FP32 拆成 `{sign, exp[8:0], sig[23:0]}` 并给出 `zero/subnormal/normal/inf/nan/snan/qnan` 分类位;纯组合 | 0 |
| `fma_unit.v` | 融合乘加(3 级流水):Booth+Wallace 乘积 → 对齐/粘滞位 → 规范化/次正规化与舍入;`FADD/FSUB/FMUL/FMADD/FMSUB/FNMADD/FNMSUB` 都在这里 | 3 |
| `fquick.v` | 一周期单元:`FCLASS`/`FMIN`/`FMAX`/`FLT`/`FEQ`/`FLE`/`FSGNJ*` | 1 |
| `fcvt.v` | `FCVT_W_S`/`FCVT_WU_S`/`FCVT_S_W`/`FCVT_S_WU`;`f2i` 用向零舍入 + 饱和(NaN/溢出 ⇒ 饱和值,ISA §5.2) | 多周期 |
| `fdiv.v` | SRT 除法;单槽、`busy` 期间反压(`issue_valid & ~busy`) | 迭代 |
| `fsqrt.v` | radix-4 SRT 开方,选位表在 `sqrt_srt_table.vh` | 迭代 |
| `frm.v` | 舍入:5 种模式由 `fpu_config.vh` 的 `` `RNE/RTZ/RDN/RUP/RMM `` 编码 | 组合 |
| `fpu_arbiter.v` | 5 路写回仲裁:按**年龄**(age order)选出最早的有效结果,不按端口号;参数 `NUM_PORTS`/`ID_WIDTH` | 组合 |
| `fpu_config.vh` | 操作码常量(`FADD_S`…)、舍入模式、`fflags` 位序(`NV/DZ/OF/UF/NX`)与 `fcsr` 字段位置 | — |

## 顶层接口

```systemverilog
fpu #(ID_WIDTH=5) (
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
- **`flush`**:只有一个 `flush_id`,即只冲刷**一条**在途结果;多条在飞时由核侧保证不冲突。
- **`fflags`**:`{NV, DZ, OF, UF, NX}` 5 位,与 RISC-V 的 `fcsr` 低 5 位同序。

## 与 ISA 的边界

- [指令集](../../../docs/ISA.md#52-fp32-算术r-型funct3001funct4-选择) 提供 `fadd/fsub/fmul/fmin/fmax`、四种融合乘加、`f2i/i2f` 与 `fdiv/fsqrt`。浮点比较通过 `setp` 写谓词。内部 `FCLASS`、`FSGNJ*` 和无符号转换单元不对应当前独立的 shader 助记符。
- [SM 执行单元](../core/core.sv)将活跃掩码与指令谓词相交，用结果选择 FPU 和 MDU 的第一个 lane、后续发射与待完成集合。空掩码不发请求，仍正常完成写回阶段。无谓词字段的指令只看活跃掩码。
- 普通浮点运算采用最近偶数舍入，`f2i` 向零截断并饱和。单元测试可覆盖多种舍入模式，shader 无 `fcsr` 写指令。除法和开方逐 lane 串行执行。
- [TinyGPT 数值约定](../../../docs/TINYGPT.md#4-投影和数值约定) 需要最近偶数舍入的 INT8 量化。不能直接把 `f2i` 用作 round-even。LayerNorm 可用 `fsqrt` 和 `fdiv`，exp 与 tanh 需要另行实现并对拍。

## 验证

| DUT | 用例文件 | 覆盖 |
|---|---|---|
| `fpu_decoder` | `tb/tests/fpu/test_fpu_decoder.py` | 定向 + 字段扫掠 + 随机 + 与 Python 分类器逐位比对 |
| `fcvt` | `tb/tests/fpu/test_fcvt.py` | 定向 + 随机(含饱和、NaN、±0) |
| `fpu_arbiter` / `fpu_arbiter_5` | `tb/tests/fpu/test_fpu_arbiter.py` | 4 口与 5 口两种配置、年龄序、随机 |
| `fpu` | `tb/tests/fpu/test_fpu_top.py` | 逐运算对拍 Python 参考 `tb/harness/lib/fp32.py`(精确 `Fraction` 的 binary32 模型,融合运算不会二次舍入)、随机向量、5 种舍入、次正规/平局、`fflags` 约定 |

跑法:`cd tb && python3 run.py --dut fpu`(其余 DUT 同理,见 `tb/README.md`)。

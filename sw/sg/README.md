# sw/sg —— 自定义语言(.sg)的编译器与示例

| 文件 | 说明 |
|---|---|
| [语言手册](../grammer.md) | **语言规格**(词法/类型/声明/表达式/语句/内置函数/限制/错误码) |
| [compiler.py](../compiler.py) | 编译器: `.sg` → ISA 汇编(`.S`)→ 内核镜像(`.bin`,经 `assembly.py`) |
| `clear.sg` | 固定颜色填充。回归比较手写 clear.S 的第 0 帧，未实现逐帧变色 |
| `abs.sg` | 示例: 逐 lane 条件 + FP32 比较与取负(等价于 `sw/kernels/abs.S`) |
| `relu_swap.sg` | 示例: 共享内存 + 两次 `bar()` + `while` + 谓词化跨 lane 访存 |
| `mask_low.sg` | 示例: 位运算/移位(`&` `\|` `>>>`)+ `if/else` + `\|\|` 短路条件 |

## 用法

```bash
cd sw
mkdir -p build
python3 compiler.py sg/clear.sg -o build/clear.S          # 看生成的汇编
python3 compiler.py sg/clear.sg --image build/clear.bin   # 直接出内核镜像
python3 compiler.py sg/clear.sg --disasm                  # 编译后反汇编(人工核对)
python3 compiler.py sg/*.sg --asm-dir build --image-dir build   # 批量
python3 compiler.py sg/clear.sg --stats                   # 编译报告: 布局 + ISA 指令直方图

cd ../sim/simulator
make sg                    # 把 ../../sw/sg/*.sg 编译成 build/sg/*.bin
```

生成器只做**模板展开 + 寄存器分配 + 标签解析**(`grammer.md` §1),不做复杂优化:每个语言构造对应
一段固定模板,生成的汇编里每条指令都带注释。少数"模板级"的省事规则(`grammer.md` §5)是:

| 规则 | 效果(汇编后条数) |
|---|---|
| 常量折叠 + **立即形式**(`andi/ori/slli/srai/srli`) | 基线 `1dcd87b` 的 clear、abs、relu_swap 分别为 33、22、52 条 |
| **就地写目标寄存器**(不多做一次位型拷贝) | 同上;谓词化时**不**就地写(算术没有谓词字段,否则条件不成立也会改掉变量) |
| **常驻常量**(出现最多的 2 个) | 循环体里不再每轮重新装载 `4` 这类常量 |

能力速览:位运算与移位、`&&`/`||` 短路条件、`if/else`、`while`、共享/全局数组、`bar()`、`ass` 插指令、
`f2i`/`i2f`。四个示例分别覆盖:填充(clear)、逐 lane 条件 + FP32 比较与取负(abs)、
共享内存 + 屏障 + 跨 lane 交换(relu_swap)、位运算 + 短路条件(mask_low)。

## 实现注记

示例在源文件中显式定义 `const -: 0x02000000` 等地址，调整 [硬件地址](../../docs/CONFIG.md) 后需同步修改。用 `make -C sim/simulator test` 检查编译结果、13 个可触发错误码及保留的 `E002`。

- `E005`/`E006` 依赖一个**均匀性分析**:`tid()`/`wid()` 是"每 lane / 每 warp 不同"的,
  参数、常量与由它们算出的量是所有 lane 一致的。`while` 的条件必须均匀(循环次数标量),
  `bar()` 不能出现在不均匀条件的 `if`/`when`/`while` 体内 —— 但**均匀条件的块里可以**,
  可参考 `relu_swap.sg` 里"循环里带 `bar.sync`"成立的原因。
- `E013`:声明为 `shared`(跨 warp 可见)的共享数组必须有 `bar()` 保护,否则编译期报错。
- `E010`:常量区偏移/常量地址的对齐在编译期检查;共享/全局数组元素是 4B 所以天然对齐。

## 其它限制(与 §8 一致)

- 一个 `.sg` 文件只能有一个 `kernel`(无函数调用);语法按行组织,一条语句一行。
- 条件由比较式或它们的 `&&`、`||` 短路组合构成。单比较可谓词化，复合 `when` 会退化为分支。见 [mask_low.sg](mask_low.sg)。
- 变量放寄存器:31 个可用(`r0` 恒零);表达式临时寄存器用尽报 `E001`。
- sg 的浮点 `/`、`%` 报 `E012`，`ceildiv` 是整数运算。汇编层有 `fdiv` 和 `fsqrt`。

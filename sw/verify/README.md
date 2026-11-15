# sw/verify —— 内核用例表（输入、每帧参数、参考模型）

跑一个内核除了下发命令，还有三份**每个内核都不一样**的知识：

1. 输入缓冲（buffer/常量区里的数据）怎么初始化；
2. 常量区里哪些参数随帧变化（anim 的帧号与配色）；
3. 结果怎么校验（逐像素/逐元素的参考模型）。

这些东西以前分别写在 `sim/simulator/src/main.cpp` 和 `sim/run-sim/tb_main.cpp` 里，
加一个内核要在两个 main 里各写一遍。现在收进这个目录：**加内核只加一个 `Case`，
两个前端都不用改**。

## 1. 分层位置

```
L4  用例层  sw/verify/{kernel_case.h, cases_builtin.h}   ← 本目录: 三个钩子 + 一张表
L3  门面    sw/api/gpu_api.h                              load_kernel / launch / wait_sem
L2  装载    sw/driver/{cmd_builder,ring,mem_loader,doorbell}.h
L1  端口    sw/driver/cp_port.h                           poke/peek/mmio/tick
L0  参数表  sw/kernels/kernel_specs.h                     常量区参数(按字节偏移)
```

`kernel_specs.h` 管的是"常量区放什么"，本目录管的是"内存里放什么、结果对不对"。
两者都按内核名索引，缺一不可：`kernel_specs` 没有内核 → 参数下发不了；
本目录没有内核 → 只跑不校验（有警告）。

## 2. 三个钩子 + 一个表项

```cpp
struct Case {
    const char* name;                                          // 与 kernel_specs 同名
    void (*canvas)(uint32_t* w, uint32_t* h, LogSink&);         // 画面尺寸(可空)
    void (*view)(Ctx&);                                        // 视口/帧缓冲基址(可空)
    void (*init)(Ctx&);                                        // 铺输入缓冲(可空)
    void (*frame_params)(Ctx&);                                // 每帧改参数(可空)
    int  (*verify)(Ctx&);                                      // 校验, 0=通过(可空)
};
```

`Ctx` 是唯一要拿的东西：

| 成员 | 含义 |
| --- | --- |
| `mem` / `log` | 前端注入的内存与日志 |
| `fb_base` / `fb_w` / `fb_h` | 帧缓冲基址、画面尺寸 |
| `lanes` | 并发 lane 数 = `warps * 8` |
| `frame` | 第几帧（`frame_params` 用） |
| `params` | 常量区参数，**键是字节偏移** |
| `p(off, def)` / `pf(off, def)` | 取参数（整数 / 浮点位型），缺就用默认 |
| `r(addr)` / `w(addr, v)` | 读/写一个字的内存 |

请求顺序固定为 `canvas → view → init → frame_params → verify`，
不需要的钩子留 `nullptr` 即可。

## 3. 两个前端怎么接（各十几行）

```cpp
// 适配器: 把前端的内存/日志接成 verify::Mem / verify::LogSink
struct SimMem final : verify::Mem { Machine& m; ... };
struct RtlMem final : verify::Mem { uint32_t read(a) override { return ram_read(a); } ... };

verify::Ctx ctx{mem, log};
ctx.lanes = warps * 8;                                  // 每 warp 8 lane
verify::canvas(name, &ctx.fb_w, &ctx.fb_h, ctx.log);    // 1. 画面
verify::view(name, ctx);                                // 2. 视口
kernel_specs::fill(*spec, env, ctx.params);             // 3. 常量区参数
verify::init(name, ctx);                                // 4. 输入缓冲
... 下发 LOAD_KERNEL/PARAMS/LAUNCH/WAIT ...
if (verify::verify(name, ctx) != 0) rc |= 3;            // 5. 校验
```

逐帧渲染再加一句 `ctx.frame = frame; verify::frame_params(name, ctx);`
然后重新下发 PARAMS/LAUNCH。

## 4. 加一个内核 = 加两个表项

1. `sw/kernels/kernel_specs.h` 加 `Spec`（常量区布局、默认 warp 数）；
2. 本目录 `cases_builtin.h` 加一个 `Case` 并在 `kCases[]` 里登记。

两个 main、两个 Makefile、RTL 都不用动。删内核就是删这两项
（`verify::find` 返回空 ⇒ 只跑不校验，并打警告）。

## 5. 校验的三条约定

- **按 lane 收敛后的数组校验**：内核只写前 `warps*8` 个元素，用
  `active_count(N, ctx)` 得到真正会被写的个数，否则小 warp 数会把没人算的尾部当失败。
- **按位比较浮点**：参考模型用 `fbits()` 生成期望值，和内核输出逐位比，
  不用 epsilon（`-0.0`、NaN 的语义都是被测试的对象）。
- **参考模型必须会报错**：给一块没跑过内核的内存，`verify` 一定要判失败。
  这一点由 `sw/verify/test_verify.cpp` 兜住。

## 6. 自检

```bash
g++ -std=c++17 -Wall -I sw sw/verify/test_verify.cpp -o build/test_verify && ./build/test_verify
```

检查：每个 `kernel_specs` 项都有 `Case`（反之亦然）、每个参考模型在
"没跑内核"时确实判失败、未知内核不校验也不报错。

## 7. 与入口糖的关系

两个前端都支持直接写内核名：

```bash
./build/simulator clear            # 等价于 ./build/simulator build/clear.bin
./build/run_sim clear --frames 1   # 镜像名同样可以省略路径
```

名字同时也是 `kernel_specs` 与本目录的查表键，所以"换一个内核跑"
就是换这行的一个词，不需要改代码。

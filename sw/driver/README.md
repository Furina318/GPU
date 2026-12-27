# sw/driver —— GPU 命令驱动层

host 侧的"下命令"这一层：把一条 CP 命令长什么样、怎么塞进环形队列、镜像怎么铺到
显存、怎么敲门等空闲，做成一组与后端无关的头文件。

效果有三条：

- **命令编码只有一处**（`cmd_builder.h`），ISA 模拟器、RTL 协同仿真、上层应用都调它；
- **上层只剩四步**：装镜像 → 起内核 → 等结果 → 校验（`api/gpu_api.h`）；
- **新增一个内核只加两张表**（常量区参数 + 输入/校验用例），不改任何 C++ 开关链。

[共享接口](../../docs/CONFIG.md) 由 `hw/rtl/defines.vh` 导出。驱动通过 `gpu::cfg` 读取生成值，`gpu::cmd` 和 `gpu::driver` 继续提供已有 API。单独编译驱动前先执行 `python3 sw/gpu_config.py --check`。

## 1. 分层

```
L4 用例      sw/verify/             内核的输入/每帧参数/参考模型(加内核只改这里)
L4 应用      sim/simulator/src/main.cpp · sim/run-sim/tb_main.cpp · sw/demo/*
L3 门面      sw/api/gpu_api.h        Gpu::load_kernel / launch / wait_sem / flush_and_wait
L2 构件      sw/driver/ring.h        把 Cmd 序列化进环形队列(回绕 NOP + pad 补齐)
             sw/driver/mem_loader.h  镜像铺盘 + 镜像头校验 + CRC32
             sw/driver/doorbell.h    写 TAIL / 敲门 / 轮询 CP_STATUS
L1 接缝      sw/driver/cp_port.h     CpPort: poke/peek/mmio_write/mmio_read/tick
L0 编码      sw/driver/cmd_builder.h 纯函数 → Cmd{words}  ← 唯一编码点
```

只有 L1 是后端相关的：换一个跑 CP 的地方，实现 `CpPort` 的五个方法就够了。

## 2. 怎么用

### 2.1 先给一个后端

```cpp
#include "driver/cp_port.h"

class MyPort final : public gpu::driver::CpPort {
public:
    void     poke(uint32_t addr, uint32_t word) override;     // 写 GPU 地址空间
    uint32_t peek(uint32_t addr) override;                    // 读 GPU 地址空间
    void     mmio_write(uint32_t off, uint32_t v) override;   // 写 CP 寄存器(按偏移)
    uint32_t mmio_read(uint32_t off) override;                // 读 CP 寄存器
    void     tick(uint32_t cycles) override;                  // 推进时间; 事务级模型可以不要
};
```

寄存器偏移与 `CP_STATUS` 位都在 `cp_port.h` 里（`kRegStatus`/`kRegCmdTail`/`kRegDoorbell`…、
`kStatusIdle`/`kStatusBusy`/`kStatusError`）。

两个现成的后端可以直接抄：

| 后端 | 位置 | 内存 / MMIO / 时间 |
|------|------|--------------------|
| `SimPort` | `sim/simulator/src/sim_port.hpp` | `Machine::mem.st_global` / `CommandProcessor::read_reg` / 无（`tick()` 空实现） |
| `RtlPort` | `sim/run-sim/tb_main.cpp` | AXI RAM 模型 / 真 AXI-Lite 时序 / `tick()` 推进 `eval` |

### 2.2 走门面（推荐）

```cpp
#include "api/gpu_api.h"

gpu::api::Gpu gpu(port, /*base=*/gpu::cmd::QUEUE_BASE, /*size=*/gpu::cmd::QUEUE_SIZE);
gpu.set_warps(4);

if (!gpu.load_kernel("build/clear.bin"))            // mem_loader: 读 + 校验 + 铺盘 + LOAD_KERNEL
    return fail(gpu.error());

std::vector<uint32_t> params = {32, 0xff00ff00, 32, 0, 6};
for (int frame = 0; frame < frames; ++frame) {
    params[3] = frame;
    if (!gpu.launch(params, /*signal_id=*/0)) return fail(gpu.error());
    const int rc = gpu.flush_and_wait(1'000'000);     // 写 TAIL + 敲门 + 等 IDLE
    if (rc != 0) { gpu.dump(stderr); return fail(gpu.error()); }
}
// 读回结果: port.peek(addr)
```

`load_kernel()` 上传镜像并等待加载完成。要将加载、启动和独立的 2D 命令合并提交，可用 `enqueue_kernel()` 代替它，接着调用 `launch()`，最后只调用一次 `flush_and_wait()`。在 CP 读完镜像前，调用方须保留 `src_addr` 处的内容。复用同一上传地址前先等待上一批完成。

`flush_and_wait()` 成功返回 0，CP 报错返回 1，超时返回 -2。同步启动会在进入 IDLE 前更新指定的完成信号量。需要显式等待其他生产者时可用 `wait_sem()`。`launch()` 的 `num_warps=0` 表示用 `set_warps()`，省略 `flags` 会沿用镜像头的值。若 `params` 为空则跳过 `PARAMS`。

在单生产者同步模式下，`Gpu::fits(cmd, following_bytes)` 会计入尚未提交的字节、行填充和回绕 NOP，始终给空环判定留空间。成功等到 IDLE 后继续从当前 TAIL 写入。`push` 空间不足时拒绝写入，调用方应先提交已有命令。短 PARAMS 和 LAUNCH 可通过 `cmd::pack_line` 合并写入一行，两条命令仍独立执行。`launch` 最后的 `command_flags` 参数控制命令头的 `ASYNC_LAUNCH`，与内核镜像的 `launch_flags` 含义不同。

### 2.3 不用门面（自己拼命令）

```cpp
#include "driver/ring.h"
#include "driver/doorbell.h"

gpu::driver::Ring ring(gpu::cmd::QUEUE_BASE, gpu::cmd::QUEUE_SIZE, gpu::cmd::QUEUE_PAD);
ring.set_tail(tail_from_reg);             // 从当前尾指针恢复，push 成功时更新 Ring 内的 tail
for (const gpu::cmd::Cmd& c : cmds)
    if (!ring.push(c, [&](uint32_t a, uint32_t w) { port.poke(a, w); }))
        return fail(ring.error());        // 检查跨环及 NOP 填充错误

const int rc = gpu::driver::flush(port, ring.tail(), /*max_cycles=*/1'000'000);
```

调用方先依据 HEAD 和 TAIL 检查剩余容量，避免覆盖未消费的命令。`Ring` 只做序列化：回绕时写一条 NOP 把剩余空间填掉，命令按 `QUEUE_PAD`(64) 补齐，
一条命令永不跨环末尾。`push()` 写命令时通过你给的 lambda 落盘，所以同一个 `Ring`
既能服务事务级的 `SimPort`，也能服务带日志的 TB。

### 2.4 自检（秒级，不碰仿真器）

```bash
mkdir -p build
g++ -std=c++17 -Wall -Wextra -I sw sw/driver/test_cmd_builder.cpp -o build/test_cmd_builder
./build/test_cmd_builder

g++ -std=c++17 -Wall -Wextra -I sw sw/driver/test_driver.cpp -o build/test_driver
./build/test_driver
```

`test_driver` 用一个假 `CpPort` 跑通 ring 回绕、镜像 CRC、参数表、`Gpu` 门面。

## 3. 接口速查

```cpp
// cmd_builder.h —— 每条命令一个纯函数, 返回 Cmd{words}
gpu::cmd::nop(len) · write_reg(dst, val) · read_reg(src, dst) · load_kernel(src, bytes, sm_mask)
gpu::cmd::launch(pc, num_warps, flags, signal_id, wait_id) · fence() · signal(addr, val)
gpu::cmd::wait_mem(addr, val) · irq(id) · params(off, words) · gemm(desc[16], sig, wait) · two_d(op, args) ·
  three_d_set_reg(off, val) · three_d_clear(color, depth_bits) · three_d_draw(addr, count, fmt, prim, clip_en)
// Cmd::words.size() 就是 length_words; Cmd::bytes() = words.size()*4

// ring.h
Ring(base, size, pad = cmd::QUEUE_PAD); set_tail(t) · tail() · rewind_local() · off() · room()
template <class Poke> bool push(const Cmd&, Poke&& poke);
wrapped() · wrapped_at() · wrapped_words() · error()

// mem_loader.h
upload_words / upload_bytes / upload_file(port, addr, ...) · read_file(path, &bytes)
parse_header(bytes) → ImageHeader{magic,entry_off,size_bytes,flags,crc32,payload,reserved[2]}
check_image(bytes, hdr) → ImageError{kOk,kTooSmall,kMagic,kEntryAlign,kSizeMismatch,kPayload,kReserved,kCrc}
load_image(port, src_addr, path, &hdr)

// doorbell.h
ring_sync_tail(port, tail_addr) · ring_kick(port) · wait_idle(port, max_cycles, &status) · flush(...)

// api/gpu_api.h
Gpu(port, base, size) · configure_queue(base, size) · set_warps / warps · base · tail · rewind
upload(words, addr) / upload(bytes, addr) · push(Cmd)
enqueue_kernel(path, src_addr=IMG_BASE, sm_mask=0x3)
load_kernel(path, src_addr=IMG_BASE, sm_mask=0x3, max_cycles)
launch(params, signal_id=SEM_NONE, wait_id=SEM_NONE, num_warps=0, flags=0xFFFFFFFF, const_off=0)
wait_sem(sem_addr, value) · flush_and_wait(max_cycles) · dump(FILE*) · error()
```

### GEMM 描述符

`gpu::cmd::gemm(desc, sig, wait)` 接受 16 个字。构造器保留 word0 的命令标志，写入长度和 opcode，并用 sig、wait 覆盖 word1。矩阵标志位在 word9，不能填到命令标志里。对 `A[M,K] × W[N,K]ᵀ`，word5 为 `(N << 16) | M`，word6 低半字为 K，word9 为 `0x200`。A、B、C 基址按 16 B 对齐。跨距用元素数表示。

首次联调可复现 [C++ 标量 GEMM](../../docs/TINYGPT.md#11-先跑一笔标量-gemm)。仿真 SoC 默认启用 [8×8 INT8 阵列](../../hw/rtl/tensor/README.md)。272 条描述符单独就需 17,408 B，超过默认 4 KiB 环。[联合推理](../../sim/run-sim/rtl_tinygpt.hpp)每次提交一条，等 CP 退休后读取结果。第 64 条恰好结束在环末，Ring 将 TAIL 写回基址，CP 退休时 HEAD 跟随折回。每个请求自然回卷 4 次，无需手动重置指针。

## 4. 怎么扩展

### 加一条新命令

1. 先在 [命令手册](../../docs/CMDS.md) 定义字段，在 `hw/rtl/defines.vh` 分配编码，再同步生成头文件、RTL 译码和 C++ CP。
2. `cmd_builder.h` 加一个 builder：`word0 = (len<<16) | (flags<<8) | opcode`，
   `word1 = (signal_id<<16) | wait_id`（**所有命令**都是这个布局）；
3. 有完成语义就在 `api/gpu_api.h` 加一个薄封装；
4. `test_cmd_builder.cpp` 加断言；`tb/tests/cp/` 里补一条与 `cmd_decode.sv` 对拍的用例。

### 加一个内核 / 改参数

要改两处，都在 `sw/` 里，两个前端都不用动：

1. `kernels/kernel_specs.h`：加一张 `Spec{name, warps, params[], n}`，参数写成
   `{字节偏移, 来源, 立即数}`，来源有七种：`kImm`（地址/颜色/整数）、`kF32`（FP32 位模式）、
   `kFbPixels`、`kFbW`、`kFbWm1`、`kLog2FbW`、`kWarpsLanes`（`warps * 8`——**每 warp 8 lane**）。
2. `verify/cases_builtin.h`：加一个 `Case`（输入初始化 / 每帧参数 / 参考模型），
   见 `sw/verify/README.md`。

表里没有的内核照样能跑，只是用调用方给的 warps、没有默认参数、也不校验。

### 加一个后端

实现 `CpPort` 的五个方法（`tick()` 只有带时序的后端才需要），
然后 `gpu::api::Gpu gpu(port);` 之后的所有代码都能复用。

### 加一个"多阶段命令流"API

放 `sw/api/`，不要往 `sw/driver/` 塞业务语义：driver 只认识"命令 / 队列 / 镜像 / 寄存器"。

## 5. 必须遵守的约定

- `Cmd::words.size()` 即 `length_words`，不另存长度。
- 命令按 `QUEUE_PAD`(64) 补齐；一条命令不许跨环末尾；队列尾放不下 NOP 填充时**报错**而不是硬写。
- 镜像头：`magic = 0x53474B31("SGK1")`、`entry_off` 4B 对齐且 `32 <= entry <= size`、
  `size` 等于文件长度、`payload == size - entry`、`reserved == 0`、
  CRC32 覆盖 `[entry, size)`（多项式 `0xEDB88320`，初值/终值取反）。
- 常量区大小 4KB，参数偏移必须 4B 对齐且在区内。
- `ring.h` / `mem_loader.h` 的错误文案与 `sim/simulator/src/cp.cpp` 逐字一致——
  `sim/simulator/tests/run_tests.py` 靠日志字符串断言（"队列回绕"、"放不下 NOP 填充"）。
- 头文件 C++17、header-only、只依赖 `<cstdint>/<cstddef>/<cstdio>/<cstring>/<map>/<string>/<vector>`。
- 全部头文件同时被 ISA 模拟器（`-I sw`）和 Verilator TB（`-I $(ROOT)/sw`）编译。

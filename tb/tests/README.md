# 测试目录

测试按**被测子系统**分目录，不再把内存模块塞在 `core/` 下：

| 目录 | 内容 | 默认 `make test` |
|---|---|---|
| `core/` | SM 顶层与前端：`core`（端到端内核）、`fetch`、`simt_stack` | 是 |
| `mem/` | 存储子系统：`shared_mem`、`lsu`、`global_mem`、`axi_arb`，以及叶子模块 `instr_mem`/`lsu_coalescer`/`lsu_scheduler`/`wcb`/`mem_map`/`cp_adapter` | 关键模块是；叶子模块只在 `make test-all` |
| `cp/` | 命令处理器：`cp`、`cmd_cache`、`crc32_word` | `cp`/`cmd_cache` 是；`crc32_word` 只在 `make test-all` |
| `fpu/` | FPU 顶层与叶子：`fpu`、`fcvt`，以及 `fpu_decoder`/`fpu_arbiter` | `fpu`/`fcvt` 是；叶子只在 `make test-all` |

## 默认集（`make test`）

只跑跨模块契约最关键、且不依赖某个叶子实现细节的用例：

```
core  fetch  simt_stack  shared_mem  lsu  global_mem  axi_arb
cp    cmd_cache           fpu         fcvt
```

共 11 个 DUT。叶子模块（`instr_mem`、`lsu_coalescer`、`lsu_scheduler`、`wcb`、
`mem_map`、`cp_adapter`、`crc32_word`、`fpu_decoder`、`fpu_arbiter*`、`fetch_imem`、
`simt_stack_ovf`）保留在 `make test-all`，因为它们的契约已经被上层用例覆盖，
只有改到对应模块内部时才需要单独跑。

## 新增用例的放置规则

- 改 SM 数据通路/前端 → `core/`
- 改共享/全局内存、LSU、AXI → `mem/`
- 改 CP/命令缓存 → `cp/`
- 改 FPU 内部 → `fpu/`
- 跨子系统的性能/启动时间用例放在它主要覆盖的子系统里，只保留**斜率/上界**断言，
  不要绑定某个内核的绝对拍数。

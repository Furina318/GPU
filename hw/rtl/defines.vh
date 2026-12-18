`ifndef DEFINES_VH
`define DEFINES_VH

// 共享硬件配置。导出区只放单行整数常量，sw/gpu_config.py 生成 C++ 接口。
// GPU_CONFIG_BEGIN
// ISA 和 SM。通道数与每个 SM 常驻的 warp 数相互独立。
`define RESET_PC          32'h0000_0000
`define WARP_SIZE         8
`define NUM_SM            2
`define WARPS_PER_SM      4
`define NUM_GPR           32
`define NUM_PRED          4
`define SIMT_STACK_DEPTH  8
`define SHARED_MEM_SIZE   16384
`define SHARED_BANKS      8
`define INSTR_SRAM_SIZE   16384

// 全局地址，单位为字节。MMIO_END 是不包含的上界。
`define MMIO_BASE         32'h0000_0000
`define MMIO_END          32'h0000_1000
`define CMD_QUEUE_BASE    32'h0100_0000
`define CMD_QUEUE_SIZE    32'd4096
`define CONST_BASE        32'h0200_0000
`define CONST_SIZE        32'h0000_1000
`define KERNEL_IMG_BASE   32'h0200_1000
`define KERNEL_IMG_SIZE   32'h0000_7000
`define SEM_BASE          32'h0300_0000
`define SEM_SIZE          32'h0100_0000
`define FB_BASE           32'h1000_0000
`define DDR_BASE          32'h8000_0000

// CP 复位值与镜像协议
`define CP_TIMEOUT_CYCLES 32'h0010_0000
`define IMG_MAGIC         32'h5347_4b31
`define IMG_HDR_BYTES     32'd32
`define SEM_COUNT         16'd256
`define SEM_NONE          16'hffff
`define PARAMS_MAX_WORDS  16'd256

// 命令编码，CMDS §3
`define CMD_NOP         8'h00
`define CMD_WRITE_REG   8'h01   // CMDS §3: 0x01 = WRITE_REG(原宏名 CMD_WAIT_REG 是笔误)
`define CMD_READ_REG    8'h02
`define CMD_LOAD_KERNEL 8'h03
`define CMD_LAUNCH      8'h04
`define CMD_FENCE       8'h05
`define CMD_SIGNAL      8'h06
`define CMD_WAIT        8'h07
`define CMD_IRQ         8'h08
`define CMD_PARAMS      8'h09
`define CMD_GEMM        8'h18

// 2D 命令 -- GFX.md §4(CMDS §3: 0x10..0x17 归 2D)
`define CMD_2D_FILL     8'h10
`define CMD_2D_BLIT     8'h11
`define CMD_2D_DRAW     8'h12
`define CMD_2D_SET_REG  8'h13
`define CMD_2D_FLUSH    8'h14
`define CMD_2D_DRAW_INDEXED 8'h15
`define CMD_2D_BLIT_STRETCH 8'h16
`define CMD_2D_SET_PALETTE  8'h17

// CP MMIO 偏移，CMDS §7
`define MMIO_CP_STATUS      8'h00  // R
`define MMIO_CP_ERROR       8'h04  // R/W
`define MMIO_CMD_HEAD       8'h08  // R/W
`define MMIO_CMD_TAIL       8'h0c  // R/W
`define MMIO_DOORBELL       8'h10  // W
`define MMIO_IRQ_STATUS     8'h14  // R/W
`define MMIO_IRQ_ENABLE     8'h18  // R/W
`define MMIO_SM_DONE        8'h1c  // R
`define MMIO_SM0_ERROR      8'h20  // R/W
`define MMIO_SM1_ERROR      8'h24  // R/W
`define MMIO_SEM_BASE       8'h28  // R/W
`define MMIO_CMD_QUEUE_BASE 8'h2c  // R/W
`define MMIO_CMD_QUEUE_SIZE 8'h30  // R/W
`define MMIO_CONST_BASE     8'h34  // R
`define MMIO_FB_BASE        8'h38  // R/W
`define MMIO_DDR_BASE       8'h3c  // R
`define MMIO_CP_RESET       8'h40  // W
`define MMIO_TIMEOUT_CYCLES 8'h44  // R/W
`define MMIO_SM_KERNEL_MASK 8'h48  // R
`define MMIO_SM0_FAULT_PC   8'h4c  // R
`define MMIO_SM1_FAULT_PC   8'h50  // R
`define MMIO_GEMM_STATUS    8'h60  // R
`define MMIO_GEMM_ERROR     8'h64  // R/W
`define MMIO_2D_STATUS      8'h68  // R
`define MMIO_2D_ERROR       8'h6c  // R/W
// 模拟器的 3D 扩展。RTL 预留这些编号。
`define MMIO_3D_STATUS      8'h70  // R
`define MMIO_3D_ERROR       8'h74  // R/W
`define CMD_3D_SET_REG      8'h1a
`define CMD_3D_CLEAR        8'h1b
`define CMD_3D_DRAW         8'h1c

// 2D_SET_REG 的寄存器偏移，与 CP MMIO 分开编址。
`define GFX_REG_FB_WIDTH         16'h00
`define GFX_REG_FB_HEIGHT        16'h04
`define GFX_REG_FB_STRIDE        16'h08
`define GFX_REG_FB_FORMAT        16'h0c
`define GFX_REG_SCISSOR_X        16'h10
`define GFX_REG_SCISSOR_Y        16'h14
`define GFX_REG_SCISSOR_W        16'h18
`define GFX_REG_SCISSOR_H        16'h1c
`define GFX_REG_BLEND_MODE       16'h20
`define GFX_REG_COLKEY           16'h24
`define GFX_REG_COLKEY_EN        16'h28
`define GFX_REG_TEX_BASE         16'h2c
`define GFX_REG_TEX_FORMAT       16'h30
`define GFX_REG_TEX_FILTER       16'h34

// 错误码，CMDS §8
`define CPERR_NONE              4'd0
`define CPERR_CMD               4'd1
`define CPERR_LAUNCH_REJECT     4'd2
`define CPERR_BUS               4'd3
`define CPERR_TIMEOUT           4'd4
`define CPERR_ILLEGAL_STATE     4'd5
`define CPERR_STALE_SM_ERROR    4'd6
`define CPERR_SM_FAULT          4'd7
`define CPERR_ENGINE_FAULT      4'd8
`define SMERR_NONE              4'd0
`define SMERR_ILLEGAL_INSTR     4'd1
`define SMERR_SIMT_OVF          4'd2
`define SMERR_BAD_ALIGN         4'd3
`define SMERR_BAR_DIVERGENT     4'd4
`define SMERR_NO_RECOV          4'd5
`define SMERR_MMIO_ACCESS       4'd6
`define SMERR_NO_MEM_REGION     4'd7
`define SMERR_INTERNAL          4'd8
`define SMERR_BUS               4'd9

`define GFXERR_NONE              4'd0
`define GFXERR_BAD_FORMAT        4'd1
`define GFXERR_BAD_REG           4'd2
`define GFXERR_BAD_ALIGN         4'd3
`define GFXERR_OUT_OF_RANGE      4'd4
`define GFXERR_BAD_PRIM          4'd5
`define GFXERR_BAD_PARAM         4'd6
`define GFXERR_BUS_ERROR         4'd7

// CP_STATUS、LAUNCH 与命令标志位、IRQ 位号
`define CP_STATUS_BIT_IDLE       0
`define CP_STATUS_BIT_BUSY       1
`define CP_STATUS_BIT_ERROR      2
`define FLAG_USES_BARRIER        0
`define FLAG_USES_SHARED         1
`define FLAG_USES_GLOBAL_WRITE   2
`define FLAG_REQUIRES_SINGLE_SM  3
`define CFLAG_SYNC               0
`define CFLAG_IRQ_ON_DONE        1
`define CFLAG_ASYNC_LAUNCH       2
`define CFLAG_ASYNC_2D           3
`define IRQ_BIT_CP_ERROR         0
`define IRQ_BIT_CMD_DONE         1
`define IRQ_BIT_LAUNCH_DONE      2
`define IRQ_BIT_2D_DONE          3
`define IRQ_BIT_GEMM_DONE        4
`define IRQ_BIT_3D_DONE          5  // 模拟器扩展
// GPU_CONFIG_END

// RTL 派生值。mem_map 的两个兼容参数使用包含式末地址。
`define MAX_WARPS      (`NUM_SM * `WARPS_PER_SM)
`define MAX_WARP_ID    (`MAX_WARPS - 1)
`define CLOG_GPR       $clog2(`NUM_GPR)
`define CLOG_PRED      $clog2(`NUM_PRED)
`define CLOG_INSTR     $clog2(`INSTR_SRAM_SIZE / 4)
`define CONST_END      (`CONST_BASE + `CONST_SIZE - 1)
`define KERNEL_IMG_END (`KERNEL_IMG_BASE + `KERNEL_IMG_SIZE - 1)

`define UNUSED_VAR(x)   /* verilator lint_off GENUNNAMED */ \
                        if (1) begin \
                            /* verilator lint_off UNUSED */ \
                            logic [$bits(x)-1:0] __unused = x; \
                            /* verilator lint_on UNUSED */ \
                        end \
                        /* verilator lint_on GENUNNAMED */

`define UNUSED_PIN(x)   /* verilator lint_off PINCONNECTEMPTY */ \
                        . x () \

`define ZERO_PIN(x)     /* verilator lint_off PINCONNECTEMPTY */ \
                        . x(0) \

`endif // DEFINES_VH

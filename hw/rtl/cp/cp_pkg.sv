`ifndef CP_PKG_SV
`define CP_PKG_SV

`include "defines.vh"

package cp_pkg;

    // CP_ERROR
    typedef enum logic [3:0] {
        CPERR_NONE          = `CPERR_NONE,
        CPERR_CMD           = `CPERR_CMD,
        CPERR_LAUNCH_REJECT = `CPERR_LAUNCH_REJECT,
        CPERR_BUS           = `CPERR_BUS,
        CPERR_TIMEOUT       = `CPERR_TIMEOUT,
        CPERR_ILLEGAL_STATE = `CPERR_ILLEGAL_STATE,
        CPERR_STALE_SM_ERROR= `CPERR_STALE_SM_ERROR,
        CPERR_SM_FAULT      = `CPERR_SM_FAULT,
        CPERR_ENGINE_FAULT  = `CPERR_ENGINE_FAULT
    } cp_err_t;

    // 引擎号
    typedef enum logic [1:0] { ENG_NONE = 2'd0, ENG_2D = 2'd1, ENG_GEMM = 2'd2 } cp_eng_t;

    // 引擎状态
    localparam int ENG_ST_BUSY  = 0;
    localparam int ENG_ST_DONE  = 1;
    localparam int ENG_ST_ERROR = 2;

    // 引擎 payload:GEMM 16 字(64B)、2D 最大 9 字 ⇒ 一条命令最多 16 字(64B)

    // 常量区与镜像
    localparam logic [31:0] CONST_SIZE     = `CONST_SIZE;        // 4KB
    localparam logic [31:0] IMG_MAGIC      = `IMG_MAGIC;   // "SGK1"
    localparam logic [31:0] IMG_HDR_BYTES  = `IMG_HDR_BYTES;
    localparam logic [15:0] SEM_NONE       = `SEM_NONE;

    // 各命令的 length_words
    localparam logic [15:0] LEN_WRITE_REG   = 16'd4;
    localparam logic [15:0] LEN_READ_REG    = 16'd4;
    localparam logic [15:0] LEN_LOAD_KERNEL = 16'd5;
    localparam logic [15:0] LEN_LAUNCH      = 16'd5;
    localparam logic [15:0] LEN_FENCE       = 16'd2;
    localparam logic [15:0] LEN_SIGNAL      = 16'd4;
    localparam logic [15:0] LEN_IRQ         = 16'd3;
    localparam logic [15:0] LEN_GEMM        = 16'd16;

    // LAUNCH flags
    localparam int FLAG_USES_BARRIER      = `FLAG_USES_BARRIER;
    localparam int FLAG_USES_SHARED       = `FLAG_USES_SHARED;
    // bit2 USES_GLOBAL_WRITE 只是提示(CP/FENCE 可据此省一次冲刷), 本实现不用
    localparam int FLAG_REQUIRES_SINGLE_SM= `FLAG_REQUIRES_SINGLE_SM;

    // cmd_flags(CMDS §4.1): bit0 = CMD_SYNC 目前没有使用者 —— CP 执行完一条
    // 命令本来就已经把写缓冲冲干净了, 保留编号以免以后的扩展挪位。
    /* verilator lint_off UNUSEDPARAM */
    localparam int CFLAG_SYNC        = `CFLAG_SYNC;
    /* verilator lint_on UNUSEDPARAM */
    localparam int CFLAG_IRQ_ON_DONE = `CFLAG_IRQ_ON_DONE;
    // LAUNCH 专用: 发起后不阻塞 CP, 由完成监视器在 SM_DONE 时补信号量/IRQ。
    localparam int CFLAG_ASYNC_LAUNCH = `CFLAG_ASYNC_LAUNCH;
    // 2D 专用: 分发后不阻塞 CP; 完成监视器在 2D DONE 时补信号量/IRQ。
    // 2D_FLUSH 必须同步(它是显式屏障), 不允许带此位。
    localparam int CFLAG_ASYNC_2D = `CFLAG_ASYNC_2D;

    // IRQ 位
    localparam int IRQ_BIT_CP_ERROR    = `IRQ_BIT_CP_ERROR;
    localparam int IRQ_BIT_CMD_DONE    = `IRQ_BIT_CMD_DONE;
    localparam int IRQ_BIT_LAUNCH_DONE = `IRQ_BIT_LAUNCH_DONE;
    localparam int IRQ_BIT_2D_DONE     = `IRQ_BIT_2D_DONE;
    localparam int IRQ_BIT_GEMM_DONE   = `IRQ_BIT_GEMM_DONE;

endpackage

`endif // CP_PKG_SV

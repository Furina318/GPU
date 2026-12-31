`include "defines.vh"

// cp: 整颗 GPU 唯一的命令入口和顺序调度器。
// 硬约束:
//   1) in-order,一次一条;只有确认完成那拍才推进 HEAD(ST_UPD_FIN),失败则停机。
//   2) wait_id 在解码校验之后、执行之前检查。
//   3) 所有等待都有 TIMEOUT_CYCLES 上限。
// 内存口是 req/ack/rsp 两段式,CP 同时只有一个操作在飞;64B 行缓冲服务命令环和
// LOAD_KERNEL 镜像流。寄存器只有 cp_regs 一份,host MMIO 和状态机直连两个口。

module cp import cp_pkg::*; #(
    parameter logic [31:0] QUEUE_BASE_DEF = `CMD_QUEUE_BASE,
    parameter logic [31:0] QUEUE_SIZE_DEF = `CMD_QUEUE_SIZE,
    parameter bit          HAS_GEMM       = 1'b1,
    parameter int          LINE_WORDS     = 16,                 // 64B 行
    parameter bit          SINGLE_SM      = 1'b0,
    parameter bit          HAS_DRAW       = 1'b1
) (
    input  wire         clk            ,
    input  wire         rst            ,

    // host 侧:AXI4-Lite 从口(4KB MMIO 窗口)
    input  wire         s_awvalid      ,
    output logic        s_awready      ,
    input  wire  [31:0] s_awaddr       ,
    input  wire         s_wvalid       ,
    output logic        s_wready       ,
    input  wire  [31:0] s_wdata        ,
    input  wire  [ 3:0] s_wstrb        ,
    output logic        s_bvalid       ,
    input  wire         s_bready       ,
    output logic [ 1:0] s_bresp        ,
    input  wire         s_arvalid      ,
    output logic        s_arready      ,
    input  wire  [31:0] s_araddr       ,
    output logic        s_rvalid       ,
    input  wire         s_rready       ,
    output logic [31:0] s_rdata        ,
    output logic [ 1:0] s_rresp        ,
    output wire         irq            ,
    output wire         reset_engines  ,

    // 内存
    output logic        mem_rd_req     ,
    output logic [31:0] mem_rd_addr    ,
    output logic        mem_rd_line    ,
    input  wire         mem_rd_ack     ,
    input  wire         mem_rd_vld     ,   // 本拍有一个 32 位字
    input  wire [31:0]  mem_rd_word    ,
    input  wire         mem_rd_last    ,   // 本次读的最后一个字
    input  wire         mem_rd_err     ,
    output logic        mem_wr_req     ,
    output logic [31:0] mem_wr_addr    ,
    output logic [31:0] mem_wr_data    ,
    output logic [ 3:0] mem_wr_strb    ,
    input  wire         mem_wr_ack     ,
    input  wire         mem_wr_rsp     ,
    input  wire         mem_wr_err     ,

    //命令缓存统计(只读,给仿真观察用)
    output logic [31:0] cc_hit         ,   // 命令环请求命中次数
    output logic [31:0] cc_miss        ,   // 命令环请求缺失次数
    output logic [31:0] cc_pref        ,   // 预取真正装进缓存的行数
    output logic [31:0] cc_pref_hit    ,   // 预取请求命中次数
    output logic [31:0] cc_pub_cnt     ,   // 发布事件次数
    output logic [31:0] cc_inval_cnt   ,   // 全片失效次数
    output logic [31:0] cc_stream      ,   // 镜像旁路读的行数(不经过命令缓存)

    //SM
    output logic [ 1:0] sm_launch_valid,
    output logic [31:0] sm_launch_pc   ,
    output logic [ 3:0] sm_launch_warps,
    output logic [ 3:0] sm_launch_flags,
    input  wire  [ 1:0] sm_done        ,
    input  wire  [ 3:0] sm0_error      ,
    input  wire  [ 3:0] sm1_error      ,
    input  wire  [31:0] sm0_fault_pc   ,
    input  wire  [31:0] sm1_fault_pc   ,
    output logic [ 1:0] sm_err_clr     ,

    // 指令 SRAM 预加载
    output logic [ 1:0] sram_load_en   ,
    output logic        sram_load_bank ,   // 0/1: 写非活跃 bank
    output logic        sm_fetch_bank  ,   // 0/1: 当前运行的 bank
    output logic [12:0] sram_load_addr ,
    output logic [31:0] sram_load_data ,
    output logic [ 1:0] sram_load_last ,
    input  wire  [ 1:0] sram_load_done ,
    input  wire  [ 1:0] sram_err_ovf   ,

    // 引擎侧
    output logic        eng_valid      ,
    output logic [ 1:0] eng_engine     ,
    output logic [ 7:0] eng_opcode     ,
    output logic [15:0] eng_len        ,
    output logic        eng_wvalid     ,
    output logic [31:0] eng_wdata      ,
    output logic        eng_wlast      ,
    input  wire         eng_ready      ,
    input  wire  [ 2:0] gemm_status    ,
    input  wire  [ 7:0] gemm_error     ,
    input  wire  [ 2:0] twod_status    ,
    input  wire  [ 7:0] twod_error     ,
    output logic [ 1:0] eng_err_clr,
    output logic [31:0] fb_base_o
);
    // 微操作(内存访问):ST_MEM 靠它 + req_sent + cp_ret_state 复用成一个通用执行器
    //   OP_RD_LINE   走命令缓存(取命令);
    //   OP_RD_STREAM 直接读一整行到 line_buf(LOAD_KERNEL 的镜像流式读,不占命令缓存)
    typedef enum logic [2:0] { OP_NONE=0, OP_RD_LINE=1, OP_RD_WORD=2, OP_WR_WORD=3,
                               OP_RD_STREAM=4 } mem_op_t;
    localparam int LBEAT_W = (LINE_WORDS > 1) ? $clog2(LINE_WORDS) : 1;

    // 主状态机:取命令 / 执行 / 提交 / 错误。只有 ST_UPD_FIN 推进 HEAD;
    // ST_MEM 复用为通用内存执行器,靠 mop + cp_ret_state 回到调用点。
    typedef enum logic [4:0] {
        ST_IDLE     , ST_LOADW  , ST_LOADW2     , ST_DECODE   , ST_EXEC     ,
        ST_MEM      , ST_PARAMS , ST_LOADK      , ST_LOADK_ND , ST_LAUNCH   ,
        ST_WAIT_SM  , ST_ENG_SEND, ST_WAIT_ENG  , ST_SEM_WR   , ST_POLL     ,
        ST_POLL_WAIT, ST_UPD_FIN, ST_ERR,
        ST_ASYNC_FIN, ST_ASYNC_WR,
        ST_ASYNC2D_FIN, ST_ASYNC2D_WR
    } cp_state_t;

    cp_state_t cp_state, cp_ret_state;
    mem_op_t   mop;
    logic      req_sent;

    // ── 命令头(取自 word0/word1)与操作数 ────────────────────────────────────
    logic [15:0] len_q;             // word0[31:16] 命令总字数(含头和体)
    logic [ 7:0] flags_q, op_q;     // word0[15:8] cmd_flags ; word0[7:0] opcode
    logic [15:0] sig_q, wait_q;     // word1[31:16] signal_id ; word1[15:0] wait_id
    logic [31:0] cmd_w [0:15];      // 本条命令的前 16 字;更长的部分(PARAMS)按需从行缓存补
    logic [11:0] idx;              // 通用循环下标，LOAD_KERNEL 的有效字地址是 0..4095
    logic [31:0] scratch, scratch2, mem_wr_data_q;
                                   // scratch  = 数据暂存(轮询读回值 / CRC 输入 / 行字)
                                   // scratch2 = 本次内存访问的地址(ST_MEM 直接送出)
                                   // mem_wr_data_q = 写数据
    logic [31:0] w2_q, w3_q;        // word2 / word3 原值(各命令按需解释)
    logic [ 3:0] w4_q;              // LOAD_KERNEL 的 sm_mask / LAUNCH 的 flags
    logic        sig_ok_q;          // 本条命令带信号量(sig_q != SEM_NONE)
    logic        sig_rd_sent;         // UPD_FIN:信号量读已发起, 等写回后再进收尾拍

    // ── 命令级暂存(每条命令开始时由 ST_EXEC 填) ────────────────────────────
    logic [15:0] params_n;          // PARAMS 的字数 N
    logic [31:0] params_dst;        // PARAMS 目标地址 = CONST_BASE + dst_off
    logic [31:0] load_src;          // LOAD_KERNEL 的镜像源地址
    // 译码已保证镜像非空且不超过 16 KiB。4096 字需要 13 位计数，末字地址只需 12 位。
    wire  [12:0] image_words = w3_q[14:2];
    logic [11:0] load_last_idx;
    logic        load_bank, active_bank, loaded_bank;
    logic [1:0]  bank_mask [0:1];   // 每个 bank 装给了哪些 SM
    logic        bank_valid[0:1];
    logic [31:0] img_hdr [0:7];     // 镜像头 = 镜像前 32B(8 字),流式装的时候顺手抓
    logic [ 1:0] load_sm_mask;      // LOAD_KERNEL 装给哪些 SM
    logic [ 3:0] launch_warps_q;    // 本次启动的 warp 总数，顶层连续分配给两个 SM
    logic [ 3:0] launch_flags_q;
    logic [31:0] launch_pc_q;       // = LAUNCH 的 kernel_pc(指令 SRAM 内的字节 PC)
    logic [ 1:0] sm_sel_q, eng_sel_q;
    logic [31:0] poll_addr, poll_val;   // 轮询目标地址 / 达标值
    logic        poll_dst_upd;          // 轮询成功后去哪:0=ST_EXEC 1=ST_UPD_FIN
    logic [ 7:0]  poll_gap;             // 轮询节流倒计时(8 拍→重读一次)
    logic [31:0] timeout_cnt;           // 当前命令/等待已耗拍数,各处等待态自增
    logic        kernel_active_q;
    logic        eng_hdr_sent;          // 引擎头已推,正在推 payload

    // ── 异步 LAUNCH 的完成监视器 ────────────────────────────────────────────
    logic        launch_async_q;        // 当前 LAUNCH 命令是否带 ASYNC 标志
    logic        async_active_q;        // 监视器使能(LAUNCH 发起到完成处理完)
    logic        async_fired_q;         // LAUNCH 脉冲已经发过(SM_DONE 才可信)
    logic        async_done_pending;    // SM_DONE 已到, 等 CP 处理信号量/IRQ
    logic        async_err_pending;     // SM_ERROR/超时, 等 CP 处理
    logic        async_sem_done;        // 完成信号量 RMW 已发起
    logic [ 1:0] async_sm_sel_q;
    logic [15:0] async_sig_q;
    logic [ 3:0] async_err_code;
    logic [31:0] async_timeout_cnt;
    cp_state_t   async_ret_state;

    // ── 异步 2D 的完成监视器:与异步 LAUNCH 同构,但看 2D 状态 ─────────────
    logic        twod_async_q;          // 当前 2D 命令带 ASYNC 标志
    logic        twod_async_active_q;   // 从分发到完成现场处理完
    logic        twod_async_fired_q;    // 命令头已被 2D 接收, DONE 才可信
    logic        twod_async_done_pending;
    logic        twod_async_err_pending;
    logic        twod_async_sem_done;
    logic [15:0] twod_async_sig_q;
    logic        twod_async_irq_q;
    logic [ 3:0] twod_async_err_code;
    logic [31:0] twod_async_timeout_cnt;
    cp_state_t   twod_async_ret_state;

    // 64B 行缓冲:整行读入后按字消费。
    logic [31:0] line_buf [0:LINE_WORDS-1];
    logic [31:6] line_base;         // 哪一行(地址去掉低 6 位)
    logic        line_valid;

    // ── 命令缓存(cmd_cache)接口:整行读全走它,命中 2 拍 ────────────────────
    logic                     cc_req;       // 请求一整行(电平,直到 cc_rsp)
    logic [31:6]              cc_req_line;
    logic                     cc_rsp;
    logic [31:6]              cc_rsp_line;
    logic [LINE_WORDS*32-1:0] cc_rsp_data;
    logic                     cc_rsp_err;
    logic [31:6]              cc_ring_base; // 命令环首行
    logic [31:6]              cc_ring_end;  // 命令环最后一行的行号 + 1
    logic                     cc_pub;       // 单拍:有区域被(重新)发布
    logic [31:6]              cc_pub_s;     // 发布区域 [s, e) 的行号
    logic [31:6]              cc_pub_e;
    logic                     cc_inval_all; // 整片失效
    logic                     cc_busy;      // 缓存占着内存口
    logic                     cc_m_rd_req;
    logic [31:0]              cc_m_rd_addr;
    logic [31:0]              cc_ctr_hit, cc_ctr_miss, cc_ctr_pref;
    logic [31:0]              cc_ctr_pref_hit, cc_ctr_pub, cc_ctr_inval;
    logic                     cc_rd_ack, cc_rd_vld, cc_rd_last, cc_rd_err;
    logic [31:0]              cc_rd_word;
    logic                     cp_rd_ack, cp_rd_vld, cp_rd_last, cp_rd_err, cp_rd_req;
    logic                     cp_port_busy;

    // stream_active 覆盖镜像流从发起到最后 R 拍,期间禁止命令缓存碰内存口。
    logic                     stream_active;
    logic [LBEAT_W-1:0]       stream_beat;
    logic [31:0]              stream_cnt;

    // LOAD_KERNEL 行双缓冲:读第 n+1 行与写第 n 行重叠。
    typedef enum logic [1:0] {IR_IDLE, IR_AR, IR_BEAT} img_rd_state_t;
    img_rd_state_t            img_rd_state;
    logic [31:0]              img_buf [0:1][0:LINE_WORDS-1];
    logic [1:0]               img_prod, img_cons;   // 每个 buffer 的生产/消费 toggle
    logic                     img_rd_buf, img_wr_buf;
    logic [11:0]              img_line, img_total_lines;
    logic [3:0]               img_beat;
    logic                     img_rd_active, img_rd_req, img_rd_err_q;
    logic                     img_rd_err_pulse;    // 读引擎单拍: 本行读失败
    logic [31:0]              img_rd_addr;
    logic                     img_rd_ack, img_rd_vld, img_rd_last, img_rd_err;

    // 寄存器文件接口
    logic [31:0] head, tail, queue_base, queue_size, sem_base, timeout_cycles;
    /* verilator lint_off UNUSEDSIGNAL */   // kernel_mask 只给 MMIO 读, img_entry 只做镜像元数据
    logic [ 1:0] kernel_mask;
    logic [31:0] img_entry [0:1];
    /* verilator lint_on UNUSEDSIGNAL */
    logic [31:0] img_size [0:1], img_flags [0:1];
    logic [ 3:0] cp_error;
    logic        doorbell_pend;
    logic        ext_wr, ext_rd, cp_reset_evt, doorbell_evt, chk_wr_ok;
    logic [11:0] ext_addr, chk_addr, int_addr;
    logic [31:0] ext_wdata, int_rdata, regs_ext_rdata;
    logic        int_wr, head_we, img_we;
    logic [11:0] int_wr_addr;
    logic [31:0] int_wr_wdata, head_wdata, img_entry_w, img_size_w, img_flags_w;
    logic [ 1:0] img_sm_mask;
    logic [ 3:0] cp_err_we_data;
    logic        cp_err_we, doorbell_ack;
    logic [ 7:0]  irq_set;
    logic [ 7:0]  ev_irq_cmd;
    logic        ev_cp_error, ev_cmd_done, ev_launch_done, ev_2d_done, ev_gemm_done;

    // ── 状态/指针组合量:CP_STATUS 的两个位、HEAD 的推进量、各路"达标/超时"判据 ──
    wire queued  = (head != tail);              // 队列里还有待处理命令
    wire working = (cp_state != ST_IDLE);       // FSM 正在处理一条命令
    wire busy_i  = queued | working | kernel_active_q | twod_async_active_q;
    wire idle_i  = ~queued & ~working & ~kernel_active_q & ~twod_async_active_q &
                   (cp_error == CPERR_NONE);

    // HEAD 前进 len*4;只有恰好走到环尾才回绕,越界/tail 前都报 CMD_ERROR。
    wire [31:0] next_head_raw = head + {16'h0, len_q} * 32'd4;
    wire [31:0] next_head     = (next_head_raw >= queue_base + queue_size)
                                ? (next_head_raw - queue_size) : next_head_raw;
    // 恰好填到环末时，线性批次可发布末地址，Ring 也可将 TAIL 折回基址。
    // 二者都必须停在此处，不能继续执行环首尚未发布的旧命令。
    wire        tail_at_end   = (tail == queue_base + queue_size);
    wire        is_last_cmd   = (next_head_raw == tail) || (next_head == tail);

    // 只挑本条命令涉及的 SM / 引擎来看,别的组的错误与本次命令无关
    wire [3:0] sm_err_sel = (sm_sel_q[0] ? sm0_error : 4'h0) |
                            (sm_sel_q[1] ? sm1_error : 4'h0);
    wire [2:0] eng_status_sel = (eng_sel_q == ENG_2D) ? twod_status : gemm_status;
    wire       eng_status_err = eng_status_sel[ENG_ST_ERROR];
    wire       eng_status_ok  = eng_status_sel[ENG_ST_DONE] && !eng_status_sel[ENG_ST_BUSY];
    wire       timeout_hit    = (timeout_cnt >= timeout_cycles);   // 所有等待态共用
    wire       is_2d_op       = (op_q >= `CMD_2D_FILL) && (op_q <= `CMD_2D_SET_PALETTE);

    // 异步 LAUNCH 的完成监视(只看异步 LAUNCH 涉及的 SM 组)
    wire [3:0] async_sm_err   = (async_sm_sel_q[0] ? sm0_error : 4'h0) |
                                 (async_sm_sel_q[1] ? sm1_error : 4'h0);
    wire       async_done_now = async_fired_q &&
                                ((sm_done & async_sm_sel_q) == async_sm_sel_q);

    // ── 取指辅助:行命中就吃缓冲里的字,没命中就退化成一次 64B 行读 ───────────
    /* verilator lint_off UNUSEDSIGNAL */   // a 的高位在 line_hit 里比过, 这里只看行内偏移
    function automatic logic line_hit(input logic [31:0] a);
        return line_valid && (a[31:6] == line_base);
    endfunction
    function automatic logic [31:0] line_word(input logic [31:0] a);
        return line_buf[a[5:2]];
    endfunction
    function automatic logic [31:0] cmd_addr(input logic [11:0] i);
        return head + {20'h0, i} * 32'd4;      // 命令第 i 个字的全局地址
    endfunction

    // Vivado 2024.1 requires a named vector for part selects on function results.
    wire [31:0] cmd_addr_i = cmd_addr(idx);
    wire [31:0] cmd_word_i = line_word(cmd_addr_i);
    /* verilator lint_on UNUSEDSIGNAL */

    // LAUNCH 的前置条件
    function automatic logic [3:0] launch_check(
        input logic [31:0] kpc, input logic [3:0] nw, input logic [3:0] lflags,
        input logic [1:0] ssel, input logic [0:0] bank
    );
        logic [1:0] inv;
        inv = ssel;                                                      // 本条命令要用的 SM 组
        if (inv[0] && (sm0_error != 4'h0)) return CPERR_STALE_SM_ERROR;  // 上次错误没清
        if (inv[1] && (sm1_error != 4'h0)) return CPERR_STALE_SM_ERROR;
        if (kpc[1:0] != 2'b00)             return CPERR_CMD;             // pc 4B 对齐
        if (!bank_valid[bank])             return CPERR_CMD;             // 该 bank 没装过镜像
        if (kpc >= img_size[bank])         return CPERR_CMD;             // pc 在镜像内
        if ((bank_mask[bank] & inv) != inv) return CPERR_CMD;            // 涉及的 SM 都装过镜像
        if (img_flags[bank][3:0] != lflags) return CPERR_CMD;            // flags 与镜像头逐位一致
        if ((lflags[FLAG_USES_BARRIER] | lflags[FLAG_USES_SHARED] |
             lflags[FLAG_REQUIRES_SINGLE_SM]) && (nw > `WARPS_PER_SM))
            return CPERR_LAUNCH_REJECT;                                  // 单 SM 语义却跨了 SM
        return CPERR_NONE;
    endfunction

    // WRITE_REG 改队列配置:值合法 + 时机(最后一条且 kernel 空闲)。
    wire wr_que_base = (w2_q == {24'h0, `MMIO_CMD_QUEUE_BASE});
    wire wr_que_size = (w2_q == {24'h0, `MMIO_CMD_QUEUE_SIZE});
    wire que_base_val_ok = (w3_q >= `MMIO_END) && (w3_q[1:0] == 2'b00);   // 4B 对齐且不在 MMIO 窗口
    wire que_size_val_ok = (w3_q >= 32'd8) && (w3_q[2:0] == 3'b000);      // ≥8 且 8 的倍数
    wire que_cfg_state_ok = is_last_cmd & ~kernel_active_q;              // 时机:本命令是最后一条且无 kernel 在跑
    wire wr_reg_bad_state = (wr_que_base | wr_que_size) & ~que_cfg_state_ok;
    wire wr_reg_bad_value = (wr_que_base & ~que_base_val_ok) |
                            (wr_que_size & ~que_size_val_ok);

    wire [1:0] sm_sel_c = (cmd_w[3][3:0] > `WARPS_PER_SM) ? 2'b11 : 2'b01;
    wire [3:0] launch_err_c = launch_check(cmd_w[2], cmd_w[3][3:0], cmd_w[4][3:0],
                                           sm_sel_c, loaded_bank);

    axil_slave u_axil (
        .clk       (clk           ), 
        .rst       (rst           ),
        .s_awvalid (s_awvalid     ), 
        .s_awready (s_awready     ), 
        .s_awaddr  (s_awaddr      ),
        .s_wvalid  (s_wvalid      ),   
        .s_wready  (s_wready      ),   
        .s_wdata   (s_wdata       ), 
        .s_wstrb   (s_wstrb       ),
        .s_bvalid  (s_bvalid      ),   
        .s_bready  (s_bready      ),   
        .s_bresp   (s_bresp       ),
        .s_arvalid (s_arvalid     ), 
        .s_arready (s_arready     ), 
        .s_araddr  (s_araddr      ),
        .s_rvalid  (s_rvalid      ),   
        .s_rready  (s_rready      ),   
        .s_rdata   (s_rdata       ), 
        .s_rresp   (s_rresp       ),
        .reg_wr    (ext_wr        ), 
        .reg_addr  (ext_addr      ), 
        .reg_wdata (ext_wdata     ),
        .reg_rd    (ext_rd        ), 
        .reg_rdata (regs_ext_rdata)
    );

    logic [7:0] irq_status_w, irq_enable_w;
    cp_regs #(
        .QUEUE_BASE_DEF(QUEUE_BASE_DEF), .QUEUE_SIZE_DEF(QUEUE_SIZE_DEF)
    ) u_regs (
        .clk         (clk           ), 
        .rst         (rst           ),
        .ext_wr      (ext_wr        ), 
        .ext_addr    (ext_addr      ), 
        .ext_wdata   (ext_wdata     ),
        .ext_rd      (ext_rd        ), 
        .ext_rdata   (regs_ext_rdata),

        .chk_addr    (chk_addr      ), 
        .chk_wr_ok   (chk_wr_ok     ),
        .cp_reset_evt(cp_reset_evt  ), 
        .doorbell_evt(doorbell_evt  ),

        .busy_i      (busy_i        ), 
        .idle_i      (idle_i        ),

        .sm_done_i     (sm_done     ), 
        .sm0_error_i   (sm0_error   ), 
        .sm1_error_i   (sm1_error   ),
        .sm0_fault_pc_i(sm0_fault_pc), 
        .sm1_fault_pc_i(sm1_fault_pc),
        .gemm_status_i (gemm_status ), 
        .gemm_error_i  (gemm_error  ),
        .twod_status_i (twod_status ), 
        .twod_error_i  (twod_error  ),
        .sm_err_clr    (sm_err_clr  ), 
        .eng_err_clr   (eng_err_clr ),

        .head_o         (head          ), 
        .tail_o         (tail          ), 
        .queue_base_o   (queue_base    ), 
        .queue_size_o   (queue_size    ),
        .sem_base_o     (sem_base      ), 
        .fb_base_o      (fb_base_o     ),
        .timeout_o      (timeout_cycles),
        .kernel_mask_o  (kernel_mask   ), 
        .img_entry_o    (img_entry     ), 
        .img_size_o     (img_size      ),
        .img_flags_o    (img_flags     ), 
        .cp_error_o     (cp_error      ),
        .irq_status_o   (irq_status_w  ), 
        .irq_enable_o   (irq_enable_w  ),
        .doorbell_pend_o(doorbell_pend ),
        .int_addr       (int_addr      ), 
        .int_rdata      (int_rdata     ),
        .int_wr         (int_wr        ), 
        .int_wr_addr    (int_wr_addr   ), 
        .int_wr_wdata   (int_wr_wdata  ),
        
        .head_we        (head_we       ), 
        .head_wdata     (head_wdata    ),
        .tail_we        (head_we && tail_at_end && next_head_raw == tail),
        .tail_wdata     (queue_base    ),
        .cp_err_we      (cp_err_we     ), 
        .cp_err_wdata   (cp_err_we_data),
        .irq_set        (irq_set       ), 
        .doorbell_ack   (doorbell_ack  ),
        .img_we         (img_we        ), 
        .img_sm_mask    (img_sm_mask   ),
        .img_bank       (load_bank     ),
        .img_entry_w    (img_entry_w   ), 
        .img_size_w     (img_size_w    ), 
        .img_flags_w    (img_flags_w   ),
        .irq_o          (irq           )
    );

    // IRQ_STATUS/IRQ_ENABLE 只在 MMIO 读口用得上;这里留两个观测点(波形/调试)
    `UNUSED_VAR(irq_status_w)
    `UNUSED_VAR(irq_enable_w)

    logic       dec_ok, dec_is_engine, dec_is_vendor;
    logic [3:0] dec_err;
    logic [1:0] dec_engine;
    cmd_decode u_dec (
        .len      (len_q         ), 
        .flags    (flags_q[7:2]  ), 
        .opcode   (op_q          ), 
        .signal_id(sig_q         ), 
        .wait_id  (wait_q        ),
        .cmd_w    (cmd_w         ),
        .ok       (dec_ok        ), 
        .err      (dec_err       ), 
        .is_engine(dec_is_engine ), 
        .engine   (dec_engine    ),
        .is_vendor(dec_is_vendor )
    );
    `UNUSED_VAR(dec_is_engine)          // 引擎分派在 ST_EXEC 里按 opcode 判, 这两个留作端口语义
    `UNUSED_VAR(dec_is_vendor)
    
    logic        crc_init, crc_en;
    logic [31:0] crc_val;
    crc32_word u_crc (
        .clk  (clk      ), 
        .rst  (rst      ), 
        .init (crc_init ), 
        .en   (crc_en   ), 
        .data (scratch  ), 
        .crc  (crc_val  )
    );

    // ── 内存口分时复用 ──────────────────────────────────────────────────────
    // 命令行的整行读由 cmd_cache 发(它自己会预取下一行);CP 自己只做单字读/写,
    // 以及 LOAD_KERNEL 的镜像行读(OP_RD_STREAM,绕过命令缓存直接进 line_buf)。
    // 三者互斥:缓存只在 CP 没有操作在飞时才开始回填,CP 只在缓存没占口时才发请求。
    assign cp_port_busy = img_rd_active | stream_active | (mop == OP_RD_WORD)
                        | (mop == OP_WR_WORD) | (mop == OP_RD_STREAM);
    assign cp_rd_req    = ((mop == OP_RD_WORD) || (mop == OP_RD_STREAM))
                        & ~req_sent & ~cc_busy;

    assign mem_rd_req  = cc_busy ? cc_m_rd_req : (img_rd_req ? 1'b1 : cp_rd_req);
    assign mem_rd_addr = cc_busy ? cc_m_rd_addr : (img_rd_req ? img_rd_addr : scratch2);
    assign mem_rd_line = cc_busy | img_rd_req | stream_active | (mop == OP_RD_STREAM);
    assign mem_wr_req  = (mop == OP_WR_WORD) & ~req_sent & ~cc_busy;
    assign mem_wr_addr = scratch2;
    assign mem_wr_data = mem_wr_data_q;
    assign mem_wr_strb = 4'hF;

    // 读回来的数据是 AXI R 的节奏(一拍一个 32 位字),所以这里按"谁占着口"分流
    assign cc_rd_ack  = cc_busy & mem_rd_ack;
    assign cc_rd_vld  = cc_busy & mem_rd_vld;
    assign cc_rd_last = cc_busy & mem_rd_last;
    assign cc_rd_word = mem_rd_word;
    assign cc_rd_err  = cc_busy & mem_rd_err;
    assign cp_rd_ack  = ~cc_busy & mem_rd_ack;
    assign cp_rd_vld  = ~cc_busy & mem_rd_vld;
    assign cp_rd_last = ~cc_busy & mem_rd_last;
    assign cp_rd_err  = ~cc_busy & mem_rd_err;

    assign img_rd_ack  = cp_rd_ack;
    assign img_rd_vld  = cp_rd_vld;
    assign img_rd_last = cp_rd_last;
    assign img_rd_err  = cp_rd_err;
    /* verilator lint_off UNUSEDSIGNAL */
    wire cp_rd_last_un = cp_rd_last;   // 单字读固定一拍, last 与 vld 同拍, 用不着
    /* verilator lint_on UNUSEDSIGNAL */

    // 单字读/写共用一个 ST_MEM,这里按 mop 把两组响应选成一份
    wire        mem_ack = ((mop == OP_RD_WORD) || (mop == OP_RD_STREAM))
                        ? cp_rd_ack : mem_wr_ack;
    wire        mem_vld = (mop == OP_RD_WORD) ? cp_rd_vld : 1'b0;
    wire [31:0] mem_word = mem_rd_word;
    wire        mem_err = (mop == OP_RD_WORD) ? cp_rd_err : mem_wr_err;

    // 失效按发布范围做;只有 CP_RESET/搬动读区域才全片失效。
    wire tail_wr = ext_wr & (ext_addr == {4'h0, `MMIO_CMD_TAIL});
    wire head_wr = ext_wr & (ext_addr == {4'h0, `MMIO_CMD_HEAD});
    wire base_wr = ext_wr & (ext_addr == {4'h0, `MMIO_CMD_QUEUE_BASE});
    wire size_wr = ext_wr & (ext_addr == {4'h0, `MMIO_CMD_QUEUE_SIZE});

    logic [31:6] tail_pub;      // 已经发布过的 tail(行号)
    logic        tail_seen;     // 上一次发布是靠写 TAIL 做的

    assign cc_ring_base = queue_base[31:6];
    assign cc_ring_end  = 26'((queue_base + queue_size) >> 6);

    wire [31:0] tail_pub_b = {tail_pub, 6'b0};
    // 正常情况下 TAIL 只会向前走且不越过环尾;反向写/越界写无法界定范围,退化为全片失效
    wire tail_adv = tail_wr & (ext_wdata > tail_pub_b) & (ext_wdata <= (queue_base + queue_size));
    wire tail_bad = tail_wr & ~tail_adv & (ext_wdata != tail_pub_b);
    // 没写 TAIL 就敲门:host 就地重发布,活跃区 [head, tail) 都可能变
    wire door_repub = doorbell_evt & ~tail_seen & (tail != head);

    // 发布范围的上界必须是"最后一个被改写的字节所在行 + 1"(开区间)
    // Round the line numbers up directly, without cascading a 32-bit
    // subtract and a second increment into the cache range decoder.
    wire [31:6] tail_adv_end = ext_wdata[31:6] + 26'(|ext_wdata[5:0]);
    wire [31:6] repub_end    = tail[31:6] + 26'(|tail[5:0]);

    assign reset_engines = cp_reset_evt;
    assign cc_inval_all = cp_reset_evt | head_wr | base_wr | size_wr | tail_bad;
    // The cache ignores endpoints when idle. Select between just the two
    // active ranges, without a third mux level for the idle state.
    assign cc_pub = tail_adv || door_repub || (tail_bad && head != tail);
    assign cc_pub_s = tail_adv ? tail_pub : head[31:6];
    assign cc_pub_e = tail_adv ? tail_adv_end : repub_end;

    always_ff @(posedge clk) begin
        if (rst) begin
            tail_pub  <= QUEUE_BASE_DEF[31:6];
            tail_seen <= 1'b0;
        end
        else if (cp_reset_evt) begin
            // CP_RESET:head := tail,读区域重读,发布指针回环首。
            tail_pub  <= QUEUE_BASE_DEF[31:6];
            tail_seen <= 1'b0;
        end
        else if (tail_adv) begin
            tail_pub  <= ext_wdata[31:6];
            tail_seen <= 1'b1;
        end
        else if (doorbell_evt) begin
            tail_seen <= 1'b0;
            if (door_repub) tail_pub <= tail[31:6];
        end
        else if (cc_inval_all) begin
            // 全片失效后发布指针回环首,避免"TAIL 写回原值"漏掉重放批次。
            tail_pub  <= queue_base[31:6];
            tail_seen <= 1'b0;
        end
    end

    cmd_cache #(
        .ADDR_W     (32        ),
        .CACHE_SIZE (64        ),          // 64 组 × 64B = 整个 4KB 命令环
        .BLOCK_SIZE (LINE_WORDS)
    ) u_cmd_cache (
        .clk        (clk        ),
        .rst        (rst || cp_reset_evt),
        .req_valid  (cc_req     ),
        .req_line   (cc_req_line),
        .rsp_valid  (cc_rsp     ),
        .rsp_line   (cc_rsp_line),
        .rsp_data   (cc_rsp_data),
        .rsp_err    (cc_rsp_err ),
        .pub_valid  (cc_pub     ),
        .pub_start_line(cc_pub_s),
        .pub_end_line  (cc_pub_e),
        .inval_all  (cc_inval_all),
        .ring_base_line(cc_ring_base),
        .ring_end_line(cc_ring_end),
        .port_free  (~cp_port_busy),
        .m_rd_req   (cc_m_rd_req),
        .m_rd_addr  (cc_m_rd_addr),
        .m_rd_ack   (cc_rd_ack  ),
        .m_rd_vld   (cc_rd_vld  ),
        .m_rd_word  (cc_rd_word ),
        .m_rd_last  (cc_rd_last ),
        .m_rd_err   (cc_rd_err  ),
        .busy       (cc_busy    ),
        .ctr_hit      (cc_ctr_hit      ),
        .ctr_miss     (cc_ctr_miss     ),
        .ctr_pref     (cc_ctr_pref     ),
        .ctr_pref_hit (cc_ctr_pref_hit ),
        .ctr_pub      (cc_ctr_pub      ),
        .ctr_inval    (cc_ctr_inval    )
    );

    // 统计口:命令环命中/缺失、预取装载/命中、发布/失效、镜像旁路,给仿真观察
    assign cc_hit       = cc_ctr_hit;
    assign cc_miss      = cc_ctr_miss;
    assign cc_pref      = cc_ctr_pref;
    assign cc_pref_hit  = cc_ctr_pref_hit;
    assign cc_pub_cnt   = cc_ctr_pub;
    assign cc_inval_cnt = cc_ctr_inval;
    assign cc_stream    = stream_cnt;

    // 指令 SRAM 预加载(广播到 sm_mask 选中的 SM)
    logic sram_en_q, sram_last_q;
    logic [11:0] sram_addr_q;
    logic [31:0] sram_data_q;
    assign sram_load_en   = {2{sram_en_q}}   & load_sm_mask;
    assign sram_load_bank = load_bank;
    assign sm_fetch_bank  = active_bank;
    assign sram_load_addr = {1'b0, sram_addr_q};   // instr_mem 的 13 位口:最高位判越界
    assign sram_load_data = sram_data_q;
    assign sram_load_last = {2{sram_last_q}} & load_sm_mask;

    // 引擎 payload 流
    assign eng_valid  = (cp_state == ST_ENG_SEND) & ~eng_hdr_sent;
    assign eng_engine = eng_sel_q;
    assign eng_opcode = op_q;
    assign eng_len    = len_q;
    wire [4:0] payload_len = len_q[4:0] - 5'd2;      // payload = word2..word_{len-1}
    assign eng_wvalid = (cp_state == ST_ENG_SEND) & eng_hdr_sent & (idx[4:0] < payload_len);
    assign eng_wdata  = cmd_w[idx[3:0] + 4'd2];      // 最多 14 个字(GEMM 是 16 字命令)
    assign eng_wlast  = eng_wvalid & (idx[4:0] == (payload_len - 5'd1));

    // SM 分发:只亮一拍的脉冲 + 广播给两个 SM
    assign sm_launch_valid = (cp_state == ST_LAUNCH) ? sm_sel_q : 2'b00;
    assign sm_launch_pc    = launch_pc_q;
    assign sm_launch_warps = launch_warps_q;
    assign sm_launch_flags = launch_flags_q;

    // HEAD 推进与清行缓存同拍;sig_rd_sent 区分信号量 RMW 的两趟。
    assign head_we    = (cp_state == ST_UPD_FIN) & (sig_rd_sent | ~sig_ok_q);
    assign head_wdata = next_head;

    // 镜像头的三个字段在 LOADK_ND 通过校验后写回寄存器文件(供之后 LAUNCH 核对)
    assign img_entry_w = img_hdr[1];
    assign img_size_w  = img_hdr[2];
    assign img_flags_w = img_hdr[3];
    assign chk_addr    = cmd_w[2][11:0];
    assign int_addr    = w2_q[11:0];
    assign int_wr_addr = w2_q[11:0];
    assign int_wr_wdata= w3_q;
    logic [7:0] ev_irq;
    always_comb begin                       // CMDS §7.4 的中断位
        ev_irq = 8'h0;
        ev_irq[IRQ_BIT_CP_ERROR]    = ev_cp_error;
        ev_irq[IRQ_BIT_CMD_DONE]    = ev_cmd_done;
        ev_irq[IRQ_BIT_LAUNCH_DONE] = ev_launch_done;
        ev_irq[IRQ_BIT_2D_DONE]     = ev_2d_done;
        ev_irq[IRQ_BIT_GEMM_DONE]   = ev_gemm_done;
    end
    assign irq_set     = ev_irq | ev_irq_cmd;

    // 异步 LAUNCH 完成监视:只置 pending/超时,SEM/IRQ 仍由 ST_ASYNC_FIN 统一写。
    always_ff @(posedge clk) begin
        if (rst || cp_reset_evt || !async_active_q) begin
            async_done_pending <= 1'b0;
            async_err_pending  <= 1'b0;
            async_err_code     <= CPERR_NONE;
            async_timeout_cnt  <= 32'h0;
        end else if (!async_done_pending && !async_err_pending) begin
            if (async_timeout_cnt >= timeout_cycles) begin
                async_err_pending <= 1'b1;
                async_err_code    <= CPERR_TIMEOUT;
            end
            else begin
                async_timeout_cnt <= async_timeout_cnt + 32'd1;
                if (async_sm_err != 4'h0) begin
                    async_err_pending <= 1'b1;
                    async_err_code    <= CPERR_SM_FAULT;
                end
                else if (async_done_now) begin
                    async_done_pending <= 1'b1;
                end
            end
        end
    end

    // 异步 2D 完成监视:只置 pending/超时;SEM/IRQ 由 ST_ASYNC2D_FIN 写。
    always_ff @(posedge clk) begin
        if (rst || cp_reset_evt || !twod_async_active_q) begin
            twod_async_done_pending <= 1'b0;
            twod_async_err_pending  <= 1'b0;
            twod_async_err_code     <= CPERR_NONE;
            twod_async_timeout_cnt  <= 32'h0;
        end else if (!twod_async_done_pending && !twod_async_err_pending) begin
            if (twod_async_timeout_cnt >= timeout_cycles) begin
                twod_async_err_pending <= 1'b1;
                twod_async_err_code    <= CPERR_TIMEOUT;
            end
            else begin
                twod_async_timeout_cnt <= twod_async_timeout_cnt + 32'd1;
                if (twod_async_fired_q && twod_status[ENG_ST_ERROR]) begin
                    twod_async_err_pending <= 1'b1;
                    twod_async_err_code    <= CPERR_ENGINE_FAULT;
                end
                else if (twod_async_fired_q && twod_status[ENG_ST_DONE] &&
                         !twod_status[ENG_ST_BUSY]) begin
                    twod_async_done_pending <= 1'b1;
                end
            end
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            cp_state <= ST_IDLE; cp_ret_state <= ST_IDLE; mop <= OP_NONE; req_sent <= 1'b0;
            stream_active <= 1'b0; stream_beat <= '0; stream_cnt <= 32'h0;
            len_q <= 16'h0; flags_q <= 8'h0; op_q <= 8'h0;
            sig_q <= SEM_NONE; wait_q <= SEM_NONE;
            idx <= 12'h0; scratch <= 32'h0; scratch2 <= 32'h0; mem_wr_data_q <= 32'h0;
            w2_q <= 32'h0; w3_q <= 32'h0; w4_q <= 4'h0;
            sig_ok_q <= 1'b0; sig_rd_sent <= 1'b0;
            params_n <= 16'h0; params_dst <= 32'h0;
            load_src <= 32'h0; load_last_idx <= 12'h0; load_sm_mask <= 2'b00;
            launch_warps_q <= 4'h0; launch_flags_q <= 4'h0; launch_pc_q <= 32'h0;
            sm_sel_q <= 2'b00; eng_sel_q <= ENG_NONE;
            poll_addr <= 32'h0; poll_val <= 32'h0; poll_dst_upd <= 1'b0; poll_gap <= 8'h0;
            timeout_cnt <= 32'h0;
            kernel_active_q <= 1'b0; eng_hdr_sent <= 1'b0;
            line_valid <= 1'b0; line_base <= 26'h0;
            int_wr <= 1'b0;
            img_we <= 1'b0; img_sm_mask <= 2'b00;
            cp_err_we <= 1'b0; cp_err_we_data <= 4'h0; doorbell_ack <= 1'b0;
            ev_irq_cmd <= 8'h0; ev_cp_error <= 1'b0; ev_cmd_done <= 1'b0;
            ev_launch_done <= 1'b0; ev_2d_done <= 1'b0; ev_gemm_done <= 1'b0;
            crc_init <= 1'b0; crc_en <= 1'b0;
            sram_en_q <= 1'b0; sram_last_q <= 1'b0;
            sram_addr_q <= 12'h0; sram_data_q <= 32'h0;
            load_bank <= 1'b0; active_bank <= 1'b0; loaded_bank <= 1'b0;
            for (int b = 0; b < 2; b++) begin
                bank_valid[b] <= 1'b0;
                bank_mask[b]  <= 2'b00;
            end
            img_rd_active <= 1'b0; img_rd_err_q <= 1'b0;
            launch_async_q <= 1'b0;
            async_active_q <= 1'b0; async_fired_q <= 1'b0;
            async_sig_q <= SEM_NONE;
            async_sm_sel_q <= 2'b00; async_sem_done <= 1'b0;
            async_ret_state <= ST_IDLE;
            cc_req <= 1'b0;
            twod_async_q <= 1'b0; twod_async_active_q <= 1'b0;
            twod_async_fired_q <= 1'b0; twod_async_sem_done <= 1'b0;
            twod_async_irq_q <= 1'b0; twod_async_ret_state <= ST_IDLE;
            twod_async_sig_q <= SEM_NONE;
            img_cons <= 2'b00;
            img_wr_buf <= 1'b0; img_total_lines <= 12'h0;
        end
        else begin
            int_wr         <= 1'b0;
            img_we         <= 1'b0;
            cp_err_we      <= 1'b0;
            doorbell_ack   <= 1'b0;
            crc_init       <= 1'b0;
            crc_en         <= 1'b0;
            sram_en_q      <= 1'b0;
            sram_last_q    <= 1'b0;
            ev_irq_cmd     <= 8'h0;
            ev_cp_error    <= 1'b0;
            ev_cmd_done    <= 1'b0;
            ev_launch_done <= 1'b0;
            ev_2d_done     <= 1'b0;
            ev_gemm_done   <= 1'b0;

            // 用 cp_rd_last 排空镜像流,CP_RESET 也能清;此前命令缓存不占口。
            if (stream_active && cp_rd_last)
                stream_active <= 1'b0;

            if (img_rd_err_pulse) img_rd_err_q <= 1'b1;
            if (img_rd_active && (img_line >= img_total_lines) &&
                (img_rd_state == IR_IDLE) && (img_prod == img_cons))
                img_rd_active <= 1'b0;

            if (cp_reset_evt) begin
                cp_state        <= ST_IDLE; 
                mop             <= OP_NONE; 
                req_sent        <= 1'b0;
                line_valid      <= 1'b0; 
                cc_req          <= 1'b0;
                stream_active   <= 1'b0;
                eng_hdr_sent    <= 1'b0;
                kernel_active_q <= 1'b0; 
                timeout_cnt     <= 32'h0;
                img_rd_active   <= 1'b0;
                img_cons        <= 2'b00;
                img_rd_err_q    <= 1'b0;
                launch_async_q  <= 1'b0;
                async_active_q  <= 1'b0; async_fired_q <= 1'b0;
                async_sem_done  <= 1'b0;
                async_ret_state <= ST_IDLE;
                twod_async_q <= 1'b0; twod_async_active_q <= 1'b0;
                twod_async_fired_q <= 1'b0; twod_async_sem_done <= 1'b0;
                twod_async_irq_q <= 1'b0; twod_async_ret_state <= ST_IDLE;
                twod_async_sig_q <= SEM_NONE;
                active_bank     <= 1'b0;
                loaded_bank     <= 1'b0;
                load_bank       <= 1'b0;
                for (int b = 0; b < 2; b++) begin
                    bank_valid[b] <= 1'b0;
                    bank_mask[b]  <= 2'b00;
                end
                sig_rd_sent     <= 1'b0;             // 信号量 RMW 半途被复位也要清掉
            end
            else if (cp_state == ST_ERR) begin
                cp_state <= ST_ERR;                       // 停机:等 host 写 CP_RESET
            end
            else case (cp_state)

            // ── 等 DOORBELL。只有一个例外:队列空还来敲门,顺手把 pending 消费掉 ──
            ST_IDLE: begin
                if (twod_async_active_q &&
                    (twod_async_err_pending || twod_async_done_pending)) begin
                    twod_async_ret_state <= ST_IDLE;
                    cp_state             <= ST_ASYNC2D_FIN;
                end
                else if (async_active_q && (async_err_pending || async_done_pending)) begin
                    // 队列空时也要把异步 kernel 的完成现场收掉(信号量/IRQ/错误)
                    async_ret_state <= ST_IDLE;
                    cp_state        <= ST_ASYNC_FIN;
                end
                else if (doorbell_pend) begin
                    if (head == tail) begin
                        doorbell_ack <= 1'b1;       // 空队列敲门:直接消费掉
                    end
                    else begin
                        idx         <= 12'h0; 
                        timeout_cnt <= 32'h0; 
                        cp_state    <= ST_LOADW;
                    end
                end
            end

            // ── 取第 idx 个字。行没命中就先读整行,读完回本态重来(不是跳过) ──────
            // idx=0/1 时顺手抽命令头;idx=1 这一拍同时充当"长度/队列边界"的检查点。
            ST_LOADW: begin
                if (!line_hit(cmd_addr_i)) begin
                    scratch2       <= {cmd_addr_i[31:6], 6'b0};
                    mop            <= OP_RD_LINE;
                    req_sent       <= 1'b0;
                    cp_ret_state   <= ST_LOADW;
                    cp_state       <= ST_MEM;
                end
                else begin
                    cmd_w[idx[3:0]] <= cmd_word_i;
                    if (idx == 12'h0) begin
                        len_q   <= cmd_word_i[31:16];
                        flags_q <= cmd_word_i[15:8];
                        op_q    <= cmd_word_i[7:0];
                        idx     <= 12'h1;
                    end
                    else begin      // idx == 1:抽 sig/wait, 顺带做原 ST_LENCHK 的长度/队列边界校验
                        sig_q  <= cmd_word_i[31:16];
                        wait_q <= cmd_word_i[15:0];
                        if (len_q < 16'd2) begin                 // 任何命令至少 2 字
                            cp_err_we      <= 1'b1;
                            cp_err_we_data <= CPERR_CMD;
                            ev_cp_error    <= 1'b1; 
                            cp_state       <= ST_ERR;
                        end
                        else if (next_head_raw > queue_base + queue_size) begin  // 不许跨环末尾
                            cp_err_we      <= 1'b1;
                            cp_err_we_data <= CPERR_CMD;
                            ev_cp_error    <= 1'b1; 
                            cp_state       <= ST_ERR;
                        end
                        else if ((tail >= head) && (next_head_raw > tail)) begin  // 不许越过 TAIL
                            cp_err_we      <= 1'b1;
                            cp_err_we_data <= CPERR_CMD;
                            ev_cp_error    <= 1'b1; 
                            cp_state       <= ST_ERR;
                        end
                        else begin
                            idx       <= 12'h2;
                            cp_state  <= ST_LOADW2;
                        end
                    end
                end
            end

            // 读命令体(最多 16 字;PARAMS 更长的部分在后面流式读)
            ST_LOADW2: begin
                if ((idx >= 12'd16) || ({4'h0, idx} >= len_q)) begin
                    w2_q <= cmd_w[4'd2]; w3_q <= cmd_w[4'd3]; w4_q <= cmd_w[4'd4][3:0];
                    cp_state   <= ST_DECODE;
                end
                else if (!line_hit(cmd_addr_i)) begin
                    scratch2 <= {cmd_addr_i[31:6], 6'b0};
                    mop      <= OP_RD_LINE;
                    req_sent <= 1'b0;
                    cp_ret_state   <= ST_LOADW2;
                    cp_state       <= ST_MEM;
                end
                else begin
                    cmd_w[idx[3:0]] <= cmd_word_i;
                    idx        <= idx + 12'h1;
                end
            end

            ST_DECODE: begin
                sig_ok_q <= (sig_q != SEM_NONE);     // sig_q 在 LOADW 里已锁存, 这里顺手记下
                if (!dec_ok) begin
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= dec_err;
                    ev_cp_error    <= 1'b1; 
                    cp_state       <= ST_ERR;
                end
                else if ((!HAS_GEMM && dec_engine == ENG_GEMM) ||
                         (!HAS_DRAW && (op_q == `CMD_2D_DRAW || op_q >= `CMD_2D_DRAW_INDEXED && op_q <= `CMD_2D_SET_PALETTE)) ||
                         (SINGLE_SM && op_q == `CMD_LOAD_KERNEL && !w4_q[0]) ||
                         (SINGLE_SM && op_q == `CMD_LAUNCH && w3_q[7:0] > `WARPS_PER_SM)) begin
                    // Reject absent engines and SM slots before waiting or dispatching.
                    cp_err_we      <= 1'b1;
                    cp_err_we_data <= CPERR_CMD;
                    ev_cp_error    <= 1'b1;
                    cp_state       <= ST_ERR;
                end
                else if ((op_q == `CMD_WRITE_REG) && wr_reg_bad_value) begin
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= CPERR_CMD;
                    ev_cp_error    <= 1'b1; 
                    cp_state       <= ST_ERR;
                end
                else if ((op_q == `CMD_WRITE_REG) && wr_reg_bad_state) begin
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= CPERR_ILLEGAL_STATE;
                    ev_cp_error    <= 1'b1; 
                    cp_state       <= ST_ERR;
                end
                else if ((op_q == `CMD_WRITE_REG) && !chk_wr_ok) begin
                    cp_err_we       <= 1'b1;
                     cp_err_we_data <= CPERR_CMD;   // 只读寄存器的写只允许被忽略
                    ev_cp_error     <= 1'b1; 
                    cp_state        <= ST_ERR;
                end
                else if ((op_q == `CMD_LOAD_KERNEL) && kernel_active_q && !async_active_q) begin
                    // 同步 kernel 在跑时不许改镜像; 异步 LAUNCH 允许写非活跃 bank
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= CPERR_ILLEGAL_STATE;
                    ev_cp_error    <= 1'b1; 
                    cp_state      <= ST_ERR;
                end
                else if ((op_q == `CMD_LAUNCH) && (launch_err_c != CPERR_NONE)) begin
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= launch_err_c;
                    ev_cp_error    <= 1'b1; 
                    cp_state       <= ST_ERR;
                end
                else if (wait_q != SEM_NONE) begin
                    poll_addr    <= sem_base + {14'h0, wait_q, 2'b00};
                    poll_val     <= 32'd1;              // wait_id 满足 = SEM[id] != 0
                    poll_dst_upd <= 1'b0;               // 成功之后去 ST_EXEC
                    poll_gap     <= 8'h0;
                    timeout_cnt  <= 32'h0;
                    cp_state     <= ST_POLL;
                end
                else cp_state <= ST_EXEC;
            end

            // 条件等待:ST_POLL 发起读,ST_POLL_WAIT 判值并按 poll_gap 节流。
            ST_POLL: begin
                // A header wait_id may depend on an async producer. Retire
                // pending work between bus accesses. Resume by re-reading
                // poll_addr because the semaphore RMW also uses scratch.
                if (async_active_q && (async_err_pending ||
                    (async_done_pending && !twod_async_err_pending))) begin
                    async_ret_state <= ST_POLL;
                    cp_state        <= ST_ASYNC_FIN;
                end else if (twod_async_active_q &&
                             (twod_async_err_pending || twod_async_done_pending)) begin
                    twod_async_ret_state <= ST_POLL;
                    cp_state             <= ST_ASYNC2D_FIN;
                end else begin
                    scratch2     <= poll_addr;
                    mop          <= OP_RD_WORD;
                    req_sent     <= 1'b0;
                    cp_ret_state <= ST_POLL_WAIT;
                    cp_state     <= ST_MEM;
                end
            end
            ST_POLL_WAIT: begin
                timeout_cnt <= timeout_cnt + 32'd1;
                if (async_err_pending || twod_async_err_pending) begin
                    poll_gap <= '0;
                    cp_state <= ST_POLL;
                end
                else if (poll_gap > 8'h1) begin                  // 节流窗口(8..2):只倒数
                    poll_gap <= poll_gap - 8'h1;
                end
                else if (poll_gap == 8'h1) begin            // 窗口到头 ⇒ 重新读一次(D6)
                    poll_gap <= 8'h0;
                    cp_state <= ST_POLL;
                end
                else if (scratch >= poll_val) begin         // poll_gap==0 = 这一拍刚读到新值
                    timeout_cnt <= 32'h0;
                    cp_state    <= poll_dst_upd ? ST_UPD_FIN : ST_EXEC;
                end
                else if (timeout_hit) begin
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= CPERR_TIMEOUT;
                    ev_cp_error    <= 1'b1; 
                    cp_state       <= ST_ERR;
                end
                else begin
                    poll_gap <= 8'd8;                       // 不满足 ⇒ 等 8 拍再重读
                end
            end

            // 分派台只设参数和下个态;耗时动作交给 ST_MEM/子状态。
            ST_EXEC: begin
                // 未完成的异步 2D 是下一条 2D/WAIT/FENCE 的前置依赖。
                if (twod_async_active_q &&
                    (is_2d_op || (op_q == `CMD_WAIT) || (op_q == `CMD_FENCE))) begin
                    twod_async_ret_state <= ST_EXEC;
                    cp_state             <= ST_ASYNC2D_FIN;
                end
                // 异步 kernel 未完成时,PARAMS/LAUNCH/WAIT/FENCE 必须等它。
                else if (async_active_q && kernel_active_q &&
                    ((op_q == `CMD_PARAMS) || (op_q == `CMD_LAUNCH) ||
                     (op_q == `CMD_WAIT)   || (op_q == `CMD_FENCE))) begin
                    async_ret_state <= ST_EXEC;
                    cp_state         <= ST_ASYNC_FIN;
                end
                else case (op_q)
                    `CMD_NOP, `CMD_FENCE: cp_state <= ST_UPD_FIN;   // FENCE 由 in-order 完成语义兜住

                    `CMD_WRITE_REG: begin
                        int_wr   <= 1'b1;                 // 直接写寄存器文件(内部口)
                        cp_state <= ST_UPD_FIN;
                    end

                    // READ_REG:读 MMIO 寄存器, 再落到全局内存。
                    `CMD_READ_REG: begin
                        scratch2      <= w3_q;
                        mem_wr_data_q <= int_rdata;
                        mop           <= OP_WR_WORD;
                        req_sent      <= 1'b0;
                        cp_ret_state  <= ST_UPD_FIN;
                        cp_state      <= ST_MEM;
                    end

                    `CMD_SIGNAL: begin          // 往指定地址写一个值(就是一次内存写)
                        scratch2      <= w2_q;
                        mem_wr_data_q <= w3_q;
                        mop           <= OP_WR_WORD;
                        req_sent      <= 1'b0;
                        cp_ret_state  <= ST_UPD_FIN;
                        cp_state      <= ST_MEM;
                    end

                    `CMD_WAIT: begin
                        poll_addr    <= w2_q; 
                        poll_val     <= w3_q;
                        poll_dst_upd <= 1'b1;           // 成功之后去 ST_UPD_FIN
                        poll_gap     <= 8'h0; 
                        timeout_cnt  <= 32'h0;
                        cp_state     <= ST_POLL;
                    end

                    `CMD_IRQ: begin
                        ev_irq_cmd <= 8'h1 << w2_q[2:0];
                        cp_state   <= ST_UPD_FIN;
                    end

                    `CMD_PARAMS: begin
                        params_n   <= w3_q[15:0];
                        params_dst <= `CONST_BASE + {16'h0, w2_q[15:0]};
                        idx        <= 12'd4;
                        cp_state   <= ST_PARAMS;
                    end

                    `CMD_LOAD_KERNEL: begin
                        load_bank    <= ~active_bank;   // 写非活跃 bank
                        load_src     <= w2_q;
                        load_last_idx <= 12'(image_words - 13'd1);
                        // A broadcast image also works on a one-SM device.
                        load_sm_mask <= SINGLE_SM ? 2'b01 : w4_q[1:0];
                        idx          <= 12'h0;
                        crc_init     <= 1'b1;
                        // 行双缓冲: 读引擎从 0 行开始, 写侧从 buffer0 开始
                        img_rd_active  <= 1'b1;
                        img_rd_err_q   <= 1'b0;
                        img_wr_buf     <= 1'b0;
                        img_cons       <= 2'b00;
                        img_total_lines <= 12'((image_words + 13'd15) >> 4);
                        cp_state       <= ST_LOADK;
                    end

                    `CMD_LAUNCH: begin
                        launch_pc_q     <= w2_q;
                        launch_warps_q  <= w3_q[3:0];
                        launch_flags_q  <= w4_q[3:0];
                        sm_sel_q        <= sm_sel_c;
                        kernel_active_q <= 1'b1;
                        launch_async_q  <= flags_q[CFLAG_ASYNC_LAUNCH];
                        if (flags_q[CFLAG_ASYNC_LAUNCH]) begin
                            // 异步: 信号量/IRQ 留到完成监视器处理, 这里只记录现场
                            async_active_q     <= 1'b1;
                            async_fired_q      <= 1'b0;
                            async_sig_q        <= sig_q;
                            async_sm_sel_q     <= sm_sel_c;
                            async_sem_done     <= 1'b0;
                            sig_ok_q           <= 1'b0;   // 不在 UPD_FIN 里打信号量
                        end
                        cp_state        <= ST_LAUNCH;
                    end

                    `CMD_GEMM, `CMD_2D_FILL, `CMD_2D_BLIT, `CMD_2D_DRAW,
                    `CMD_2D_SET_REG, `CMD_2D_FLUSH, `CMD_2D_DRAW_INDEXED, `CMD_2D_BLIT_STRETCH, `CMD_2D_SET_PALETTE: begin
                        eng_sel_q    <= dec_engine;     // cmd_decode 已按 opcode 定好引擎
                        eng_hdr_sent <= 1'b0;
                        idx          <= 12'd2;
                        cp_state     <= ST_ENG_SEND;
                        if ((dec_engine == ENG_2D) && flags_q[CFLAG_ASYNC_2D]) begin
                            twod_async_q            <= 1'b1;
                            twod_async_active_q     <= 1'b1;
                            twod_async_fired_q      <= 1'b0;
                            twod_async_sig_q        <= sig_q;
                            twod_async_irq_q        <= flags_q[CFLAG_IRQ_ON_DONE];
                            twod_async_sem_done     <= 1'b0;
                            twod_async_ret_state    <= ST_IDLE;
                            sig_ok_q                <= 1'b0;   // 完成监视器补信号量
                        end
                        else begin
                            twod_async_q <= 1'b0;
                        end
                    end

                    default: cp_state <= ST_UPD_FIN;          // 厂商自定义(0x80..0xFF):按长度跳过
                endcase
            end

            // PARAMS:逐字写常量区。idx 在发起写时即推进, 完成后直接回来判出口
            ST_PARAMS: begin
                if ({4'h0, idx} >= (16'd4 + params_n)) cp_state <= ST_UPD_FIN;
                else if (idx < 12'd16) begin
                    scratch       <= cmd_w[idx[3:0]];
                    scratch2      <= params_dst + {18'h0, (idx - 12'd4), 2'b00};
                    mem_wr_data_q <= cmd_w[idx[3:0]];
                    mop           <= OP_WR_WORD;
                    req_sent      <= 1'b0;
                    idx           <= idx + 12'h1;
                    cp_ret_state  <= ST_PARAMS;
                    cp_state      <= ST_MEM;
                end
                else if (!line_hit(cmd_addr_i)) begin
                    scratch2       <= {cmd_addr_i[31:6], 6'b0};
                    mop            <= OP_RD_LINE;
                    req_sent       <= 1'b0;
                    cp_ret_state   <= ST_PARAMS;              // 取回行后重来这一步
                    cp_state       <= ST_MEM;
                end
                else begin
                    scratch       <= cmd_word_i;
                    scratch2      <= params_dst + {18'h0, (idx - 12'd4), 2'b00};
                    mem_wr_data_q <= cmd_word_i;
                    mop           <= OP_WR_WORD;
                    req_sent      <= 1'b0;
                    idx           <= idx + 12'h1;
                    cp_ret_state  <= ST_PARAMS;
                    cp_state      <= ST_MEM;
                end
            end

            // LOAD_KERNEL:从双缓冲取已读好的行写 SRAM + 算 CRC; 读引擎并行读下一行
            ST_LOADK: begin
                if (img_rd_err_q) begin
                    cp_err_we      <= 1'b1;
                    cp_err_we_data <= CPERR_BUS;
                    ev_cp_error    <= 1'b1;
                    cp_state       <= ST_ERR;
                end
                else if (sram_last_q) begin  // 本拍 SRAM 接收末字，下一拍检查完成和 CRC
                    cp_state <= ST_LOADK_ND;
                end
                else if (img_prod[img_wr_buf] == img_cons[img_wr_buf]) begin
                    // 这一 buffer 还没有新行; 保持在此态等读引擎
                end
                else begin
                    scratch     <= img_buf[img_wr_buf][idx[3:0]];
                    sram_data_q <= img_buf[img_wr_buf][idx[3:0]];
                    sram_addr_q <= idx;
                    sram_en_q   <= 1'b1;
                    sram_last_q <= (idx == load_last_idx);
                    if (idx < 12'd8) img_hdr[idx[2:0]] <= img_buf[img_wr_buf][idx[3:0]];
                    // CRC 只算指令区:从 entry_off 起
                    if ((idx >= 12'd2) && (({20'h0, idx} * 32'd4) >= img_hdr[1]))
                        crc_en <= 1'b1;
                    if (idx != load_last_idx) idx <= idx + 12'h1;
                    if ((idx[3:0] == 4'hF) || (idx == load_last_idx)) begin
                        img_cons[img_wr_buf] <= ~img_cons[img_wr_buf];
                        img_wr_buf           <= ~img_wr_buf;
                    end
                end
            end

            ST_LOADK_ND: begin
                // 等 SRAM 的 load_done, 并校验镜像头
                if (|sram_err_ovf) begin
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= CPERR_CMD;
                    ev_cp_error    <= 1'b1; 
                    cp_state       <= ST_ERR;
                end
                else if (!(|(sram_load_done & load_sm_mask))) begin
                    cp_state <= ST_LOADK_ND;                   // 再等一拍
                end
                else if ((img_hdr[0] != IMG_MAGIC) ||
                         (img_hdr[6] != 32'h0) || (img_hdr[7] != 32'h0) ||
                         (img_hdr[2] != w3_q) ||
                         (img_hdr[1][1:0] != 2'b00) || (img_hdr[1] < IMG_HDR_BYTES) ||
                         (img_hdr[1] > img_hdr[2]) ||
                         (img_hdr[5] != (img_hdr[2] - img_hdr[1])) ||
                         (crc_val != img_hdr[4])) begin
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= CPERR_CMD;
                    ev_cp_error    <= 1'b1; 
                    cp_state       <= ST_ERR;
                end
                else begin
                    img_we      <= 1'b1;
                    img_sm_mask <= load_sm_mask;
                    bank_valid[load_bank] <= 1'b1;
                    bank_mask[load_bank]  <= load_sm_mask;
                    loaded_bank <= load_bank;
                    cp_state    <= ST_UPD_FIN;
                end
            end

            // LAUNCH:分发脉冲(ST_LAUNCH 那一拍 sm_launch_valid 已由组合逻辑给出)
            // → 清零超时计数 → 等涉及的 SM 全 DONE。
            ST_LAUNCH: begin
                timeout_cnt <= 32'h0;
                active_bank <= loaded_bank;     // 从这一拍起 SM 从新 bank 取指
                if (launch_async_q) begin
                    async_fired_q <= 1'b1;      // LAUNCH 脉冲已发, next cycle 起看 SM_DONE
                    cp_state      <= ST_UPD_FIN; // 不等, 继续处理后续命令
                end else begin
                    cp_state      <= ST_WAIT_SM;
                end
            end
            // 完成判据 (sm_done & sm_sel_q) == sm_sel_q:既要求"选中的 SM 都置了
            // done",又自动忽略没参与本次 kernel 的那个 SM 的残留 done。
            ST_WAIT_SM: begin
                timeout_cnt <= timeout_cnt + 32'd1;
                if (sm_err_sel != 4'h0) begin            // 任一涉及 SM 出错 ⇒ kernel 失败
                    cp_err_we       <= 1'b1; 
                    cp_err_we_data  <= CPERR_SM_FAULT;
                    ev_cp_error     <= 1'b1;
                    kernel_active_q <= 1'b0;
                    cp_state        <= ST_ERR;                        // 不写信号量(§4.3)
                end
                else if ((sm_done & sm_sel_q) == sm_sel_q) begin
                    ev_launch_done  <= 1'b1;
                    kernel_active_q <= 1'b0;
                    timeout_cnt     <= 32'h0;
                    cp_state        <= ST_UPD_FIN;
                end
                else if (timeout_hit) begin
                    cp_err_we       <= 1'b1; 
                    cp_err_we_data  <= CPERR_TIMEOUT;
                    ev_cp_error     <= 1'b1;
                    kernel_active_q <= 1'b0;
                    cp_state        <= ST_ERR;
                end
            end

            // 引擎:两段式 —— 先推命令头(eng_valid 一拍),再逐字推 payload。
            // eng_ready 为高才前进,所以引擎忙时 CP 停在这里背压(不排队、不丢命令)。
            ST_ENG_SEND: begin
                if (!eng_hdr_sent) begin
                    if (eng_ready) begin
                        if (twod_async_q && (eng_sel_q == ENG_2D)) twod_async_fired_q <= 1'b1;
                        if (payload_len == 5'd0) begin          // 没有 payload(如 2D_FLUSH)
                            cp_state <= ST_WAIT_ENG; timeout_cnt <= 32'h0;
                        end
                        else begin
                            eng_hdr_sent <= 1'b1;
                            idx          <= 12'h0;
                        end
                    end
                end
                else if (eng_ready) begin
                    if (idx[4:0] == (payload_len - 5'd1)) begin
                        eng_hdr_sent <= 1'b0;
                        timeout_cnt  <= 32'h0;
                        cp_state     <= (twod_async_q && (eng_sel_q == ENG_2D)) ? ST_UPD_FIN : ST_WAIT_ENG;
                    end
                    else idx <= idx + 12'h1;
                end
            end
            ST_WAIT_ENG: begin
                timeout_cnt <= timeout_cnt + 32'd1;
                if (eng_status_err) begin
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= CPERR_ENGINE_FAULT;
                    ev_cp_error    <= 1'b1; 
                    cp_state       <= ST_ERR;
                end
                else if (eng_status_ok) begin
                    if (eng_sel_q == ENG_2D) ev_2d_done   <= 1'b1;
                    else                     ev_gemm_done <= 1'b1;
                    timeout_cnt <= 32'h0;
                    cp_state          <= ST_UPD_FIN;
                end
                else if (timeout_hit) begin
                    cp_err_we      <= 1'b1; 
                    cp_err_we_data <= CPERR_TIMEOUT;
                    ev_cp_error    <= 1'b1;  
                    cp_state       <= ST_ERR;
                end
            end

            // 异步 LAUNCH 的完成处理: 等监视器置 pending, 补信号量/IRQ, 再回到
            // async_ret_state(IDLE、ST_POLL 重读信号量或 ST_EXEC 继续执行)。
            ST_ASYNC_FIN: begin
                if (async_err_pending) begin
                    cp_err_we      <= 1'b1;
                    cp_err_we_data <= async_err_code;
                    ev_cp_error    <= 1'b1;
                    async_active_q  <= 1'b0;
                    async_fired_q   <= 1'b0;
                    kernel_active_q <= 1'b0;
                    async_sem_done  <= 1'b0;
                    cp_state        <= ST_ERR;
                end
                else if (!async_done_pending) begin
                    // 监视器还没看到 SM_DONE; 保持在此态
                end
                else if ((async_sig_q != SEM_NONE) && !async_sem_done) begin
                    scratch2     <= sem_base + {14'h0, async_sig_q, 2'b00};
                    mop          <= OP_RD_WORD;
                    req_sent     <= 1'b0;
                    cp_ret_state <= ST_ASYNC_WR;
                    cp_state     <= ST_MEM;
                end
                else begin
                    ev_launch_done <= 1'b1;   // 与同步 LAUNCH 一致: 完成即置 IRQ_LAUNCH_DONE
                    async_active_q  <= 1'b0;
                    async_fired_q   <= 1'b0;
                    kernel_active_q <= 1'b0;
                    async_sem_done  <= 1'b0;
                    cp_state        <= async_ret_state;
                end
            end

            // 异步 2D 的完成现场:错误/超时优先,否则补信号量/IRQ。
            ST_ASYNC2D_FIN: begin
                if (twod_async_err_pending) begin
                    cp_err_we      <= 1'b1;
                    cp_err_we_data <= twod_async_err_code;
                    ev_cp_error    <= 1'b1;
                    twod_async_active_q <= 1'b0;
                    twod_async_q        <= 1'b0;
                    twod_async_fired_q  <= 1'b0;
                    twod_async_sem_done <= 1'b0;
                    cp_state            <= ST_ERR;
                end
                else if (!twod_async_done_pending) begin
                    // 监视器还没看到 2D DONE; 保持在此态
                end
                else if ((twod_async_sig_q != SEM_NONE) && !twod_async_sem_done) begin
                    scratch2     <= sem_base + {14'h0, twod_async_sig_q, 2'b00};
                    mop          <= OP_RD_WORD;
                    req_sent     <= 1'b0;
                    cp_ret_state <= ST_ASYNC2D_WR;
                    cp_state     <= ST_MEM;
                end
                else begin
                    ev_2d_done <= 1'b1;
                    if (twod_async_irq_q) ev_cmd_done <= 1'b1;
                    twod_async_active_q <= 1'b0;
                    twod_async_q        <= 1'b0;
                    twod_async_fired_q  <= 1'b0;
                    twod_async_sem_done <= 1'b0;
                    cp_state            <= twod_async_ret_state;
                end
            end

            ST_ASYNC2D_WR: begin
                scratch2      <= sem_base + {14'h0, twod_async_sig_q, 2'b00};
                mem_wr_data_q <= scratch + 32'd1;
                mop           <= OP_WR_WORD;
                req_sent      <= 1'b0;
                cp_ret_state  <= ST_ASYNC2D_FIN;
                twod_async_sem_done <= 1'b1;
                cp_state      <= ST_MEM;
            end

            ST_ASYNC_WR: begin
                scratch2      <= sem_base + {14'h0, async_sig_q, 2'b00};
                mem_wr_data_q <= scratch + 32'd1;
                mop           <= OP_WR_WORD;
                req_sent      <= 1'b0;
                cp_ret_state  <= ST_ASYNC_FIN;
                async_sem_done <= 1'b1;
                cp_state      <= ST_MEM;
            end

            // 提交:推进 HEAD(组合脉冲, 见 head_we)、打信号量、置 IRQ
            ST_UPD_FIN: begin
                if (sig_ok_q & ~sig_rd_sent) begin
                    sig_rd_sent  <= 1'b1;
                    scratch2     <= sem_base + {14'h0, sig_q, 2'b00};
                    mop          <= OP_RD_WORD;
                    req_sent     <= 1'b0;
                    cp_ret_state <= ST_SEM_WR;
                    cp_state     <= ST_MEM;
                end
                else begin
                    sig_rd_sent <= 1'b0;
                    if (flags_q[CFLAG_IRQ_ON_DONE] && !(twod_async_q && (eng_sel_q == ENG_2D))) ev_cmd_done <= 1'b1;
                    if (!(twod_async_q && (eng_sel_q == ENG_2D))) line_valid <= 1'b0;
                    if (is_last_cmd) begin
                        doorbell_ack <= 1'b1;            // 队列空便回 IDLE
                        cp_state     <= ST_IDLE;
                    end
                    else begin
                        idx <= 12'h0;
                        cp_state  <= ST_LOADW;
                    end
                end
            end
            // 信号量的读-改-写第二拍:scratch 就是上一步 ST_MEM 读回的 SEM[id]。
            // 只有 CP 会碰信号量(不做 atomics),所以不需要锁或 CAS。
            ST_SEM_WR: begin
                scratch2      <= sem_base + {14'h0, sig_q, 2'b00};
                mem_wr_data_q <= scratch + 32'd1;        // SEM[id] += 1(读-改-写只由 CP 做)
                mop           <= OP_WR_WORD;
                req_sent      <= 1'b0;
                cp_ret_state  <= ST_UPD_FIN;
                cp_state      <= ST_MEM;
            end

            // 内存执行器:命令行读走命令缓存;镜像行读走 OP_RD_STREAM(直接进 line_buf);
            // 单字读/写走 req → ack → rsp 两段握手
            ST_MEM: begin
                if (mop == OP_RD_LINE) begin
                    cc_req      <= 1'b1;
                    cc_req_line <= scratch2[31:6];
                    if (cc_rsp) begin
                        cc_req <= 1'b0;
                        mop    <= OP_NONE;
                        if (cc_rsp_err) begin
                            cp_err_we <= 1'b1; cp_err_we_data <= CPERR_BUS;
                            ev_cp_error <= 1'b1; cp_state <= ST_ERR;
                        end
                        else begin
                            for (int w = 0; w < LINE_WORDS; w++)
                                line_buf[w] <= cc_rsp_data[w*32 +: 32];
                            line_base  <= cc_rsp_line;
                            line_valid <= 1'b1;
                            cp_state   <= cp_ret_state;
                        end
                    end
                end
                else if (!req_sent) begin
                    if (mem_ack) req_sent <= 1'b1;      // ack 之后 req 才会撤销
                end
                else if (mop == OP_RD_STREAM) begin
                    // 镜像行:16 拍逐字落 line_buf(最后一拍与 line_valid 同拍写,
                    // 下一拍 ST_LOADK 就能从缓冲里取到它)
                    if (cp_rd_vld) begin
                        line_buf[stream_beat] <= mem_rd_word;
                        stream_beat <= stream_beat + 1'b1;
                        if (cp_rd_last) begin
                            req_sent    <= 1'b0;
                            mop         <= OP_NONE;
                            stream_beat <= '0;
                            if (cp_rd_err) begin
                                cp_err_we <= 1'b1; cp_err_we_data <= CPERR_BUS;
                                ev_cp_error <= 1'b1; cp_state <= ST_ERR;
                            end
                            else begin
                                line_base  <= scratch2[31:6];
                                line_valid <= 1'b1;
                                cp_state   <= cp_ret_state;
                            end
                        end
                    end
                end
                else if (mop == OP_RD_WORD) begin
                    if (mem_vld) begin                  // 单字读只有一拍
                        req_sent <= 1'b0;
                        mop      <= OP_NONE;
                        if (mem_err) begin
                            cp_err_we <= 1'b1; cp_err_we_data <= CPERR_BUS;
                            ev_cp_error <= 1'b1; cp_state <= ST_ERR;
                        end
                        else begin
                            scratch  <= mem_word;
                            cp_state <= cp_ret_state;
                        end
                    end
                end
                else if (mem_wr_rsp) begin
                    req_sent <= 1'b0;
                    mop      <= OP_NONE;
                    if (mem_err) begin
                        cp_err_we <= 1'b1; cp_err_we_data <= CPERR_BUS;
                        ev_cp_error <= 1'b1; cp_state <= ST_ERR;
                    end
                    else begin
                        cp_state <= cp_ret_state;       // 写操作不需要数据回填
                    end
                end
            end

            default: cp_state <= ST_IDLE;
            endcase
        end
    end

    // LOAD_KERNEL 读引擎:64B/行;prod/cons toggle 做生产-消费握手。
    always_ff @(posedge clk) begin
        if (rst || cp_reset_evt) begin
            img_rd_state    <= IR_IDLE;
            img_rd_req      <= 1'b0;
            img_rd_addr     <= 32'h0;
            img_rd_buf      <= 1'b0;
            img_line        <= 12'h0;
            img_beat        <= 4'h0;
            img_prod         <= 2'b00;
            img_rd_err_pulse <= 1'b0;
        end else begin
            img_rd_err_pulse <= 1'b0;
            if (!img_rd_active) begin
                // 每次新 LOAD_KERNEL 都从 prod/cons=0 开始, 不能沿用上一次的 toggle
                img_rd_state <= IR_IDLE;
                img_rd_req   <= 1'b0;
                img_rd_buf   <= 1'b0;
                img_line     <= 12'h0;
                img_beat     <= 4'h0;
                img_prod     <= 2'b00;
            end else begin
                case (img_rd_state)
                    IR_IDLE: begin
                        img_rd_req <= 1'b0;
                        if (img_line >= img_total_lines) begin
                            // 读完; 主 FSM 看到 img_line>=total 后清 img_rd_active
                        // 消费端固定按 0、1 交替取行。命令预取占用总线时保留
                        // 当前槽，只有成功收到整行才能切换到下一槽。
                        end else if (!cc_busy &&
                                     (img_prod[img_rd_buf] == img_cons[img_rd_buf])) begin
                            img_rd_addr  <= load_src + {14'h0, img_line, 6'b0};
                            img_rd_req   <= 1'b1;
                            img_rd_state <= IR_AR;
                        end
                    end
                    IR_AR: begin
                        if (img_rd_ack) begin
                            img_rd_req   <= 1'b0;
                            img_beat     <= 4'h0;
                            img_rd_state <= IR_BEAT;
                        end
                    end
                    IR_BEAT: begin
                        if (img_rd_err) begin
                            img_rd_err_pulse <= 1'b1;
                            img_rd_req       <= 1'b0;
                            img_rd_state     <= IR_IDLE;
                        end else if (img_rd_vld) begin
                            img_buf[img_rd_buf][img_beat] <= mem_rd_word;
                            if (img_rd_last) begin
                                img_prod[img_rd_buf] <= ~img_prod[img_rd_buf];
                                img_line   <= img_line + 12'h1;
                                img_rd_buf <= ~img_rd_buf;
                                img_rd_state <= IR_IDLE;
                            end else begin
                                img_beat <= img_beat + 4'h1;
                            end
                        end
                    end
                    default: img_rd_state <= IR_IDLE;
                endcase
            end
        end
    end

endmodule

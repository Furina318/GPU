`include "defines.vh"

`ifndef GPU_EXTERNAL_AXI
// 按区搬进局部空间
function automatic logic [31:0] loc_addr(input logic [31:0] a);
    if (a >= `DDR_BASE)                       loc_addr = 32'h0100_0000 + (a - `DDR_BASE);
    else if (a >= `FB_BASE)                   loc_addr = 32'h0010_0000 + (a - `FB_BASE);
    else if (a >= `SEM_BASE)                  loc_addr = 32'h0002_0000 + (a - `SEM_BASE);
    else if (a >= `CONST_BASE)                loc_addr = 32'h0001_0000 + (a - `CONST_BASE);
    else if (a >= `CMD_QUEUE_BASE)            loc_addr = 32'h0000_0000 + (a - `CMD_QUEUE_BASE);
    else                                      loc_addr = 32'h01F0_0000 + {12'h0, a[19:0]};
endfunction
`endif

module gpu_system #(
`ifndef GPU_EXTERNAL_AXI
    parameter int DDR_WORDS = 1 << 23,
`endif
    parameter bit HAS_GEMM = 1'b1,
    parameter bit EXTRA_FADD = 1'b0,
    parameter int DIV_SLOTS = 2,
    parameter bit WIDE_GEMV = 1'b1,
    parameter bit PIPE_GEMV = 1'b1,
    parameter bit WIDE_GEMM = 1'b1
) (
    input  wire clk,
    input  wire rst,

    // AXI4-Lite(CP 的 MMIO 窗口)
    input  wire         h_awvalid ,
    output logic        h_awready ,
    input  wire  [31:0] h_awaddr  ,
    input  wire         h_wvalid  ,
    output logic        h_wready  ,
    input  wire  [31:0] h_wdata   ,
    input  wire  [ 3:0] h_wstrb   ,
    output logic        h_bvalid  ,
    input  wire         h_bready  ,
    output logic [ 1:0] h_bresp   ,
    input  wire         h_arvalid ,
    output logic        h_arready ,
    input  wire  [31:0] h_araddr  ,
    output logic        h_rvalid  ,
    input  wire         h_rready  ,
    output logic [31:0] h_rdata   ,
    output logic [ 1:0] h_rresp   ,

    output logic        irq       ,
    output logic        sm0_done  ,
    output logic        sm1_done  ,
    output logic [ 3:0] sm0_error ,
    output logic [ 3:0] sm1_error ,
`ifdef GPU_EXTERNAL_AXI
    // For out-of-context synthesis. Addresses remain in GPU address space.
    output wire fabric_rst,
    output wire m_arvalid, m_rready, m_awvalid, m_wvalid, m_wlast, m_bready,
    input  wire m_arready, m_rvalid, m_rlast, m_awready, m_wready, m_bvalid,
    output wire [31:0] m_araddr, m_awaddr, m_wdata,
    output wire [7:0] m_arlen, m_awlen,
    output wire [2:0] m_arsize, m_awsize,
    output wire [1:0] m_arburst, m_awburst,
    output wire [3:0] m_wstrb,
    input  wire [31:0] m_rdata,
    input  wire [1:0] m_rresp, m_bresp,

    output wire b_arvalid, b_rready, d_awvalid, d_wvalid, d_wlast, d_bready,
    input  wire b_arready, b_rvalid, d_rlast, d_awready, d_wready, d_bvalid,
    output wire [31:0] b_araddr, d_awaddr,
    output wire [7:0] b_arlen, d_awlen, d_wstrb,
    output wire [2:0] b_arsize, d_awsize,
    output wire [1:0] b_arburst, d_awburst,
    output wire [63:0] d_wdata,
    input  wire [63:0] d_rdata,
    input  wire [1:0] d_rresp, d_bresp
`else
    // DDR 旁路
    input  wire         ram_we    ,
    input  wire  [31:0] ram_addr  ,
    input  wire  [31:0] ram_wdata ,
    output logic [31:0] ram_rdata ,

    // ---- 诊断探针(仿真专用): 内存子系统的关键状态位 ----
    //   [0] sched.gm_busy  [1] sched.fl_busy  [2] sched.sm_busy  [3] sched.gm_is_wr
    //   [4] arb.r_busy     [5] arb.w_busy     [6] gm0.rsp_vld_q  [7] gm0.wcb_empty
    //   [8] gm0.wcb_full   [9] gm0.flush_seen [10] cp_sm_err_clr[0] [11] sm_core_busy[0]
    //   [13:12] sched.gm_owner  [15:14] gm0.rst_r
    output logic [15:0] dbg_mem_ctl ,

    // 统计
    output logic [31:0] ctr_lines,          // A 口事务数，含 CP 单字访问
    output logic [31:0] ctr_b_ar, ctr_b_aw,
    output logic [31:0] ctr_a_rd_bytes, ctr_a_wr_bytes,
    output logic [31:0] ctr_b_rd_bytes, ctr_b_wr_bytes,
    output logic [31:0] ctr_mmio,           // 内核访问 MMIO 的次数(应为 0)
    output logic [31:0] ctr_unmapped,       // 未映射地址次数(应为 0)
    output logic [31:0] ctr_shared_extra,   // 共享内存 bank 冲突的额外拍数
    output logic [31:0] ctr_ar,             // 仲裁器主口上的 AR 事务数
    output logic [31:0] ctr_aw,             // 仲裁器主口上的 AW 事务数
    output logic [31:0] ctr_cc_hit,         // CP 命令缓存:命令环请求命中次数
    output logic [31:0] ctr_cc_miss,        // CP 命令缓存:命令环请求缺失次数
    output logic [31:0] ctr_cc_pref,        // CP 命令缓存:预取真正装进来的行数
    output logic [31:0] ctr_cc_pref_hit,    // CP 命令缓存:预取请求命中次数
    output logic [31:0] ctr_cc_pub,         // CP 命令缓存:发布事件次数
    output logic [31:0] ctr_cc_inval,       // CP 命令缓存:全片失效次数
    output logic [31:0] ctr_cc_stream       // LOAD_KERNEL 镜像旁路读的行数
`endif
);

    //  CP
    logic        cp_mem_rd_req, cp_mem_rd_line, cp_mem_rd_ack, cp_mem_rd_err;
    logic        cp_mem_rd_vld, cp_mem_rd_last;
    logic [31:0] cp_mem_rd_addr, cp_mem_rd_word;
    logic        cp_mem_wr_req, cp_mem_wr_ack, cp_mem_wr_rsp, cp_mem_wr_err;
    logic [31:0] cp_mem_wr_addr;
    logic [31:0] cp_mem_wr_data;
    logic [3:0]  cp_mem_wr_strb;

    logic [1:0]  cp_launch_valid;
    logic [31:0] cp_launch_pc;
    logic [3:0]  cp_launch_warps, cp_launch_flags;
    logic [1:0]  cp_sm_done;
    logic [3:0]  cp_sm0_error, cp_sm1_error;
    logic [31:0] cp_sm0_fault_pc, cp_sm1_fault_pc;
    logic [1:0]  cp_sm_err_clr;

    logic [1:0]  cp_sram_load_en, cp_sram_load_last, cp_sram_load_done, cp_sram_err_ovf;
    logic        cp_sram_load_bank, cp_sm_fetch_bank;
    logic [12:0] cp_sram_load_addr;
    logic [31:0] cp_sram_load_data;

    logic        cp_eng_valid, cp_eng_wvalid, cp_eng_wlast;
    logic        cp_eng_ready, twod_ready, gemm_ready;
    logic [2:0]  gemm_status;
    logic [7:0]  gemm_error;
    logic [1:0]  cp_eng_engine, cp_eng_err_clr;
    logic [7:0]  cp_eng_opcode;
    logic [15:0] cp_eng_len;
    logic [31:0] cp_eng_wdata;
    logic [2:0]  cp_twod_status;
    logic [7:0]  cp_twod_error;
    logic [31:0] cp_fb_base;

    wire reset_engines;
`ifdef GPU_EXTERNAL_AXI
    /* verilator lint_off UNUSEDSIGNAL */ // Simulation-only CP statistics
    wire [31:0] ctr_cc_hit, ctr_cc_miss, ctr_cc_pref, ctr_cc_pref_hit;
    wire [31:0] ctr_cc_pub, ctr_cc_inval, ctr_cc_stream;
    /* verilator lint_on UNUSEDSIGNAL */
`else
    wire fabric_rst;
`endif
    assign fabric_rst = rst || reset_engines;
    cp #(.HAS_GEMM(HAS_GEMM)) u_cp (
        .reset_engines(reset_engines),
        .clk(clk), 
        .rst(rst),

        .s_awvalid    (h_awvalid      ), 
        .s_awready    (h_awready      ), 
        .s_awaddr     (h_awaddr       ),
        .s_wvalid     (h_wvalid       ), 
        .s_wready     (h_wready       ), 
        .s_wdata      (h_wdata        ), 
        .s_wstrb      (h_wstrb        ),
        .s_bvalid     (h_bvalid       ), 
        .s_bready     (h_bready       ), 
        .s_bresp      (h_bresp        ),
        .s_arvalid    (h_arvalid      ), 
        .s_arready    (h_arready      ), 
        .s_araddr     (h_araddr       ),
        .s_rvalid     (h_rvalid       ), 
        .s_rready     (h_rready       ), 
        .s_rdata      (h_rdata        ), 
        .s_rresp      (h_rresp        ),
        .irq          (irq            ),

        .mem_rd_req   (cp_mem_rd_req  ), 
        .mem_rd_addr  (cp_mem_rd_addr ),
        .mem_rd_line  (cp_mem_rd_line ),
        .mem_rd_ack   (cp_mem_rd_ack  ), 
        .mem_rd_vld   (cp_mem_rd_vld  ),
        .mem_rd_word  (cp_mem_rd_word ),
        .mem_rd_last  (cp_mem_rd_last ),
        .mem_rd_err   (cp_mem_rd_err  ),
        .mem_wr_req   (cp_mem_wr_req  ),
        .mem_wr_addr  (cp_mem_wr_addr ),
        .mem_wr_data  (cp_mem_wr_data ), 
        .mem_wr_strb  (cp_mem_wr_strb ),
        .mem_wr_ack   (cp_mem_wr_ack  ), 
        .mem_wr_rsp   (cp_mem_wr_rsp  ), 
        .mem_wr_err   (cp_mem_wr_err  ),

        .sm_launch_valid (cp_launch_valid  ), 
        .sm_launch_pc    (cp_launch_pc     ),
        .sm_launch_warps (cp_launch_warps  ), 
        .sm_launch_flags (cp_launch_flags  ),
        .sm_done         (cp_sm_done       ), 
        .sm0_error       (cp_sm0_error     ), 
        .sm1_error       (cp_sm1_error     ),
        .sm0_fault_pc    (cp_sm0_fault_pc  ), 
        .sm1_fault_pc    (cp_sm1_fault_pc  ),
        .sm_err_clr      (cp_sm_err_clr    ),
        .cc_hit          (ctr_cc_hit       ),
        .cc_miss         (ctr_cc_miss      ),
        .cc_pref         (ctr_cc_pref      ),
        .cc_pref_hit     (ctr_cc_pref_hit  ),
        .cc_pub_cnt      (ctr_cc_pub       ),
        .cc_inval_cnt    (ctr_cc_inval     ),
        .cc_stream       (ctr_cc_stream    ),

        .sram_load_en   (cp_sram_load_en   ), 
        .sram_load_bank (cp_sram_load_bank ),
        .sm_fetch_bank  (cp_sm_fetch_bank  ),
        .sram_load_addr (cp_sram_load_addr ),
        .sram_load_data (cp_sram_load_data ), 
        .sram_load_last (cp_sram_load_last ),
        .sram_load_done (cp_sram_load_done ), 
        .sram_err_ovf   (cp_sram_err_ovf   ),

        .eng_valid  (cp_eng_valid  ), 
        .eng_engine (cp_eng_engine ), 
        .eng_opcode (cp_eng_opcode ),
        .eng_len    (cp_eng_len    ), 
        .eng_wvalid (cp_eng_wvalid ), 
        .eng_wdata  (cp_eng_wdata  ),
        .eng_wlast  (cp_eng_wlast  ), 

        .eng_ready   (cp_eng_ready   ),
        .gemm_status (gemm_status    ),
        .gemm_error  (gemm_error     ),
        .twod_status (cp_twod_status ),
        .twod_error  (cp_twod_error  ),
        .eng_err_clr (cp_eng_err_clr ),
        .fb_base_o   (cp_fb_base     )
    );

`ifndef GPU_EXTERNAL_AXI
    assign dbg_mem_ctl = {2'(u_gm0.rst_r), 2'(u_core0.u_sched.gm_owner),
                          sm_core_busy[0], cp_sm_err_clr[0],
                          u_gm0.flush_seen, u_gm0.wcb_full, u_gm0.wcb_empty,
                          u_gm0.rsp_vld_q,
                          u_arb.w_busy, u_arb.r_busy,
                          u_core0.u_sched.gm_is_wr, u_core0.u_sched.sm_busy,
                          u_core0.u_sched.fl_busy, u_core0.u_sched.gm_busy};

`endif
    /* verilator lint_off UNUSEDSIGNAL */
    logic [3:0] gfx2d_rop_max_used;
    logic [1:0] gfx2d_rop_outstanding;
    logic unused_eng = cp_eng_valid | cp_eng_wvalid | cp_eng_wlast | (|cp_eng_engine) |
                       (|cp_eng_opcode) | (|cp_eng_len) | (|cp_eng_wdata) | (|cp_eng_err_clr) |
                       (|gfx2d_rop_max_used) | (|gfx2d_rop_outstanding);
    /* verilator lint_on UNUSEDSIGNAL */

    //  两个 SM
    logic [ 1:0] sm_grd_valid, sm_grd_ready, sm_grsp_valid, sm_grsp_err;
    logic [ 1:0] sm_gwr_valid, sm_gwr_ready, sm_gwr_err, sm_flush_req, sm_flush_done;
    logic [ 1:0] sm_core_busy;    // core 的 mem_busy(LSU 调度器在忙)
    logic [ 1:0] sm_gm_busy;      // global_mem 的 busy(读/写 FSM 在忙)
    logic [26:0] sm_grd_line [2], sm_gwr_line [2], sm_grsp_line [2];
    logic [ 7:0] sm_grd_wen [2], sm_gwr_wen [2];
    logic [7:0][31:0] sm_grsp_data [2], sm_gwr_data [2];

    // LAUNCH 传入总数，SM1 只启用剩余的 1..4 个槽。
    wire [3:0] sm0_warps = cp_launch_warps > `WARPS_PER_SM ? 4'(`WARPS_PER_SM) : cp_launch_warps;
    wire [3:0] sm1_warps = cp_launch_warps - sm0_warps;

    core #(.EXTRA_FADD(EXTRA_FADD), .DIV_SLOTS(DIV_SLOTS)) u_core0 (
        .err_clr        (cp_sm_err_clr[0]),
        .clk            (clk                  ), 
        .rst(fabric_rst),
        .launch         (cp_launch_valid[0]   ), 
        .launch_pc      (cp_launch_pc         ),
        .launch_warps   (sm0_warps            ),
        .launch_flags   (cp_launch_flags      ),
        .warp_base      (3'd0                 ),
        .sram_load_en   (cp_sram_load_en[0]   ), 
        .sram_load_bank (cp_sram_load_bank    ),
        .fetch_bank     (cp_sm_fetch_bank     ),
        .sram_load_addr (cp_sram_load_addr    ),
        .sram_load_data (cp_sram_load_data    ), 
        .sram_load_last (cp_sram_load_last[0] ),
        .sram_load_done (cp_sram_load_done[0] ), 
        .sram_load_ovf  (cp_sram_err_ovf[0]   ),
        .sm_done        (cp_sm_done[0]        ), 
        .sm_error       (cp_sm0_error         ), 
        .sm_fault_pc    (cp_sm0_fault_pc      ),
        .gmem_rd_valid  (sm_grd_valid[0]      ), 
        .gmem_rd_ready  (sm_grd_ready[0]      ),
        .gmem_rd_line   (sm_grd_line[0]       ), 
        .gmem_rd_wen    (sm_grd_wen[0]        ),
        .gmem_rsp_valid (sm_grsp_valid[0]     ), 
        .gmem_rsp_line  (sm_grsp_line[0]      ),
        .gmem_rsp_data  (sm_grsp_data[0]      ), 
        .gmem_rsp_err   (sm_grsp_err[0]       ),
        .gmem_wr_valid  (sm_gwr_valid[0]      ), 
        .gmem_wr_ready  (sm_gwr_ready[0]      ),
        .gmem_wr_line   (sm_gwr_line[0]       ), 
        .gmem_wr_wen    (sm_gwr_wen[0]        ),
        .gmem_wr_wdata  (sm_gwr_data[0]       ), 
        .gmem_wr_err    (sm_gwr_err[0]        ),
        .flush_req      (sm_flush_req[0]      ), 
        .flush_done     (sm_flush_done[0]     ),
        .mem_busy       (sm_core_busy[0]      )
    );

    core #(.EXTRA_FADD(EXTRA_FADD), .DIV_SLOTS(DIV_SLOTS)) u_core1 (
        .err_clr        (cp_sm_err_clr[1]),
        .clk            (clk                  ), 
        .rst(fabric_rst),
        .launch         (cp_launch_valid[1]   ), 
        .launch_pc      (cp_launch_pc         ),
        .launch_warps   (sm1_warps            ),
        .launch_flags   (cp_launch_flags      ),
        .warp_base      (3'(`WARPS_PER_SM)   ),
        .sram_load_en   (cp_sram_load_en[1]   ), 
        .sram_load_bank (cp_sram_load_bank    ),
        .fetch_bank     (cp_sm_fetch_bank     ),
        .sram_load_addr (cp_sram_load_addr    ),
        .sram_load_data (cp_sram_load_data    ), 
        .sram_load_last (cp_sram_load_last[1] ),
        .sram_load_done (cp_sram_load_done[1] ), 
        .sram_load_ovf  (cp_sram_err_ovf[1]   ),
        .sm_done        (cp_sm_done[1]        ), 
        .sm_error       (cp_sm1_error         ), 
        .sm_fault_pc    (cp_sm1_fault_pc      ),
        .gmem_rd_valid  (sm_grd_valid[1]      ), 
        .gmem_rd_ready  (sm_grd_ready[1]      ),
        .gmem_rd_line   (sm_grd_line[1]       ), 
        .gmem_rd_wen    (sm_grd_wen[1]        ),
        .gmem_rsp_valid (sm_grsp_valid[1]     ), 
        .gmem_rsp_line  (sm_grsp_line[1]      ),
        .gmem_rsp_data  (sm_grsp_data[1]      ), 
        .gmem_rsp_err   (sm_grsp_err[1]       ),
        .gmem_wr_valid  (sm_gwr_valid[1]      ), 
        .gmem_wr_ready  (sm_gwr_ready[1]      ),
        .gmem_wr_line   (sm_gwr_line[1]       ), 
        .gmem_wr_wen    (sm_gwr_wen[1]        ),
        .gmem_wr_wdata  (sm_gwr_data[1]       ), 
        .gmem_wr_err    (sm_gwr_err[1]        ),
        .flush_req      (sm_flush_req[1]      ), 
        .flush_done     (sm_flush_done[1]     ),
        .mem_busy       (sm_core_busy[1]      )
    );

    assign sm0_done  = cp_sm_done[0];
    assign sm1_done  = cp_sm_done[1];
    assign sm0_error = cp_sm0_error;
    assign sm1_error = cp_sm1_error;

    //  仲裁器 + DDR
`ifndef GPU_EXTERNAL_AXI
    logic        m_arvalid, m_arready, m_rvalid, m_rready, m_rlast;
    logic [31:0] m_araddr, m_rdata;
    logic [ 7:0] m_arlen;
    logic [ 2:0] m_arsize;
    logic [ 1:0] m_arburst, m_rresp;
    logic        m_awvalid, m_awready, m_wvalid, m_wready, m_wlast, m_bvalid, m_bready;
    logic [31:0] m_awaddr, m_wdata;
    logic [ 7:0] m_awlen;
    logic [ 2:0] m_awsize;
    logic [ 1:0] m_awburst, m_bresp;
    logic [ 3:0] m_wstrb;
`endif
    logic [ 3:0] gm0_arid, gm0_awid, gm0_bid, gm1_arid, gm1_awid, gm1_bid;
    assign {gm1_bid, gm0_bid} = 8'h00;   // global_mem 是单主口, 写响应 id 不参与路由
    logic [ 3:0] arb_arid, arb_awid;
    /* verilator lint_off UNUSEDSIGNAL */   // 下面这些口只求"接到有名字的信号上"
    logic        unused_eq = (|gm0_arid) | (|gm0_awid) | (|gm0_bid) |
                             (|gm1_arid) | (|gm1_awid) | (|gm1_bid) |
                             (|arb_arid) | (|arb_awid) | (|m_arsize) | (|m_awsize) |
                             (|m_arburst) | (|m_awburst) |
                             (|cp_sm_err_clr) | (|sm_core_busy) | (|sm_gm_busy) |
                             (|d_arsize) | (|d_awsize) | (|d_arburst) | (|d_awburst);
    /* verilator lint_on UNUSEDSIGNAL */

    // 0 = CP, 1 = SM0, 2 = SM1, 3 = GEMM
    logic [3:0]        a_arvalid, a_arready, a_rvalid, a_rready, a_rlast;
    logic [3:0]        a_awvalid, a_awready, a_wvalid, a_wready, a_wlast;
    logic [3:0]        a_bvalid, a_bready;
    logic [3:0][31:0]  a_araddr, a_awaddr, a_rdata, a_wdata;
    logic [3:0][7:0]   a_arlen, a_awlen;
    logic [3:0][2:0]   a_arsize, a_awsize;
    logic [3:0][1:0]   a_arburst, a_awburst, a_rresp, a_bresp;
    logic [3:0][3:0]   a_wstrb;

    // 2D 的 64-bit 通道
`ifdef GPU_EXTERNAL_AXI
    wire d_arvalid, d_arready, d_rvalid, d_rready;
    wire [31:0] d_araddr;
    wire [7:0] d_arlen;
    wire [2:0] d_arsize;
    wire [1:0] d_arburst;
`else
    logic        d_arvalid, d_arready, d_rvalid, d_rready, d_rlast;
    logic        d_awvalid, d_awready, d_wvalid, d_wready, d_wlast;
    logic        d_bvalid, d_bready;
    logic [31:0] d_araddr, d_awaddr;
    logic [63:0] d_rdata, d_wdata;
    logic [7:0]  d_arlen, d_awlen, d_wstrb;
    logic [2:0]  d_arsize, d_awsize;
    logic [1:0]  d_arburst, d_awburst, d_rresp, d_bresp;

`endif
    // CP 适配器 → 主 0
    cp_mem_adapter u_cp_ad (
        .clk      (clk           ), 
        .rst(fabric_rst),
        .rd_req   (cp_mem_rd_req ), 
        .rd_addr  (cp_mem_rd_addr), 
        .rd_line  (cp_mem_rd_line),
        .rd_ack   (cp_mem_rd_ack ), 
        .rd_vld   (cp_mem_rd_vld ),
        .rd_word  (cp_mem_rd_word), 
        .rd_last  (cp_mem_rd_last), 
        .rd_err   (cp_mem_rd_err ),
        .wr_req   (cp_mem_wr_req ), 
        .wr_addr  (cp_mem_wr_addr),
        .wr_data  (cp_mem_wr_data), 
        .wr_strb  (cp_mem_wr_strb),
        .wr_ack   (cp_mem_wr_ack ), 
        .wr_rsp   (cp_mem_wr_rsp ), 
        .wr_err   (cp_mem_wr_err ),
        .m_arvalid(a_arvalid[0]  ), 
        .m_arready(a_arready[0]  ), 
        .m_araddr (a_araddr[0]   ),
        .m_arlen  (a_arlen[0]    ), 
        .m_arsize (a_arsize[0]   ), 
        .m_arburst(a_arburst[0]  ),
        .m_rvalid (a_rvalid[0]   ), 
        .m_rready (a_rready[0]   ), 
        .m_rdata  (a_rdata[0]    ),
        .m_rresp  (a_rresp[0]    ), 
        .m_rlast  (a_rlast[0]    ),
        .m_awvalid(a_awvalid[0]  ), 
        .m_awready(a_awready[0]  ), 
        .m_awaddr (a_awaddr[0]   ),
        .m_awlen  (a_awlen[0]    ), 
        .m_awsize (a_awsize[0]   ), 
        .m_awburst(a_awburst[0]  ),
        .m_wvalid (a_wvalid[0]   ), 
        .m_wready (a_wready[0]   ), 
        .m_wdata  (a_wdata[0]    ),
        .m_wstrb  (a_wstrb[0]    ), 
        .m_wlast  (a_wlast[0]    ),
        .m_bvalid (a_bvalid[0]   ), 
        .m_bready (a_bready[0]   ), 
        .m_bresp  (a_bresp[0]    )
    );

    // SM 全局通路 → 主 1/2
    global_mem u_gm0 (
        .clk       (clk             ), 
        .rst(fabric_rst),
        .rd_valid  (sm_grd_valid[0] ), 
        .rd_ready  (sm_grd_ready[0] ),
        .rd_line   (sm_grd_line[0]  ), 
        .rd_wen    (sm_grd_wen[0]   ),
        .rsp_valid (sm_grsp_valid[0]), 
        .rsp_line  (sm_grsp_line[0] ),
        .rsp_data  (sm_grsp_data[0] ), 
        .rsp_err   (sm_grsp_err[0]  ),
        .wr_valid  (sm_gwr_valid[0] ), 
        .wr_ready  (sm_gwr_ready[0] ),
        .wr_line   (sm_gwr_line[0]  ), 
        .wr_wen    (sm_gwr_wen[0]   ), 
        .wr_wdata  (sm_gwr_data[0]  ),
        .flush_req (sm_flush_req[0] ), 
        .flush_done(sm_flush_done[0]),
        .busy      (sm_gm_busy[0]   ), 
        .wr_err    (sm_gwr_err[0]   ),
        .m_arvalid (a_arvalid[1]    ), 
        .m_arready (a_arready[1]    ),
        .m_araddr  (a_araddr[1]     ), 
        .m_arlen   (a_arlen[1]      ),
        .m_arsize  (a_arsize[1]     ), 
        .m_arburst (a_arburst[1]    ),
        .m_arid    (gm0_arid        ),
        .m_rvalid  (a_rvalid[1]     ), 
        .m_rready  (a_rready[1]     ),
        .m_rdata   (a_rdata[1]      ), 
        .m_rresp   (a_rresp[1]      ), 
        .m_rlast   (a_rlast[1]      ),
        .m_rid     (4'd0            ),
        .m_awvalid (a_awvalid[1]    ), 
        .m_awready (a_awready[1]    ),
        .m_awaddr  (a_awaddr[1]     ), 
        .m_awlen   (a_awlen[1]      ),
        .m_awsize  (a_awsize[1]     ), 
        .m_awburst (a_awburst[1]    ),
        .m_awid    (gm0_awid        ),
        .m_wvalid  (a_wvalid[1]     ), 
        .m_wready  (a_wready[1]     ),
        .m_wdata   (a_wdata[1]      ), 
        .m_wstrb   (a_wstrb[1]      ), 
        .m_wlast   (a_wlast[1]      ),
        .m_bvalid  (a_bvalid[1]     ), 
        .m_bready  (a_bready[1]     ), 
        .m_bresp   (a_bresp[1]      ),
        .m_bid     (gm0_bid         )
    );

    global_mem u_gm1 (
        .clk       (clk             ), 
        .rst(fabric_rst),
        .rd_valid  (sm_grd_valid[1] ), 
        .rd_ready  (sm_grd_ready[1] ),
        .rd_line   (sm_grd_line[1]  ), 
        .rd_wen    (sm_grd_wen[1]   ),
        .rsp_valid (sm_grsp_valid[1]), 
        .rsp_line  (sm_grsp_line[1] ),
        .rsp_data  (sm_grsp_data[1] ), 
        .rsp_err   (sm_grsp_err[1]  ),
        .wr_valid  (sm_gwr_valid[1] ), 
        .wr_ready  (sm_gwr_ready[1] ),
        .wr_line   (sm_gwr_line[1]  ), 
        .wr_wen    (sm_gwr_wen[1]   ), 
        .wr_wdata  (sm_gwr_data[1]  ),
        .flush_req (sm_flush_req[1] ), 
        .flush_done(sm_flush_done[1]),
        .busy      (sm_gm_busy[1]   ), 
        .wr_err    (sm_gwr_err[1]   ),
        .m_arvalid (a_arvalid[2]    ), 
        .m_arready (a_arready[2]    ),
        .m_araddr  (a_araddr[2]     ), 
        .m_arlen   (a_arlen[2]      ),
        .m_arsize  (a_arsize[2]     ), 
        .m_arburst (a_arburst[2]    ),
        .m_arid    (gm1_arid        ),
        .m_rvalid  (a_rvalid[2]     ), 
        .m_rready  (a_rready[2]     ),
        .m_rdata   (a_rdata[2]      ), 
        .m_rresp   (a_rresp[2]      ), 
        .m_rlast   (a_rlast[2]      ),
        .m_rid     (4'd0            ),
        .m_awvalid (a_awvalid[2]    ), 
        .m_awready (a_awready[2]    ),
        .m_awaddr  (a_awaddr[2]     ), 
        .m_awlen   (a_awlen[2]      ),
        .m_awsize  (a_awsize[2]     ), 
        .m_awburst (a_awburst[2]    ),
        .m_awid    (gm1_awid        ),
        .m_wvalid  (a_wvalid[2]     ), 
        .m_wready  (a_wready[2]     ),
        .m_wdata   (a_wdata[2]      ), 
        .m_wstrb   (a_wstrb[2]      ), 
        .m_wlast   (a_wlast[2]      ),
        .m_bvalid  (a_bvalid[2]     ), 
        .m_bready  (a_bready[2]     ), 
        .m_bresp   (a_bresp[2]      ),
        .m_bid     (gm1_bid         )
    );

    // 头和 payload 共用同一个选择信号，仅将目标引擎的 ready 返回给 CP。
    wire select_gemm = HAS_GEMM && cp_eng_engine == cp_pkg::ENG_GEMM;
    wire select_2d = cp_eng_engine == cp_pkg::ENG_2D;
    assign cp_eng_ready = (select_2d && twod_ready) || (select_gemm && gemm_ready);

    // GEMM 按行突发读取，逐字写回，A 口仲裁器锁定响应归属。
    assign a_awlen[3] = 0;
    assign a_arsize[3] = 3'd2;
    assign a_awsize[3] = 3'd2;
    assign a_arburst[3] = 2'b01;
    assign a_awburst[3] = 2'b01;
    assign a_wstrb[3] = 4'hf;
    assign a_wlast[3] = 1'b1;
    // Aligned transposed weights use 8 B beats on the B read channel. All
    // other GEMM reads and every C write remain on the 32-bit A port.
    wire g_arvalid, g_arwide, g_rready;
    wire [31:0] g_araddr;
    wire [7:0] g_arlen;
    wire v_arvalid = g_arvalid && g_arwide;
    wire v_arready, v_rvalid;
    wire v_rready = g_rready && g_arwide;
    assign a_arvalid[3] = g_arvalid && !g_arwide;
    assign a_araddr[3] = g_araddr;
    assign a_arlen[3] = g_arlen;
    assign a_rready[3] = g_rready && !g_arwide;
    if (HAS_GEMM) begin : g_gemm
        gemm_engine #(.WIDE_GEMV(WIDE_GEMV), .PIPE_GEMV(PIPE_GEMV), .WIDE_GEMM(WIDE_GEMM)) u_gemm (
            .clk(clk), .rst(fabric_rst),
            .cmd_valid(cp_eng_valid && select_gemm), .cmd_ready(gemm_ready),
            .cmd_wvalid(cp_eng_wvalid && select_gemm),
            .cmd_wdata(cp_eng_wdata), .cmd_wlast(cp_eng_wlast),
            .err_clr(cp_eng_err_clr[1]), .status(gemm_status), .error(gemm_error),
            .m_arvalid(g_arvalid), .m_arready(g_arwide ? v_arready : a_arready[3]),
            .m_araddr(g_araddr), .m_arlen(g_arlen), .m_arwide(g_arwide),
            .m_rvalid(g_arwide ? v_rvalid : a_rvalid[3]), .m_rready(g_rready),
            .m_rdata(g_arwide ? d_rdata : {32'b0,a_rdata[3]}),
            .m_rresp(g_arwide ? d_rresp : a_rresp[3]), .m_rlast(g_arwide ? d_rlast : a_rlast[3]),
            .m_awvalid(a_awvalid[3]), .m_awready(a_awready[3]), .m_awaddr(a_awaddr[3]),
            .m_wvalid(a_wvalid[3]), .m_wready(a_wready[3]), .m_wdata(a_wdata[3]),
            .m_bvalid(a_bvalid[3]), .m_bready(a_bready[3]), .m_bresp(a_bresp[3])
        );
    end else begin : g_no_gemm
`ifdef VERILATOR
        // The arbiter still exposes the fourth master's response ports.
        wire _unused_gemm = &{1'b0, a_arready[3], a_rvalid[3], a_rlast[3],
                              a_rdata[3], a_rresp[3], a_awready[3], a_wready[3],
                              a_bvalid[3], a_bresp[3], v_arready, v_rvalid};
`endif
        assign gemm_ready = 1'b0;
        assign gemm_status = '0;
        assign gemm_error = '0;
        assign g_arvalid = 1'b0;
        assign g_arwide = 1'b0;
        assign g_araddr = '0;
        assign g_arlen = '0;
        assign g_rready = 1'b0;
        assign a_awvalid[3] = 1'b0;
        assign a_awaddr[3] = '0;
        assign a_wvalid[3] = 1'b0;
        assign a_wdata[3] = '0;
        assign a_bready[3] = 1'b0;
    end

    // 2D 独占 B 口写通道，与矩阵引擎共享读通道。

    gfx2d #(.DATA_W(64)) u_gfx2d (
        .clk         (clk             ),
        .rst(fabric_rst),
        .cmd_valid   (cp_eng_valid && select_2d),
        .cmd_ready   (twod_ready      ),
        .cmd_opcode  (cp_eng_opcode   ),
        .cmd_len     (cp_eng_len      ),
        .cmd_wvalid  (cp_eng_wvalid && select_2d),
        .cmd_wdata   (cp_eng_wdata    ),
        .cmd_wlast   (cp_eng_wlast    ),
        .status      (cp_twod_status  ),
        .error       (cp_twod_error[3:0]),
        .err_clr     (cp_eng_err_clr[0]),  // cp_regs: {GEMM, 2D}
        .fb_base     (cp_fb_base      ),
        .rop_max_used(gfx2d_rop_max_used),
        .rop_outstanding(gfx2d_rop_outstanding),
        .m_awvalid   (d_awvalid    ),
        .m_awready   (d_awready    ),
        .m_awaddr    (d_awaddr     ),
        .m_awlen     (d_awlen      ),
        .m_awsize    (d_awsize     ),
        .m_awburst   (d_awburst    ),
        .m_wvalid    (d_wvalid     ),
        .m_wready    (d_wready     ),
        .m_wdata     (d_wdata      ),
        .m_wstrb     (d_wstrb      ),
        .m_wlast     (d_wlast      ),
        .m_bvalid    (d_bvalid     ),
        .m_bready    (d_bready     ),
        .m_bresp     (d_bresp      ),
        .m_arvalid   (d_arvalid    ),
        .m_arready   (d_arready    ),
        .m_araddr    (d_araddr     ),
        .m_arlen     (d_arlen      ),
        .m_arsize    (d_arsize     ),
        .m_arburst   (d_arburst    ),
        .m_rvalid    (d_rvalid     ),
        .m_rready    (d_rready     ),
        .m_rdata     (d_rdata      ),
        .m_rresp     (d_rresp      ),
        .m_rlast     (d_rlast      )
    );

    assign cp_twod_error[7:4] = 4'h0;

    axi_arb #(.NUM_M(4), .ADDR_W(32), .DATA_W(32), .ID_W(4), .LEN_W(8)) u_arb (
        .clk(clk), .rst(fabric_rst),
        .s_arvalid(a_arvalid), .s_arready(a_arready), .s_araddr(a_araddr),
        .s_arlen(a_arlen), .s_arsize(a_arsize), .s_arburst(a_arburst),
        .s_rvalid(a_rvalid), .s_rready(a_rready), .s_rdata(a_rdata),
        .s_rresp(a_rresp), .s_rlast(a_rlast),
        .s_awvalid(a_awvalid), .s_awready(a_awready), .s_awaddr(a_awaddr),
        .s_awlen(a_awlen), .s_awsize(a_awsize), .s_awburst(a_awburst),
        .s_wvalid(a_wvalid), .s_wready(a_wready), .s_wdata(a_wdata),
        .s_wstrb(a_wstrb), .s_wlast(a_wlast),
        .s_bvalid(a_bvalid), .s_bready(a_bready), .s_bresp(a_bresp),
        .m_arvalid(m_arvalid), .m_arready(m_arready), .m_araddr(m_araddr),
        .m_arlen(m_arlen), .m_arsize(m_arsize), .m_arburst(m_arburst), .m_arid(arb_arid),
        .m_rvalid(m_rvalid), .m_rready(m_rready), .m_rdata(m_rdata),
        .m_rresp(m_rresp), .m_rlast(m_rlast),
        .m_awvalid(m_awvalid), .m_awready(m_awready), .m_awaddr(m_awaddr[31:0]),
        .m_awlen(m_awlen), .m_awsize(m_awsize), .m_awburst(m_awburst), .m_awid(arb_awid),
        .m_wvalid(m_wvalid), .m_wready(m_wready), .m_wdata(m_wdata),
        .m_wstrb(m_wstrb), .m_wlast(m_wlast),
        .m_bvalid(m_bvalid), .m_bready(m_bready), .m_bresp(m_bresp)
    );

`ifndef GPU_EXTERNAL_AXI
    wire [31:0] ddr_araddr = loc_addr(m_araddr[31:0]);
    wire [31:0] ddr_awaddr = loc_addr(m_awaddr[31:0]);
`endif
    // One outstanding burst on B. Round robin on ties, keep the owner
    // through RLAST. Backpressure on one reader cannot consume the other's data.
    logic b_owner_gemv, b_read_busy;
`ifndef GPU_EXTERNAL_AXI
    wire b_arready, b_rvalid;
    wire b_arvalid, b_rready;
    wire [7:0] b_arlen;
    wire [31:0] b_araddr;
`endif
    wire select_v = v_arvalid && (!d_arvalid || !b_owner_gemv);
    assign b_arvalid = !b_read_busy && (v_arvalid || d_arvalid);
    assign b_arlen = select_v ? g_arlen : d_arlen;
    assign b_araddr = select_v ? g_araddr : d_araddr;
`ifdef GPU_EXTERNAL_AXI
    assign b_arsize = select_v ? 3'd3 : d_arsize;
    assign b_arburst = select_v ? 2'b01 : d_arburst;
`endif
    assign b_rready = b_owner_gemv ? v_rready : d_rready;
    assign d_arready = !b_read_busy && !select_v && b_arready;
    assign v_arready = !b_read_busy && select_v && b_arready;
    assign d_rvalid = b_rvalid && !b_owner_gemv;
    assign v_rvalid = b_rvalid && b_owner_gemv;
    always_ff @(posedge clk) begin
        if (fabric_rst) begin
            b_owner_gemv <= 0;
            b_read_busy <= 0;
        end else if (b_arvalid && b_arready) begin
            b_owner_gemv <= select_v;
            b_read_busy <= 1;
        end else if (b_rvalid && b_rready && d_rlast) b_read_busy <= 0;
    end
`ifndef GPU_EXTERNAL_AXI
    wire [31:0] ddr_daraddr = loc_addr(b_araddr);
    wire [31:0] ddr_dawaddr = loc_addr(d_awaddr);
    wire [31:0] ddr_haaddr = loc_addr(ram_addr);

    axi_ram_dual #(.DEPTH_WORDS(DDR_WORDS/2)) u_ddr (
        .clk(clk), .rst(fabric_rst),
        .a_arvalid(m_arvalid), .a_arready(m_arready), .a_araddr(ddr_araddr),
        .a_arlen(m_arlen), .a_rvalid(m_rvalid), .a_rready(m_rready),
        .a_rdata(m_rdata), .a_rresp(m_rresp), .a_rlast(m_rlast),
        .a_awvalid(m_awvalid), .a_awready(m_awready), .a_awaddr(ddr_awaddr),
        .a_awlen(m_awlen), .a_wvalid(m_wvalid), .a_wready(m_wready),
        .a_wdata(m_wdata), .a_wstrb(m_wstrb), .a_wlast(m_wlast),
        .a_bvalid(m_bvalid), .a_bready(m_bready), .a_bresp(m_bresp),
        .b_arvalid(b_arvalid), .b_arready(b_arready), .b_araddr(ddr_daraddr),
        .b_arlen(b_arlen), .b_rvalid(b_rvalid), .b_rready(b_rready),
        .b_rdata(d_rdata), .b_rresp(d_rresp), .b_rlast(d_rlast),
        .b_awvalid(d_awvalid), .b_awready(d_awready), .b_awaddr(ddr_dawaddr),
        .b_awlen(d_awlen), .b_wvalid(d_wvalid), .b_wready(d_wready),
        .b_wdata(d_wdata), .b_wstrb(d_wstrb), .b_wlast(d_wlast),
        .b_bvalid(d_bvalid), .b_bready(d_bready), .b_bresp(d_bresp),
        .stat_a_ar_cnt(ctr_ar), .stat_a_aw_cnt(ctr_aw),
        .stat_b_ar_cnt(ctr_b_ar), .stat_b_aw_cnt(ctr_b_aw),
        .host_we(ram_we), .host_addr(ddr_haaddr), .host_wdata(ram_wdata),
        .host_rdata(ram_rdata)
    );

    // Count each response once. A includes CP traffic, B reads include GFX2D and weights.
    always_ff @(posedge clk) begin
        if (fabric_rst) begin
            ctr_a_rd_bytes <= '0;
            ctr_a_wr_bytes <= '0;
            ctr_b_rd_bytes <= '0;
            ctr_b_wr_bytes <= '0;
        end else begin
            if (m_rvalid && m_rready) ctr_a_rd_bytes <= ctr_a_rd_bytes + 32'd4;
            if (m_wvalid && m_wready) ctr_a_wr_bytes <= ctr_a_wr_bytes + $countones(m_wstrb);
            if (b_rvalid && b_rready) ctr_b_rd_bytes <= ctr_b_rd_bytes + 32'd8;
            if (d_wvalid && d_wready) ctr_b_wr_bytes <= ctr_b_wr_bytes + $countones(d_wstrb);
        end
    end
    logic [3:0] sh_extra;
    assign sh_extra = (u_core0.smem_rsp_valid ? u_core0.smem_conflict : 4'd0)
                    + (u_core1.smem_rsp_valid ? u_core1.smem_conflict : 4'd0);
    logic [1:0] mmio_fault, unmapped_fault;
    logic [3:0] last_err [2];
    for (genvar i = 0; i < 2; i++) begin : g_fault_counter
        wire [3:0] code = i == 0 ? cp_sm0_error : cp_sm1_error;
        always_ff @(posedge clk)
            last_err[i] <= fabric_rst ? 4'd0 : code;
        assign mmio_fault[i] = last_err[i] == 0 && code == `SMERR_MMIO_ACCESS;
        assign unmapped_fault[i] = last_err[i] == 0 && code == `SMERR_NO_MEM_REGION;
    end
    wire [1:0] ev_line = {1'b0, m_arvalid && m_arready} +
                           {1'b0, m_awvalid && m_awready};
    mem_perf u_perf (
        .clk             (clk              ), 
        .rst(fabric_rst),
        .clear           (1'b0             ),
        .ev_line         (ev_line          ), 
        .ev_shared_extra (sh_extra),
        .ev_mmio         ({1'b0, mmio_fault[0]} + {1'b0, mmio_fault[1]}),
        .ev_unmapped     ({1'b0, unmapped_fault[0]} + {1'b0, unmapped_fault[1]}),
        .ctr_lines       (ctr_lines        ), 
        .ctr_shared_extra(ctr_shared_extra ),
        .ctr_mmio        (ctr_mmio         ), 
        .ctr_unmapped    (ctr_unmapped     )
    );

`endif
endmodule

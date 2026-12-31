// ============================================================================
//  gfx2d —— 2D 引擎顶层
//
//  CP 命令流 -> gfx2d_cmd -> FILL/BLIT/DRAW 像素流 -> gfx2d_rop
//  -> AXI4 写；BLIT 源、DRAW 顶点与混合目标读经 gfx2d_fetch 走 AXI4 读。
//  8 项 x 32B 写合并，SoC 中接独立 64-bit AXI 端口。
// ============================================================================

module gfx2d #(
    parameter int DATA_W = 32,
    parameter bit HAS_DRAW = 1'b1
) (
    input  wire        clk,
    input  wire        rst,

    // CP engine command interface
    input  wire        cmd_valid,
    output logic       cmd_ready,
    input  wire [7:0]  cmd_opcode,
    input  wire [15:0] cmd_len,
    input  wire        cmd_wvalid,
    input  wire [31:0] cmd_wdata,
    input  wire        cmd_wlast,

    output logic [2:0] status,
    output logic [3:0] error,
    input  wire        err_clr,
    input  wire [31:0] fb_base,        // CP 侧带: 帧缓冲窗口基址(只读)
    output logic [3:0] rop_max_used,   // 调试/验证: ROP 最大同时驻留行数
    output logic [1:0] rop_outstanding,// 调试/验证: 在飞 AXI 写事务数

    // AXI4 write master
    output logic        m_awvalid,
    input  wire         m_awready,
    output logic [31:0] m_awaddr,
    output logic [7:0]  m_awlen,
    output logic [2:0]  m_awsize,
    output logic [1:0]  m_awburst,

    output logic        m_wvalid,
    input  wire         m_wready,
    output logic [DATA_W-1:0]   m_wdata,
    output logic [DATA_W/8-1:0] m_wstrb,
    output logic        m_wlast,

    input  wire         m_bvalid,
    output logic        m_bready,
    input  wire [1:0]   m_bresp,

    // AXI4 read master(BLIT 源像素)
    output logic        m_arvalid,
    input  wire         m_arready,
    output logic [31:0] m_araddr,
    output logic [7:0]  m_arlen,
    output logic [2:0]  m_arsize,
    output logic [1:0]  m_arburst,

    input  wire         m_rvalid,
    output logic        m_rready,
    input  wire [DATA_W-1:0] m_rdata,
    input  wire [1:0]   m_rresp,
    input  wire         m_rlast
);

    logic        regs_wr_en;
    logic [15:0] regs_wr_off;
    logic [31:0] regs_wr_val;
    logic        regs_wr_ok;
    logic [3:0]  regs_wr_err;

    logic [15:0] fb_width;
    logic [15:0] fb_height;
    logic [15:0] fb_stride;
    logic [7:0]  fb_format;
    logic [15:0] scissor_x, scissor_y, scissor_w, scissor_h;
    logic [1:0]  blend_mode;
    logic [31:0] colkey;
    logic        colkey_en;
    logic [31:0] tex_base;
    logic [7:0]  tex_format;
    logic        tex_filter;

    logic        rop_wr_valid;
    logic        rop_wr_ready;
    logic        rop_line_wr_valid;
    logic        rop_line_wr_ready;
    logic [26:0] rop_line_wr_line;
    logic [7:0][31:0] rop_line_wr_data;
    logic [7:0][3:0]  rop_line_wr_strb;
    logic [31:0] rop_wr_addr;
    logic [31:0] rop_wr_data;
    logic [3:0]  rop_wr_strb;
    logic        rop_flush;
    logic        rop_flush_done;
    logic        rop_err;
    logic        rop_busy;
    logic [31:2] rop_rd_addr;
    logic        rop_rd_hit;
    logic [31:0] rop_rd_data;
    logic [3:0]  rop_rd_be;

    logic        fetch_req;
    logic        fetch_invalidate;
    logic [31:0] fetch_addr;
    logic        fetch_ready;
    logic        fetch_rsp_valid, fetch_rsp_ready;
    logic [31:0] fetch_rsp_data;
    logic        fetch_hit;
    logic [31:0] fetch_hit_data;
    logic [7:0][31:0] fetch_line_data;
    logic        fetch_err;
    logic        fetch_busy;

    gfx2d_regs u_regs (
        .clk        (clk),
        .rst        (rst),
        .wr_en      (regs_wr_en),
        .wr_off     (regs_wr_off),
        .wr_val     (regs_wr_val),
        .wr_ok      (regs_wr_ok),
        .wr_err     (regs_wr_err),
        .fb_width   (fb_width),
        .fb_height  (fb_height),
        .fb_stride  (fb_stride),
        .fb_format  (fb_format),
        .scissor_x  (scissor_x),
        .scissor_y  (scissor_y),
        .scissor_w  (scissor_w),
        .scissor_h  (scissor_h),
        .blend_mode (blend_mode),
        .colkey     (colkey),
        .colkey_en  (colkey_en),
        .tex_base   (tex_base),
        .tex_format (tex_format),
        .tex_filter (tex_filter)
    );

    gfx2d_cmd #(.HAS_DRAW(HAS_DRAW)) u_cmd (
        .clk         (clk),
        .rst         (rst),
        .cmd_valid   (cmd_valid),
        .cmd_ready   (cmd_ready),
        .cmd_opcode  (cmd_opcode),
        .cmd_len     (cmd_len),
        .cmd_wvalid  (cmd_wvalid),
        .cmd_wdata   (cmd_wdata),
        .cmd_wlast   (cmd_wlast),
        .status      (status),
        .error       (error),
        .err_clr     (err_clr),
        .regs_wr_en  (regs_wr_en),
        .regs_wr_off (regs_wr_off),
        .regs_wr_val (regs_wr_val),
        .regs_wr_ok  (regs_wr_ok),
        .regs_wr_err (regs_wr_err),
        .fb_width    (fb_width),
        .fb_height   (fb_height),
        .fb_stride   (fb_stride),
        .fb_format   (fb_format),
        .fb_base     (fb_base),
        .scissor_x   (scissor_x),
        .scissor_y   (scissor_y),
        .scissor_w   (scissor_w),
        .scissor_h   (scissor_h),
        .blend_mode  (blend_mode),
        .rop_wr_valid (rop_wr_valid),
        .rop_wr_addr  (rop_wr_addr),
        .rop_wr_data  (rop_wr_data),
        .rop_wr_strb  (rop_wr_strb),
        .rop_wr_ready (rop_wr_ready),
        .line_wr_valid (rop_line_wr_valid),
        .line_wr_ready (rop_line_wr_ready),
        .line_wr_line  (rop_line_wr_line),
        .line_wr_data  (rop_line_wr_data),
        .line_wr_strb  (rop_line_wr_strb),
        .rop_flush    (rop_flush),
        .rop_flush_done (rop_flush_done),
        .rop_err      (rop_err),
        .mem_busy     (rop_busy || fetch_busy),
        .rop_rd_addr  (rop_rd_addr),
        .rop_rd_hit   (rop_rd_hit),
        .rop_rd_data  (rop_rd_data),
        .rop_rd_be    (rop_rd_be),
        .fetch_req    (fetch_req),
        .fetch_invalidate (fetch_invalidate),
        .fetch_addr   (fetch_addr),
        .fetch_ready  (fetch_ready),
        .fetch_rsp_valid (fetch_rsp_valid),
        .fetch_rsp_ready (fetch_rsp_ready),
        .fetch_rsp_data  (fetch_rsp_data),
        .fetch_hit    (fetch_hit),
        .fetch_hit_data (fetch_hit_data),
        .fetch_line_data (fetch_line_data),
        .fetch_err    (fetch_err)
    );

    gfx2d_fetch #(
        .LINES  (4),
        .DATA_W (DATA_W)
    ) u_fetch (
        .clk         (clk),
        .rst         (rst),
        .req_valid   (fetch_req),
        .invalidate  (fetch_invalidate),
        .req_ready   (fetch_ready),
        .req_addr    (fetch_addr[31:2]),
        .rsp_valid   (fetch_rsp_valid),
        .rsp_ready   (fetch_rsp_ready),
        .rsp_data    (fetch_rsp_data),
        .rsp_hit     (fetch_hit),
        .rsp_hit_data (fetch_hit_data),
        .rsp_line_data (fetch_line_data),
        .rsp_err     (fetch_err),
        .busy        (fetch_busy),
        .m_arvalid   (m_arvalid),
        .m_arready   (m_arready),
        .m_araddr    (m_araddr),
        .m_arlen     (m_arlen),
        .m_arsize    (m_arsize),
        .m_arburst   (m_arburst),
        .m_rvalid    (m_rvalid),
        .m_rready    (m_rready),
        .m_rdata     (m_rdata),
        .m_rresp     (m_rresp),
        .m_rlast     (m_rlast)
    );

    gfx2d_rop #(.DATA_W(DATA_W)) u_rop (
        .clk           (clk),
        .rst           (rst),
        .wr_valid      (rop_wr_valid),
        .wr_ready      (rop_wr_ready),
        .wr_addr       (rop_wr_addr[31:2]),
        .wr_data       (rop_wr_data),
        .wr_strb       (rop_wr_strb),
        .line_wr_valid (rop_line_wr_valid),
        .line_wr_ready (rop_line_wr_ready),
        .line_wr_line  (rop_line_wr_line),
        .line_wr_data  (rop_line_wr_data),
        .line_wr_strb  (rop_line_wr_strb),
        .rd_addr       (rop_rd_addr),
        .rd_hit        (rop_rd_hit),
        .rd_data       (rop_rd_data),
        .rd_be         (rop_rd_be),
        .flush_req     (rop_flush),
        .err_clr       (err_clr),
        .flush_done    (rop_flush_done),
        .busy          (rop_busy),
        .wr_err        (rop_err),
        .max_used      (rop_max_used),
        .outstanding_dbg(rop_outstanding),
        .m_awvalid     (m_awvalid),
        .m_awready     (m_awready),
        .m_awaddr      (m_awaddr),
        .m_awlen       (m_awlen),
        .m_awsize      (m_awsize),
        .m_awburst     (m_awburst),
        .m_wvalid      (m_wvalid),
        .m_wready      (m_wready),
        .m_wdata       (m_wdata),
        .m_wstrb       (m_wstrb),
        .m_wlast       (m_wlast),
        .m_bvalid      (m_bvalid),
        .m_bready      (m_bready),
        .m_bresp       (m_bresp)
    );

    // 未使用的只写寄存器字段: 保留在寄存器组里, 供 BLIT/DRAW v2 使用。
    logic unused_regs;
    logic unused_rop_addr;
    assign unused_rop_addr = ^rop_wr_addr[1:0] ^ ^fetch_addr[1:0];
    assign unused_regs = (^colkey) ^ colkey_en ^ (^tex_base) ^
                         (^tex_format) ^ tex_filter ^ unused_rop_addr;

endmodule

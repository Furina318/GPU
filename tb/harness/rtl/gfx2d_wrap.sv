`include "defines.vh"

// ============================================================================
//  gfx2d_wrap —— gfx2d + 仿真用 AXI RAM 的最小 DUT 顶层
//  命令、host 旁路、AXI 反压/错误注入与每条命令的传输统计。
// ============================================================================

module gfx2d_wrap #(
    parameter int RAM_WORDS = 1 << 14,
    parameter int DATA_W    = 32
) (
    input  wire        clk,
    input  wire        rst,

    input  wire        cmd_valid,
    output wire        cmd_ready,
    input  wire [7:0]  cmd_opcode,
    input  wire [15:0] cmd_len,
    input  wire        cmd_wvalid,
    input  wire [31:0] cmd_wdata,
    input  wire        cmd_wlast,

    input  wire [31:0] fb_base,
    output wire [2:0]  status,
    output wire [3:0]  error,
    input  wire        err_clr,
    output wire [3:0]  rop_max_used,
    output wire [1:0]  rop_outstanding,

    input  wire        hold_aw,        // 测试用: 压住 AW 以观察 ROP 驻留
    input  wire        hold_b,         // 测试用: 压住 B 以观察 outstanding 写
    input  wire        inject_r_err,   // 测试用: 读响应错误
    input  wire        inject_b_err,   // 测试用: 写响应错误
    output logic [31:0] stat_read_bytes,
    output logic [31:0] stat_write_bytes,
    output logic [31:0] stat_rop_stalls,
    output wire [31:0] stat_aw_cnt,
    output wire [31:0] stat_ar_cnt,
    input  wire        host_we,
    input  wire [31:0] host_addr,
    input  wire [31:0] host_wdata,
    output wire [31:0] host_rdata
);

    wire        m_awvalid;
    wire        m_awready;
    wire        ram_awready;
    wire        ram_arready;
    wire [31:0] m_awaddr;
    wire [7:0]  m_awlen;
    wire [2:0]  m_awsize;
    wire [1:0]  m_awburst;

    wire        m_wvalid;
    wire        m_wready;
    wire [DATA_W-1:0]   m_wdata;
    wire [DATA_W/8-1:0] m_wstrb;
    wire        m_wlast;

    wire        m_bvalid;
    wire        m_bready;
    wire [1:0]  ram_bresp;
    wire [1:0]  m_bresp;

    wire        m_arvalid;
    wire        m_arready;
    wire [31:0] m_araddr;
    wire [7:0]  m_arlen;
    wire [2:0]  m_arsize;
    wire [1:0]  m_arburst;

    wire        m_rvalid;
    wire        m_rready;
    wire [DATA_W-1:0] m_rdata;
    wire [1:0]  ram_rresp;
    wire [1:0]  m_rresp;
    wire        m_rlast;

    gfx2d #(.DATA_W(DATA_W)) u_gfx2d (
        .clk        (clk),
        .rst        (rst),
        .cmd_valid  (cmd_valid),
        .cmd_ready  (cmd_ready),
        .cmd_opcode (cmd_opcode),
        .cmd_len    (cmd_len),
        .cmd_wvalid (cmd_wvalid),
        .cmd_wdata  (cmd_wdata),
        .cmd_wlast  (cmd_wlast),
        .status     (status),
        .error      (error),
        .err_clr    (err_clr),
        .fb_base    (fb_base),
        .rop_max_used (rop_max_used),
        .rop_outstanding (rop_outstanding),
        .m_awvalid  (m_awvalid),
        .m_awready  (m_awready),
        .m_awaddr   (m_awaddr),
        .m_awlen    (m_awlen),
        .m_awsize   (m_awsize),
        .m_awburst  (m_awburst),
        .m_wvalid   (m_wvalid),
        .m_wready   (m_wready),
        .m_wdata    (m_wdata),
        .m_wstrb    (m_wstrb),
        .m_wlast    (m_wlast),
        .m_bvalid   (hold_b ? 1'b0 : m_bvalid),
        .m_bready   (m_bready),
        .m_bresp    (m_bresp),
        .m_arvalid  (m_arvalid),
        .m_arready  (m_arready),
        .m_araddr   (m_araddr),
        .m_arlen    (m_arlen),
        .m_arsize   (m_arsize),
        .m_arburst  (m_arburst),
        .m_rvalid   (m_rvalid),
        .m_rready   (m_rready),
        .m_rdata    (m_rdata),
        .m_rresp    (m_rresp),
        .m_rlast    (m_rlast)
    );

    assign m_awready = hold_aw ? 1'b0 : ram_awready;
    assign m_arready = ram_arready;
    assign m_bresp   = inject_b_err ? 2'b10 : ram_bresp;
    assign m_rresp   = inject_r_err ? 2'b10 : ram_rresp;


    axi_ram_model #(
        .DATA_W     (DATA_W),
        .DEPTH_WORDS (RAM_WORDS)
    ) u_ram (
        .clk        (clk),
        .rst        (rst),
        .m_arvalid  (m_arvalid  ),
        .m_arready  (ram_arready),
        .m_araddr   (m_araddr   ),
        .m_arlen    (m_arlen    ),
        .m_rvalid   (m_rvalid   ),
        .m_rdata    (m_rdata    ),
        .m_rresp    (ram_rresp  ),
        .m_rlast    (m_rlast    ),
        .m_rready   (m_rready   ),
        .m_awvalid  (m_awvalid && !hold_aw),
        .m_awready  (ram_awready),
        .m_awaddr   (m_awaddr),
        .m_awlen    (m_awlen),
        .m_wvalid   (m_wvalid),
        .m_wready   (m_wready),
        .m_wdata    (m_wdata),
        .m_wstrb    (m_wstrb),
        .m_wlast    (m_wlast),
        .m_bvalid   (m_bvalid),
        .m_bresp    (ram_bresp),
        .m_bready   (hold_b ? 1'b0 : m_bready),
        .stat_ar_cnt (stat_ar_cnt),
        .stat_aw_cnt (stat_aw_cnt),
        .host_we    (host_we),
        .host_addr  (host_addr),
        .host_wdata (host_wdata),
        .host_rdata (host_rdata)
    );

    // Per-command counters. Byte totals count only handshakes and enabled
    // lanes. A full 32 B line with zero strobes contributes no write bytes.
    always_ff @(posedge clk) begin
        if (rst || (cmd_valid && cmd_ready)) begin
            stat_read_bytes  <= 0;
            stat_write_bytes <= 0;
            stat_rop_stalls  <= 0;
        end else begin
            if (m_rvalid && m_rready) stat_read_bytes <= stat_read_bytes + DATA_W/8;
            if (m_wvalid && m_wready) stat_write_bytes <= stat_write_bytes + $countones(m_wstrb);
            if ((u_gfx2d.rop_wr_valid && !u_gfx2d.rop_wr_ready) ||
                (u_gfx2d.rop_line_wr_valid && !u_gfx2d.rop_line_wr_ready))
                stat_rop_stalls <= stat_rop_stalls + 1;
        end
    end

    logic unused_axi;
    assign unused_axi = &{1'b0, m_awsize, m_awburst, m_arsize, m_arburst, host_addr[1:0]};
endmodule

// Standalone PL peripheral. All AXI interfaces share clk and active-high rst.
// The CPU, interconnect, memory controller and board address map are external.
module tiny_gpu (
    input wire clk, rst,
    output wire irq, fabric_rst,
    // 4 KiB local register offsets. The interconnect decodes the CPU base.
    input wire s_axi_awvalid, s_axi_wvalid, s_axi_bready, s_axi_arvalid, s_axi_rready,
    output wire s_axi_awready, s_axi_wready, s_axi_bvalid, s_axi_arready, s_axi_rvalid,
    input wire [11:0] s_axi_awaddr, s_axi_araddr,
    input wire [31:0] s_axi_wdata,
    input wire [3:0] s_axi_wstrb,
    output wire [31:0] s_axi_rdata,
    output wire [1:0] s_axi_bresp, s_axi_rresp,

    output wire m_axi_a_arvalid, m_axi_a_rready, m_axi_a_awvalid,
    output wire m_axi_a_wvalid, m_axi_a_wlast, m_axi_a_bready,
    input wire m_axi_a_arready, m_axi_a_rvalid, m_axi_a_rlast,
    input wire m_axi_a_awready, m_axi_a_wready, m_axi_a_bvalid,
    output wire [31:0] m_axi_a_araddr, m_axi_a_awaddr,
    output wire [7:0] m_axi_a_arlen, m_axi_a_awlen,
    output wire [2:0] m_axi_a_arsize, m_axi_a_awsize,
    output wire [1:0] m_axi_a_arburst, m_axi_a_awburst,
    output wire [31:0] m_axi_a_wdata,
    output wire [3:0] m_axi_a_wstrb,
    input wire [31:0] m_axi_a_rdata,
    input wire [1:0] m_axi_a_rresp, m_axi_a_bresp,

    output wire m_axi_b_arvalid, m_axi_b_rready, m_axi_b_awvalid,
    output wire m_axi_b_wvalid, m_axi_b_wlast, m_axi_b_bready,
    input wire m_axi_b_arready, m_axi_b_rvalid, m_axi_b_rlast,
    input wire m_axi_b_awready, m_axi_b_wready, m_axi_b_bvalid,
    output wire [31:0] m_axi_b_araddr, m_axi_b_awaddr,
    output wire [7:0] m_axi_b_arlen, m_axi_b_awlen,
    output wire [2:0] m_axi_b_arsize, m_axi_b_awsize,
    output wire [1:0] m_axi_b_arburst, m_axi_b_awburst,
    output wire [63:0] m_axi_b_wdata,
    output wire [7:0] m_axi_b_wstrb,
    input wire [63:0] m_axi_b_rdata,
    input wire [1:0] m_axi_b_rresp, m_axi_b_bresp
);
    /* verilator lint_off PINCONNECTEMPTY */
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
    logic [3:0]  cp_sm0_error;
    logic [31:0] cp_sm0_fault_pc;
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
    wire _unused_cp = &{1'b0, cp_launch_valid[1], cp_sm_err_clr[1],
                        cp_sram_load_en[1], cp_sram_load_last[1]};
    assign cp_sm_done[1] = 0;
    assign cp_sram_load_done[1] = 0;
    assign cp_sram_err_ovf[1] = 0;
    assign fabric_rst = rst || reset_engines;
    cp #(.SINGLE_SM(1'b1), .HAS_DRAW(1'b0)) u_cp (
        .reset_engines(reset_engines), .clk(clk), .rst(rst),

        .s_awvalid(s_axi_awvalid), .s_awready(s_axi_awready),
        .s_awaddr({20'b0, s_axi_awaddr}), .s_wvalid(s_axi_wvalid), .s_wready(s_axi_wready),
        .s_wdata(s_axi_wdata), .s_wstrb(s_axi_wstrb), .s_bvalid(s_axi_bvalid),
        .s_bready(s_axi_bready), .s_bresp(s_axi_bresp), .s_arvalid(s_axi_arvalid),
        .s_arready(s_axi_arready), .s_araddr({20'b0, s_axi_araddr}),
        .s_rvalid(s_axi_rvalid), .s_rready(s_axi_rready), .s_rdata(s_axi_rdata),
        .s_rresp(s_axi_rresp), .irq(irq),

        .mem_rd_req(cp_mem_rd_req), .mem_rd_addr(cp_mem_rd_addr),
        .mem_rd_line(cp_mem_rd_line), .mem_rd_ack(cp_mem_rd_ack),
        .mem_rd_vld(cp_mem_rd_vld), .mem_rd_word(cp_mem_rd_word),
        .mem_rd_last(cp_mem_rd_last), .mem_rd_err(cp_mem_rd_err),
        .mem_wr_req(cp_mem_wr_req), .mem_wr_addr(cp_mem_wr_addr),
        .mem_wr_data(cp_mem_wr_data), .mem_wr_strb(cp_mem_wr_strb),
        .mem_wr_ack(cp_mem_wr_ack), .mem_wr_rsp(cp_mem_wr_rsp), .mem_wr_err(cp_mem_wr_err),

        .sm_launch_valid(cp_launch_valid), .sm_launch_pc(cp_launch_pc),
        .sm_launch_warps(cp_launch_warps), .sm_launch_flags(cp_launch_flags),
        .sm_done(cp_sm_done), .sm0_error(cp_sm0_error), .sm1_error(4'b0),
        .sm0_fault_pc(cp_sm0_fault_pc), .sm1_fault_pc(32'b0), .sm_err_clr(cp_sm_err_clr),
        .cc_hit(), .cc_miss(), .cc_pref(), .cc_pref_hit(), .cc_pub_cnt(), .cc_inval_cnt(),
        .cc_stream(),

        .sram_load_en(cp_sram_load_en), .sram_load_bank(cp_sram_load_bank),
        .sm_fetch_bank(cp_sm_fetch_bank), .sram_load_addr(cp_sram_load_addr),
        .sram_load_data(cp_sram_load_data), .sram_load_last(cp_sram_load_last),
        .sram_load_done(cp_sram_load_done), .sram_err_ovf(cp_sram_err_ovf),

        .eng_valid(cp_eng_valid), .eng_engine(cp_eng_engine), .eng_opcode(cp_eng_opcode),
        .eng_len(cp_eng_len), .eng_wvalid(cp_eng_wvalid), .eng_wdata(cp_eng_wdata),
        .eng_wlast(cp_eng_wlast),

        .eng_ready(cp_eng_ready), .gemm_status(gemm_status), .gemm_error(gemm_error),
        .twod_status(cp_twod_status), .twod_error(cp_twod_error),
        .eng_err_clr(cp_eng_err_clr), .fb_base_o(cp_fb_base)
    );

    wire sm_grd_valid, sm_grd_ready, sm_grsp_valid, sm_grsp_err;
    wire sm_gwr_valid, sm_gwr_ready, sm_gwr_err, sm_flush_req, sm_flush_done;
    wire [26:0] sm_grd_line, sm_gwr_line, sm_grsp_line;
    wire [7:0] sm_grd_wen, sm_gwr_wen;
    wire [7:0][31:0] sm_grsp_data, sm_gwr_data;

    tiny_core u_core (
        .err_clr(cp_sm_err_clr[0]), .clk(clk), .rst(fabric_rst),
        .launch(cp_launch_valid[0]), .launch_pc(cp_launch_pc),
        .launch_warps(cp_launch_warps), .launch_flags(cp_launch_flags), .warp_base(3'd0),
        .sram_load_en(cp_sram_load_en[0]), .sram_load_bank(cp_sram_load_bank),
        .fetch_bank(cp_sm_fetch_bank), .sram_load_addr(cp_sram_load_addr),
        .sram_load_data(cp_sram_load_data), .sram_load_last(cp_sram_load_last[0]),
        .sram_load_done(cp_sram_load_done[0]), .sram_load_ovf(cp_sram_err_ovf[0]),
        .sm_done(cp_sm_done[0]), .sm_error(cp_sm0_error), .sm_fault_pc(cp_sm0_fault_pc),
        .gmem_rd_valid(sm_grd_valid), .gmem_rd_ready(sm_grd_ready),
        .gmem_rd_line(sm_grd_line), .gmem_rd_wen(sm_grd_wen),
        .gmem_rsp_valid(sm_grsp_valid), .gmem_rsp_line(sm_grsp_line),
        .gmem_rsp_data(sm_grsp_data), .gmem_rsp_err(sm_grsp_err),
        .gmem_wr_valid(sm_gwr_valid), .gmem_wr_ready(sm_gwr_ready),
        .gmem_wr_line(sm_gwr_line), .gmem_wr_wen(sm_gwr_wen), .gmem_wr_wdata(sm_gwr_data),
        .gmem_wr_err(sm_gwr_err), .flush_req(sm_flush_req), .flush_done(sm_flush_done),
        .mem_busy()
    );

    // A: CP, single SM, 32-bit GEMM. B: 2D and wide GEMM reads.
    logic [2:0]        a_arvalid, a_arready, a_rvalid, a_rready, a_rlast;
    logic [2:0]        a_awvalid, a_awready, a_wvalid, a_wready, a_wlast;
    logic [2:0]        a_bvalid, a_bready;
    logic [2:0][31:0]  a_araddr, a_awaddr, a_rdata, a_wdata;
    logic [2:0][7:0]   a_arlen, a_awlen;
    logic [2:0][2:0]   a_arsize, a_awsize;
    logic [2:0][1:0]   a_arburst, a_awburst, a_rresp, a_bresp;
    logic [2:0][3:0]   a_wstrb;

    wire d_arvalid, d_arready, d_rvalid, d_rready;
    wire [31:0] d_araddr;
    wire [7:0] d_arlen;
    wire [2:0] d_arsize;
    wire [1:0] d_arburst;
    // CP 适配器 → 主 0
    cp_mem_adapter u_cp_ad (
        .clk(clk), .rst(fabric_rst), .rd_req(cp_mem_rd_req), .rd_addr(cp_mem_rd_addr),
        .rd_line(cp_mem_rd_line), .rd_ack(cp_mem_rd_ack), .rd_vld(cp_mem_rd_vld),
        .rd_word(cp_mem_rd_word), .rd_last(cp_mem_rd_last), .rd_err(cp_mem_rd_err),
        .wr_req(cp_mem_wr_req), .wr_addr(cp_mem_wr_addr), .wr_data(cp_mem_wr_data),
        .wr_strb(cp_mem_wr_strb), .wr_ack(cp_mem_wr_ack), .wr_rsp(cp_mem_wr_rsp),
        .wr_err(cp_mem_wr_err), .m_arvalid(a_arvalid[0]), .m_arready(a_arready[0]),
        .m_araddr(a_araddr[0]), .m_arlen(a_arlen[0]), .m_arsize(a_arsize[0]),
        .m_arburst(a_arburst[0]), .m_rvalid(a_rvalid[0]), .m_rready(a_rready[0]),
        .m_rdata(a_rdata[0]), .m_rresp(a_rresp[0]), .m_rlast(a_rlast[0]),
        .m_awvalid(a_awvalid[0]), .m_awready(a_awready[0]), .m_awaddr(a_awaddr[0]),
        .m_awlen(a_awlen[0]), .m_awsize(a_awsize[0]), .m_awburst(a_awburst[0]),
        .m_wvalid(a_wvalid[0]), .m_wready(a_wready[0]), .m_wdata(a_wdata[0]),
        .m_wstrb(a_wstrb[0]), .m_wlast(a_wlast[0]), .m_bvalid(a_bvalid[0]),
        .m_bready(a_bready[0]), .m_bresp(a_bresp[0])
    );

    // SM 全局通路 → 主 1
    global_mem #(.GATHER_PARTIAL(1'b1), .MULTI_READ(1'b1)) u_gm0 (
        .clk(clk), .rst(fabric_rst), .rd_valid(sm_grd_valid), .rd_ready(sm_grd_ready),
        .rd_line(sm_grd_line), .rd_wen(sm_grd_wen), .rsp_valid(sm_grsp_valid),
        .rsp_line(sm_grsp_line), .rsp_data(sm_grsp_data), .rsp_err(sm_grsp_err),
        .wr_valid(sm_gwr_valid), .wr_ready(sm_gwr_ready), .wr_line(sm_gwr_line),
        .wr_wen(sm_gwr_wen), .wr_wdata(sm_gwr_data), .flush_req(sm_flush_req),
        .flush_done(sm_flush_done), .busy(), .wr_err(sm_gwr_err), .m_arvalid(a_arvalid[1]),
        .m_arready(a_arready[1]), .m_araddr(a_araddr[1]), .m_arlen(a_arlen[1]),
        .m_arsize(a_arsize[1]), .m_arburst(a_arburst[1]), .m_arid(), .m_rvalid(a_rvalid[1]),
        .m_rready(a_rready[1]), .m_rdata(a_rdata[1]), .m_rresp(a_rresp[1]),
        .m_rlast(a_rlast[1]), .m_rid(4'd0), .m_awvalid(a_awvalid[1]),
        .m_awready(a_awready[1]), .m_awaddr(a_awaddr[1]), .m_awlen(a_awlen[1]),
        .m_awsize(a_awsize[1]), .m_awburst(a_awburst[1]), .m_awid(), .m_wvalid(a_wvalid[1]),
        .m_wready(a_wready[1]), .m_wdata(a_wdata[1]), .m_wstrb(a_wstrb[1]),
        .m_wlast(a_wlast[1]), .m_bvalid(a_bvalid[1]), .m_bready(a_bready[1]),
        .m_bresp(a_bresp[1]), .m_bid(4'd0)
    );

    // 头和 payload 共用同一个选择信号，仅将目标引擎的 ready 返回给 CP。
    wire select_gemm = cp_eng_engine == cp_pkg::ENG_GEMM;
    wire select_2d = cp_eng_engine == cp_pkg::ENG_2D;
    assign cp_eng_ready = (select_2d && twod_ready) || (select_gemm && gemm_ready);

    // GEMM 按行突发读取，逐字写回，A 口仲裁器锁定响应归属。
    assign a_awlen[2] = 0;
    assign a_arsize[2] = 3'd2;
    assign a_awsize[2] = 3'd2;
    assign a_arburst[2] = 2'b01;
    assign a_awburst[2] = 2'b01;
    assign a_wstrb[2] = 4'hf;
    assign a_wlast[2] = 1'b1;
    // Aligned transposed weights use 8 B beats on the B read channel. All
    // other GEMM reads and every C write remain on the 32-bit A port.
    wire g_arvalid, g_arwide, g_rready;
    wire [31:0] g_araddr;
    wire [7:0] g_arlen;
    wire v_arvalid = g_arvalid && g_arwide;
    wire v_arready, v_rvalid;
    wire v_rready = g_rready && g_arwide;
    assign a_arvalid[2] = g_arvalid && !g_arwide;
    assign a_araddr[2] = g_araddr;
    assign a_arlen[2] = g_arlen;
    assign a_rready[2] = g_rready && !g_arwide;
    gemm_engine u_gemm (
        .clk(clk), .rst(fabric_rst),
        .cmd_valid(cp_eng_valid && select_gemm), .cmd_ready(gemm_ready),
        .cmd_wvalid(cp_eng_wvalid && select_gemm),
        .cmd_wdata(cp_eng_wdata), .cmd_wlast(cp_eng_wlast),
        .err_clr(cp_eng_err_clr[1]), .status(gemm_status), .error(gemm_error),
        .m_arvalid(g_arvalid), .m_arready(g_arwide ? v_arready : a_arready[2]),
        .m_araddr(g_araddr), .m_arlen(g_arlen), .m_arwide(g_arwide),
        .m_rvalid(g_arwide ? v_rvalid : a_rvalid[2]), .m_rready(g_rready),
        .m_rdata(g_arwide ? m_axi_b_rdata : {32'b0,a_rdata[2]}),
        .m_rresp(g_arwide ? m_axi_b_rresp : a_rresp[2]), .m_rlast(g_arwide ? m_axi_b_rlast : a_rlast[2]),
        .m_awvalid(a_awvalid[2]), .m_awready(a_awready[2]), .m_awaddr(a_awaddr[2]),
        .m_wvalid(a_wvalid[2]), .m_wready(a_wready[2]), .m_wdata(a_wdata[2]),
        .m_bvalid(a_bvalid[2]), .m_bready(a_bready[2]), .m_bresp(a_bresp[2])
    );

    wire a_av, a_ar;
    wire [31:0] a_addr;
    wire [7:0] a_len;
    wire [2:0] a_size;
    wire [1:0] a_burst;
    tiny_aw_buffer aw_a (
        .clk, .rst(fabric_rst), .valid(a_av), .ready(a_ar),
        .payload({a_addr, a_len, a_size, a_burst}),
        .awvalid(m_axi_a_awvalid), .awready(m_axi_a_awready),
        .aw({m_axi_a_awaddr, m_axi_a_awlen, m_axi_a_awsize, m_axi_a_awburst})
    );

    wire b_av, b_ar;
    wire [31:0] b_addr;
    wire [7:0] b_len;
    wire [2:0] b_size;
    wire [1:0] b_burst;
    tiny_aw_buffer aw_b (
        .clk, .rst(fabric_rst), .valid(b_av), .ready(b_ar),
        .payload({b_addr, b_len, b_size, b_burst}),
        .awvalid(m_axi_b_awvalid), .awready(m_axi_b_awready),
        .aw({m_axi_b_awaddr, m_axi_b_awlen, m_axi_b_awsize, m_axi_b_awburst})
    );
`ifdef TINY_FULL_2D
    gfx2d #(.DATA_W(64), .HAS_DRAW(1'b0)) u_gfx2d (
`else
    tiny_rect u_gfx2d (
`endif
        .clk(clk), .rst(fabric_rst), .cmd_valid(cp_eng_valid && select_2d),
        .cmd_ready(twod_ready), .cmd_opcode(cp_eng_opcode), .cmd_len(cp_eng_len),
        .cmd_wvalid(cp_eng_wvalid && select_2d), .cmd_wdata(cp_eng_wdata),
        .cmd_wlast(cp_eng_wlast), .status(cp_twod_status), .error(cp_twod_error[3:0]),
        .err_clr(cp_eng_err_clr[0]), .fb_base(cp_fb_base),
        .rop_max_used(), .rop_outstanding(), .m_awvalid(b_av), .m_awready(b_ar),
        .m_awaddr(b_addr), .m_awlen(b_len), .m_awsize(b_size), .m_awburst(b_burst),
        .m_wvalid(m_axi_b_wvalid), .m_wready(m_axi_b_wready), .m_wdata(m_axi_b_wdata),
        .m_wstrb(m_axi_b_wstrb), .m_wlast(m_axi_b_wlast), .m_bvalid(m_axi_b_bvalid),
        .m_bready(m_axi_b_bready), .m_bresp(m_axi_b_bresp), .m_arvalid(d_arvalid),
        .m_arready(d_arready), .m_araddr(d_araddr), .m_arlen(d_arlen), .m_arsize(d_arsize),
        .m_arburst(d_arburst), .m_rvalid(d_rvalid), .m_rready(d_rready),
        .m_rdata(m_axi_b_rdata), .m_rresp(m_axi_b_rresp), .m_rlast(m_axi_b_rlast)
    );

    assign cp_twod_error[7:4] = 4'h0;

    axi_arb #(.MULTI_READ(1'b1), .NUM_M(3), .ADDR_W(32), .DATA_W(32), .ID_W(4), .LEN_W(8)) u_arb (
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
        .m_arvalid(m_axi_a_arvalid), .m_arready(m_axi_a_arready), .m_araddr(m_axi_a_araddr),
        .m_arlen(m_axi_a_arlen), .m_arsize(m_axi_a_arsize), .m_arburst(m_axi_a_arburst), .m_arid(),
        .m_rvalid(m_axi_a_rvalid), .m_rready(m_axi_a_rready), .m_rdata(m_axi_a_rdata),
        .m_rresp(m_axi_a_rresp), .m_rlast(m_axi_a_rlast),
        .m_awvalid(a_av), .m_awready(a_ar), .m_awaddr(a_addr[31:0]),
        .m_awlen(a_len), .m_awsize(a_size), .m_awburst(a_burst), .m_awid(),
        .m_wvalid(m_axi_a_wvalid), .m_wready(m_axi_a_wready), .m_wdata(m_axi_a_wdata),
        .m_wstrb(m_axi_a_wstrb), .m_wlast(m_axi_a_wlast),
        .m_bvalid(m_axi_a_bvalid), .m_bready(m_axi_a_bready), .m_bresp(m_axi_a_bresp)
    );


    /* verilator lint_on PINCONNECTEMPTY */

    // Hold the selected master across AR backpressure, then through RLAST.
    logic busy, locked, owner, held;
    wire choose_gemv = locked ? held : v_arvalid && (!d_arvalid || !owner);
    assign m_axi_b_arvalid = !busy && (v_arvalid || d_arvalid);
    assign m_axi_b_arlen = choose_gemv ? g_arlen : d_arlen;
    assign m_axi_b_araddr = choose_gemv ? g_araddr : d_araddr;
    assign m_axi_b_arsize = choose_gemv ? 3'd3 : d_arsize;
    assign m_axi_b_arburst = choose_gemv ? 2'b01 : d_arburst;
    assign m_axi_b_rready = busy && (owner ? v_rready : d_rready);
    assign d_arready = !busy && !choose_gemv && m_axi_b_arready;
    assign v_arready = !busy && choose_gemv && m_axi_b_arready;
    assign d_rvalid = busy && m_axi_b_rvalid && !owner;
    assign v_rvalid = busy && m_axi_b_rvalid && owner;
    always_ff @(posedge clk) begin
        if (fabric_rst) begin
            owner <= 0;
            busy <= 0;
            locked <= 0;
        end else if (m_axi_b_arvalid) begin
            held <= choose_gemv;
            locked <= !m_axi_b_arready;
            if (m_axi_b_arready) begin
                owner <= choose_gemv;
                busy <= 1;
            end
        end else if (m_axi_b_rvalid && m_axi_b_rready && m_axi_b_rlast)
            busy <= 0;
    end
endmodule

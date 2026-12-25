`include "defines.vh"
// Simulation-only dual-port AXI RAM: port A 32-bit (CP/SM/GEMM), port B 64-bit (2D).
// Both ports share one 64-bit word array; writes are merged in one always_ff.
/* verilator lint_off UNUSEDSIGNAL */
module axi_ram_dual #(
    parameter int DEPTH_WORDS = 1 << 18,   // 64-bit words
    parameter     INIT_FILE   = ""
) (
    input  wire clk,
    input  wire rst,

    // port A: 32-bit
    input  wire         a_arvalid,
    output wire         a_arready,
    input  wire [31:0]  a_araddr,
    input  wire [7:0]   a_arlen,
    output wire         a_rvalid,
    output wire [31:0]  a_rdata,
    output wire [1:0]   a_rresp,
    output wire         a_rlast,
    input  wire         a_rready,
    input  wire         a_awvalid,
    output wire         a_awready,
    input  wire [31:0]  a_awaddr,
    input  wire [7:0]   a_awlen,
    input  wire         a_wvalid,
    output wire         a_wready,
    input  wire [31:0]  a_wdata,
    input  wire [3:0]   a_wstrb,
    input  wire         a_wlast,
    output wire         a_bvalid,
    output wire [1:0]   a_bresp,
    input  wire         a_bready,

    // port B: 64-bit
    input  wire         b_arvalid,
    output wire         b_arready,
    input  wire [31:0]  b_araddr,
    input  wire [7:0]   b_arlen,
    output wire         b_rvalid,
    output wire [63:0]  b_rdata,
    output wire [1:0]   b_rresp,
    output wire         b_rlast,
    input  wire         b_rready,
    input  wire         b_awvalid,
    output wire         b_awready,
    input  wire [31:0]  b_awaddr,
    input  wire [7:0]   b_awlen,
    input  wire         b_wvalid,
    output wire         b_wready,
    input  wire [63:0]  b_wdata,
    input  wire [7:0]   b_wstrb,
    input  wire         b_wlast,
    output wire         b_bvalid,
    output wire [1:0]   b_bresp,
    input  wire         b_bready,

    output logic [31:0] stat_a_ar_cnt,
    output logic [31:0] stat_a_aw_cnt,
    output logic [31:0] stat_b_ar_cnt,
    output logic [31:0] stat_b_aw_cnt,
    input  wire         host_we,
    input  wire [31:0]  host_addr,
    input  wire [31:0]  host_wdata,
    output wire [31:0]  host_rdata
);

    logic [63:0] mem [0:DEPTH_WORDS-1];
    integer mi;
    initial begin
        for (mi = 0; mi < DEPTH_WORDS; mi = mi + 1) mem[mi] = '0;
        if (INIT_FILE != "") $readmemh(INIT_FILE, mem);
    end

    localparam int IDX_W  = $clog2(DEPTH_WORDS);
    localparam int WORD_W = 3;

    assign a_arready = !a_rd_act;
    assign a_awready = !a_wr_act && (!a_b_pend || a_bready);
    assign a_wready  = a_wr_act;
    assign b_arready = !b_rd_act;
    assign b_awready = !b_wr_act && (!b_b_pend || b_bready);
    assign b_wready  = b_wr_act;

    // ---------------- A read ----------------
    logic        a_rd_act;
    logic [31:0] a_rd_addr;
    logic [7:0]  a_rd_len, a_rd_beat;
    wire  [31:0] a_rd_byte = a_rd_addr + {22'd0, a_rd_beat, 2'b00};
    wire  [IDX_W-1:0] a_rd_idx = a_rd_byte[IDX_W+WORD_W-1:WORD_W];
    wire         a_rd_half = a_rd_byte[2];
    assign a_rvalid = a_rd_act;
    assign a_rdata  = a_rd_half ? mem[a_rd_idx][63:32] : mem[a_rd_idx][31:0];
    // Out-of-range A accesses return DECERR instead of wrapping into low RAM.
    assign a_rresp = (a_rd_byte >> WORD_W) >= DEPTH_WORDS ? 2'b11 : 2'b00;
    assign a_rlast  = (a_rd_beat == a_rd_len);

    always_ff @(posedge clk) begin
        if (rst) begin
            a_rd_act <= 1'b0; a_rd_addr <= '0; a_rd_len <= '0; a_rd_beat <= '0;
            stat_a_ar_cnt <= '0;
        end else if (!a_rd_act) begin
            if (a_arvalid) begin
                a_rd_act <= 1'b1; a_rd_addr <= a_araddr;
                a_rd_len <= a_arlen; a_rd_beat <= '0;
                stat_a_ar_cnt <= stat_a_ar_cnt + 32'd1;
            end
        end else if (a_rready) begin
            if (a_rd_beat == a_rd_len) a_rd_act <= 1'b0;
            else a_rd_beat <= a_rd_beat + 8'd1;
        end
    end

    // ---------------- B read ----------------
    logic        b_rd_act;
    logic [31:0] b_rd_addr;
    logic [7:0]  b_rd_len, b_rd_beat;
    wire  [IDX_W-1:0] b_rd_idx = b_rd_addr[IDX_W+WORD_W-1:WORD_W] + IDX_W'(b_rd_beat);
    assign b_rvalid = b_rd_act;
    assign b_rdata  = mem[b_rd_idx];
    // Detect an out-of-range beat before truncating to the physical RAM index.
    wire [31:0] b_rd_word = (b_rd_addr >> WORD_W) + {24'd0,b_rd_beat};
    assign b_rresp  = b_rd_word >= DEPTH_WORDS ? 2'b11 : 2'b00;
    assign b_rlast  = (b_rd_beat == b_rd_len);

    always_ff @(posedge clk) begin
        if (rst) begin
            b_rd_act <= 1'b0; b_rd_addr <= '0; b_rd_len <= '0; b_rd_beat <= '0;
            stat_b_ar_cnt <= '0;
        end else if (!b_rd_act) begin
            if (b_arvalid) begin
                b_rd_act <= 1'b1; b_rd_addr <= b_araddr;
                b_rd_len <= b_arlen; b_rd_beat <= '0;
                stat_b_ar_cnt <= stat_b_ar_cnt + 32'd1;
            end
        end else if (b_rready) begin
            if (b_rd_beat == b_rd_len) b_rd_act <= 1'b0;
            else b_rd_beat <= b_rd_beat + 8'd1;
        end
    end

    // ---------------- write state ----------------
    logic        a_wr_act, b_wr_act;
    logic [31:0] a_wr_addr, b_wr_addr;
    logic [7:0]  a_wr_len, a_wr_beat, b_wr_len, b_wr_beat;
    logic        a_b_pend, b_b_pend;
    integer bi, ai;
    wire  [31:0] a_wr_byte = a_wr_addr + {22'd0, a_wr_beat, 2'b00};
    wire  [IDX_W-1:0] a_wr_idx = a_wr_byte[IDX_W+WORD_W-1:WORD_W];
    wire         a_wr_half = a_wr_byte[2];
    wire  [IDX_W-1:0] b_wr_idx = b_wr_addr[IDX_W+WORD_W-1:WORD_W] + IDX_W'(b_wr_beat);

    logic a_wr_error;
    wire a_wr_oob = (a_wr_byte >> WORD_W) >= DEPTH_WORDS;
    assign a_bvalid = a_b_pend;
    assign a_bresp = a_wr_error ? 2'b11 : 2'b00;
    assign b_bvalid = b_b_pend; assign b_bresp = 2'b00;

    always_ff @(posedge clk) begin
        if (rst) begin
            a_wr_error <= 0;
            a_wr_act <= 0; a_wr_addr <= '0; a_wr_len <= '0; a_wr_beat <= '0;
            a_b_pend <= 0; b_wr_act <= 0; b_wr_addr <= '0; b_wr_len <= '0;
            b_wr_beat <= 0; b_b_pend <= 0;
            stat_a_aw_cnt <= 0; stat_b_aw_cnt <= 0;
        end else begin
            if (!a_wr_act) begin
                if (a_awvalid && a_awready) begin
                    a_wr_error <= 0;
                    a_wr_act <= 1'b1; a_wr_addr <= a_awaddr;
                    a_wr_len <= a_awlen; a_wr_beat <= '0;
                    stat_a_aw_cnt <= stat_a_aw_cnt + 32'd1;
                end
            end else if (a_wvalid) begin
                if (a_wr_oob) a_wr_error <= 1;
                for (ai = 0; ai < 4; ai = ai + 1)
                    if (a_wstrb[ai] && !a_wr_oob)
                        mem[a_wr_idx][a_wr_half*32 + 8*ai +: 8] <= a_wdata[8*ai +: 8];
                if (a_wlast || (a_wr_beat == a_wr_len)) begin
                    a_wr_act <= 1'b0; a_b_pend <= 1'b1;
                end else a_wr_beat <= a_wr_beat + 8'd1;
            end
            if (!b_wr_act) begin
                if (b_awvalid && b_awready) begin
                    b_wr_act <= 1'b1; b_wr_addr <= b_awaddr;
                    b_wr_len <= b_awlen; b_wr_beat <= '0;
                    stat_b_aw_cnt <= stat_b_aw_cnt + 32'd1;
                end
            end else if (b_wvalid) begin
                for (bi = 0; bi < 8; bi = bi + 1)
                    if (b_wstrb[bi])
                        mem[b_wr_idx][8*bi +: 8] <= b_wdata[8*bi +: 8];
                if (b_wlast || (b_wr_beat == b_wr_len)) begin
                    b_wr_act <= 1'b0; b_b_pend <= 1'b1;
                end else b_wr_beat <= b_wr_beat + 8'd1;
            end
            if (a_b_pend && a_bready) a_b_pend <= 1'b0;
            if (b_b_pend && b_bready) b_b_pend <= 1'b0;
            if (host_we) begin
                if (host_addr[2]) mem[host_addr[IDX_W+WORD_W-1:WORD_W]][63:32] <= host_wdata;
                else              mem[host_addr[IDX_W+WORD_W-1:WORD_W]][31:0]  <= host_wdata;
            end
        end
    end

    assign host_rdata = host_addr[2]
                      ? mem[host_addr[IDX_W+WORD_W-1:WORD_W]][63:32]
                      : mem[host_addr[IDX_W+WORD_W-1:WORD_W]][31:0];
endmodule
/* verilator lint_on UNUSEDSIGNAL */

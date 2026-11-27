// ============================================================================
//  axi_width_up —— 32-bit AXI4 主口 -> 64-bit AXI4 从口
//
//  只支持本仓库需要的子集：INCR、32-bit 侧 4B 对齐、每笔 1..256 个 32-bit word。
//  64-bit 侧按 8B 对齐拆成 ceil((offset + words) / 2) 拍。
//  读：64-bit R 拆成 32-bit R，8 项 FIFO 解耦。
//  写：两个 32-bit W 合成 64-bit W，不足的高半 wstrb=0。
// ============================================================================
module axi_width_up #(
    parameter int ADDR_W = 32,
    parameter int LEN_W  = 8
) (
    input  wire clk,
    input  wire rst,

    // ---- 32-bit slave（CP/SM） ----
    input  wire                 s_arvalid,
    output logic                s_arready,
    input  wire [ADDR_W-1:0]    s_araddr,
    input  wire [LEN_W-1:0]     s_arlen,
    input  wire [2:0]           s_arsize,
    input  wire [1:0]           s_arburst,
    output logic                s_rvalid,
    input  wire                 s_rready,
    output logic [31:0]         s_rdata,
    output logic [1:0]          s_rresp,
    output logic                s_rlast,

    input  wire                 s_awvalid,
    output logic                s_awready,
    input  wire [ADDR_W-1:0]    s_awaddr,
    input  wire [LEN_W-1:0]     s_awlen,
    input  wire [2:0]           s_awsize,
    input  wire [1:0]           s_awburst,
    input  wire                 s_wvalid,
    output logic                s_wready,
    input  wire [31:0]          s_wdata,
    input  wire [3:0]           s_wstrb,
    input  wire                 s_wlast,
    output logic                s_bvalid,
    input  wire                 s_bready,
    output logic [1:0]          s_bresp,

    // ---- 64-bit master（到 axi_arb） ----
    output logic                m_arvalid,
    input  wire                 m_arready,
    output logic [ADDR_W-1:0]   m_araddr,
    output logic [LEN_W-1:0]    m_arlen,
    output logic [2:0]          m_arsize,
    output logic [1:0]          m_arburst,
    input  wire                 m_rvalid,
    output logic                m_rready,
    input  wire [63:0]          m_rdata,
    input  wire [1:0]           m_rresp,
    input  wire                 m_rlast,

    output logic                m_awvalid,
    input  wire                 m_awready,
    output logic [ADDR_W-1:0]   m_awaddr,
    output logic [LEN_W-1:0]    m_awlen,
    output logic [2:0]          m_awsize,
    output logic [1:0]          m_awburst,
    output logic                m_wvalid,
    input  wire                 m_wready,
    output logic [63:0]         m_wdata,
    output logic [7:0]          m_wstrb,
    output logic                m_wlast,
    input  wire                 m_bvalid,
    output logic                m_bready,
    input  wire [1:0]           m_bresp
);

    // ------------------------------------------------------------------
    // 读通道
    // ------------------------------------------------------------------
    typedef enum logic [1:0] { R_IDLE, R_AR, R_BEAT } rstate_t;
    rstate_t rstate;

    logic [ADDR_W-1:0] r_base;
    logic [8:0]        r_n;      // 32-bit word 数 - 1
    logic              r_off;    // 首 word 在 64-bit 的哪一半
    logic [8:0]        r_recv;   // 已压入 FIFO 的 32-bit word 数
    logic [8:0]        r_out;    // 已输出 32-bit word 数
    logic [8:0]        r_abs;    // 当前 64-bit beat 的首 half 序号
    logic [8:0]        r_cnt;
    logic [31:0]       r_fifo [0:7];
    logic [2:0]        r_rd, r_wr;
    logic              r_last;
    logic [1:0]        r_resp;

    wire r_pop = s_rvalid && s_rready;
    wire r_room = (r_cnt <= 9'd6);
    wire r_low_push  = (r_recv <= r_n) && (r_abs >= {8'h0, r_off});
    wire r_high_push = ((r_recv + (r_low_push ? 9'd1 : 9'd0)) <= r_n) &&
                       ((r_abs + 9'd1) >= {8'h0, r_off});
    wire [1:0] r_push_cnt = (rstate == R_BEAT && m_rvalid && r_room) ?
                            ({1'b0, r_low_push} + {1'b0, r_high_push}) : 2'd0;

    always_comb begin
        s_arready = (rstate == R_IDLE);
        m_arvalid = (rstate == R_AR);
        m_araddr  = r_base;
        m_arlen   = LEN_W'(((r_off + r_n + 9'd2) >> 1) - 9'd1);
        m_arsize  = 3'b011;
        m_arburst = 2'b01;
        m_rready  = (rstate == R_BEAT) && r_room;
    end

    always_ff @(posedge clk) begin : r_ch
        if (rst) begin
            rstate <= R_IDLE;
            r_base <= '0;
            r_n    <= '0;
            r_off  <= 1'b0;
            r_recv <= '0;
            r_out  <= '0;
            r_abs  <= '0;
            r_cnt  <= '0;
            r_rd   <= '0;
            r_wr   <= '0;
            r_last <= 1'b0;
            r_resp <= 2'b00;
        end else begin
            case (rstate)
                R_IDLE: begin
                    if (s_arvalid) begin
                        r_base <= {s_araddr[ADDR_W-1:3], 3'b000};
                        r_n    <= {1'b0, s_arlen};
                        r_off  <= s_araddr[2];
                        r_recv <= '0;
                        r_out  <= '0;
                        r_abs  <= '0;
                        r_cnt  <= '0;
                        r_rd   <= '0;
                        r_wr   <= '0;
                        r_last <= 1'b0;
                        rstate <= R_AR;
                    end
                end
                R_AR: begin
                    if (m_arready) rstate <= R_BEAT;
                end
                R_BEAT: begin
                    if (m_rvalid && r_room) begin
                        if (m_rresp != 2'b00) r_resp <= m_rresp;
                        // 第一个 beat 可能从高半开始；之后每个 beat 两个 half。
                        if (r_low_push) begin
                            r_fifo[r_wr] <= m_rdata[31:0];
                            r_wr   <= r_wr + 3'd1;
                        end
                        if (r_high_push) begin
                            r_fifo[r_wr + (r_low_push ? 3'd1 : 3'd0)] <= m_rdata[63:32];
                            r_wr   <= r_wr + (r_low_push ? 3'd2 : 3'd1);
                        end
                        if (r_low_push || r_high_push) begin
                            r_recv <= r_recv + (r_low_push && r_high_push ? 9'd2 : 9'd1);
                        end
                        r_abs <= r_abs + 9'd2;
                        if (m_rlast) begin
                            r_last <= 1'b1;
                            rstate <= R_BEAT;
                        end
                    end
                    if (r_last && (r_out == r_n) && r_pop) begin
                        rstate <= R_IDLE;
                    end
                end
                default: rstate <= R_IDLE;
            endcase

            r_cnt <= r_cnt + {7'd0, r_push_cnt} - {8'd0, r_pop};
            if (r_pop) begin
                r_rd  <= r_rd + 3'd1;
                r_out <= r_out + 9'd1;
            end
        end
    end

    assign s_rvalid = (r_cnt != 0);
    assign s_rdata  = r_fifo[r_rd];
    assign s_rresp  = r_resp;
    assign s_rlast  = s_rvalid && r_last && (r_out == r_n);

    logic _unused;
    assign _unused = &{1'b0, s_arsize, s_arburst, s_awsize, s_awburst,
                       s_wlast, s_araddr[1:0], s_awaddr[1:0]};

    // ------------------------------------------------------------------
    // 写通道
    // ------------------------------------------------------------------
    typedef enum logic [1:0] { W_IDLE, W_AW, W_W, W_B } wstate_t;
    wstate_t wstate;

    logic [ADDR_W-1:0] w_base;
    logic [8:0]        w_n;
    logic              w_off;
    logic [8:0]        w_idx;
    logic [63:0]       w_pair;
    logic [7:0]        w_strb;
    logic              w_pair_vld;
    logic              w_last_pair;

    wire w_accept = s_wvalid && s_wready;
    wire w_pop    = m_wvalid && m_wready;
    wire w_pos    = w_off ^ w_idx[0];

    always_comb begin
        s_awready = (wstate == W_IDLE);
        m_awvalid = (wstate == W_AW);
        m_awaddr  = w_base;
        m_awlen   = LEN_W'(((w_off + w_n + 9'd2) >> 1) - 9'd1);
        m_awsize  = 3'b011;
        m_awburst = 2'b01;
        s_wready  = (wstate == W_W) && !w_pair_vld;
        m_wvalid  = (wstate == W_W) && w_pair_vld;
        m_wdata   = w_pair;
        m_wstrb   = w_strb;
        m_wlast   = w_last_pair;
        m_bready  = (wstate == W_B) && s_bready;
        s_bvalid  = (wstate == W_B) && m_bvalid;
        s_bresp   = m_bresp;
    end

    always_ff @(posedge clk) begin : w_ch
        if (rst) begin
            wstate      <= W_IDLE;
            w_base      <= '0;
            w_n         <= '0;
            w_off       <= 1'b0;
            w_idx       <= '0;
            w_pair      <= '0;
            w_strb      <= '0;
            w_pair_vld  <= 1'b0;
            w_last_pair <= 1'b0;
        end else begin
            case (wstate)
                W_IDLE: begin
                    if (s_awvalid) begin
                        w_base <= {s_awaddr[ADDR_W-1:3], 3'b000};
                        w_n    <= {1'b0, s_awlen};
                        w_off  <= s_awaddr[2];
                        w_idx  <= '0;
                        w_pair <= '0;
                        w_strb <= '0;
                        w_pair_vld  <= 1'b0;
                        w_last_pair <= 1'b0;
                        wstate <= W_AW;
                    end
                end
                W_AW: begin
                    if (m_awready) wstate <= W_W;
                end
                W_W: begin
                    if (w_accept) begin
                        if (w_pos == 1'b0) begin
                            w_pair[31:0]  <= s_wdata;
                            w_strb[3:0]   <= s_wstrb;
                            w_strb[7:4]   <= 4'b0;
                        end else begin
                            w_pair[63:32] <= s_wdata;
                            w_strb[7:4]   <= s_wstrb;
                        end
                        if (w_off && (w_idx == 9'd0)) begin
                            // 首个 word 落在高半时，低半 strobe 必须为 0。
                            w_strb[3:0] <= 4'b0;
                        end
                        w_idx <= w_idx + 9'd1;
                        if ((w_pos == 1'b1) || (w_idx == w_n)) begin
                            w_pair_vld  <= 1'b1;
                            w_last_pair <= (w_idx == w_n);
                        end
                    end
                    if (w_pop) begin
                        w_pair_vld  <= 1'b0;
                        w_last_pair <= 1'b0;
                        w_pair      <= '0;
                        w_strb      <= '0;
                        if (w_last_pair) wstate <= W_B;
                    end
                end
                W_B: begin
                    if (m_bvalid && s_bready) wstate <= W_IDLE;
                end
                default: wstate <= W_IDLE;
            endcase
        end
    end

endmodule

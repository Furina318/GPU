`include "defines.vh"

// ============================================================================
//  axi_arb —— 多主 → 1 个 AXI4 主口的仲裁器
//
//  主:CP 的 DMA、2 个 SM 的访存和矩阵引擎。
//  读(AR/R)与写(AW/W/B)两个通道各自独立仲裁, 互不阻塞。
//   · 响应按"当前在飞的主"路由(burst 级仲裁下不需要 id 查表);
//   · CP(索引 0)最高优先:命令级流量(取指 / LOAD_KERNEL)不能被 SM 的流式
//     读写饿死;其余主之间从上次被服务者之后轮转。
// ============================================================================

module axi_arb #(
    parameter int NUM_M  = 3,               // 独立配置含 CP / SM0 / SM1，SoC 设为 4 接入 GEMM
    parameter int ADDR_W = 32,
    parameter int DATA_W = 32,
    parameter int ID_W   = 4,
    parameter int LEN_W  = 8,
    parameter bit MULTI_READ = 1'b0
) (
    input  wire                 clk,
    input  wire                 rst,
    // ---------------- 从端口(各主) ----------------
    input  wire [NUM_M-1:0]              s_arvalid,
    output logic [NUM_M-1:0]             s_arready,
    input  wire [NUM_M-1:0][ADDR_W-1:0]  s_araddr,
    input  wire [NUM_M-1:0][LEN_W-1:0]   s_arlen,
    input  wire [NUM_M-1:0][2:0]         s_arsize,
    input  wire [NUM_M-1:0][1:0]         s_arburst,
    output logic [NUM_M-1:0]             s_rvalid,
    input  wire [NUM_M-1:0]              s_rready,
    output logic [NUM_M-1:0][DATA_W-1:0] s_rdata,
    output logic [NUM_M-1:0][1:0]        s_rresp,
    output logic [NUM_M-1:0]             s_rlast,

    input  wire [NUM_M-1:0]              s_awvalid,
    output logic [NUM_M-1:0]             s_awready,
    input  wire [NUM_M-1:0][ADDR_W-1:0]  s_awaddr,
    input  wire [NUM_M-1:0][LEN_W-1:0]   s_awlen,
    input  wire [NUM_M-1:0][2:0]         s_awsize,
    input  wire [NUM_M-1:0][1:0]         s_awburst,
    input  wire [NUM_M-1:0]              s_wvalid,
    output logic [NUM_M-1:0]             s_wready,
    input  wire [NUM_M-1:0][DATA_W-1:0]  s_wdata,
    input  wire [NUM_M-1:0][DATA_W/8-1:0] s_wstrb,
    input  wire [NUM_M-1:0]              s_wlast,
    output logic [NUM_M-1:0]             s_bvalid,
    input  wire [NUM_M-1:0]              s_bready,
    output logic [NUM_M-1:0][1:0]        s_bresp,

    // ---------------- 主端口(到 DDR) ----------------
    output logic                m_arvalid,
    input  wire                 m_arready,
    output logic [ADDR_W-1:0]   m_araddr,
    output logic [LEN_W-1:0]    m_arlen,
    output logic [2:0]          m_arsize,
    output logic [1:0]          m_arburst,
    output logic [ID_W-1:0]     m_arid,
    input  wire                 m_rvalid,
    output logic                m_rready,
    input  wire [DATA_W-1:0]    m_rdata,
    input  wire [1:0]           m_rresp,
    input  wire                 m_rlast,

    output logic                m_awvalid,
    input  wire                 m_awready,
    output logic [ADDR_W-1:0]   m_awaddr,
    output logic [LEN_W-1:0]    m_awlen,
    output logic [2:0]          m_awsize,
    output logic [1:0]          m_awburst,
    output logic [ID_W-1:0]     m_awid,
    output logic                m_wvalid,
    input  wire                 m_wready,
    output logic [DATA_W-1:0]   m_wdata,
    output logic [DATA_W/8-1:0] m_wstrb,
    output logic                m_wlast,
    input  wire                 m_bvalid,
    output logic                m_bready,
    input  wire [1:0]           m_bresp
);

    localparam int MW = (NUM_M > 1) ? $clog2(NUM_M) : 1;

    // ------------------------------------------------------------------
    //  读通道
    // ------------------------------------------------------------------
    logic          r_busy;      // AR 已发出, 正在收 R
    logic [MW-1:0] r_sel;       // 在飞/将授予的主
    logic [MW-1:0] r_nxt;       // 组合选出的候选主

    logic          r_locked, w_locked; // 地址首次展示后到握手前保留授予

    // Tiny has one external AXI ID. Remember each accepted owner through
    // RLAST, independently of the next (possibly backpressured) AR grant.
    logic [2:0] r_count;
    logic [1:0] r_head, r_tail;
    logic [MW-1:0] owners [4];
    wire [MW-1:0] r_owner = MULTI_READ ? owners[r_head] : r_sel;
    wire r_space = MULTI_READ ? r_count < 4 : !r_busy;
    wire r_push = m_arvalid && m_arready;
    wire r_pop = m_rvalid && m_rready && m_rlast;
    assign r_busy = |r_count;

    // CP 优先, 其余轮转(从上次被服务的 r_sel 之后开始)
    always_comb begin : r_pick
        integer k;
        logic [MW-1:0] idx;
        logic   found;
        r_nxt = '0;
        found = 1'b0;
        if (r_locked) begin
            r_nxt = r_sel;
            found = 1'b1;
        end else if (s_arvalid[0]) begin
            r_nxt = '0;
            found = 1'b1;
        end
        for (k = 0; k < NUM_M; k = k + 1) begin
            idx = MW'((int'(r_sel) + 1 + k) % NUM_M);
            if (!found && s_arvalid[idx]) begin
                r_nxt = idx;
                found = 1'b1;
            end
        end
    end

    assign m_arvalid = r_space && s_arvalid[r_nxt];
    assign m_araddr  = s_araddr[r_nxt];
    assign m_arlen   = s_arlen[r_nxt];
    assign m_arsize  = s_arsize[r_nxt];
    assign m_arburst = s_arburst[r_nxt];
    assign m_arid    = MULTI_READ ? '0 : ID_W'(r_nxt);

    always_comb begin : r_ready
        integer i;
        for (i = 0; i < NUM_M; i = i + 1)
            s_arready[i] = r_space && (i[MW-1:0] == r_nxt) && m_arready;
    end

    always_comb begin : r_out
        integer i;
        for (i = 0; i < NUM_M; i = i + 1) begin
            s_rvalid[i] = r_busy && (i[MW-1:0] == r_owner) && m_rvalid;
            s_rdata[i]  = m_rdata;
            s_rresp[i]  = m_rresp;
            s_rlast[i]  = m_rlast;
        end
    end
    assign m_rready = r_busy && s_rready[r_owner];

    // ------------------------------------------------------------------
    //  写通道
    // ------------------------------------------------------------------
    logic          w_busy;      // AW 已发出
    logic          w_aw_done;   // AW 已握手, 正在发 W
    logic          w_b_pend;    // 最后一拍 W 已发, 等 B
    logic [MW-1:0] w_sel;
    logic [MW-1:0] w_nxt;

    always_comb begin : w_pick
        integer k;
        logic [MW-1:0] idx;
        logic   found;
        w_nxt = '0;
        found = 1'b0;
        if (w_locked) begin
            w_nxt = w_sel;
            found = 1'b1;
        end else if (s_awvalid[0]) begin
            w_nxt = '0;
            found = 1'b1;
        end
        for (k = 0; k < NUM_M; k = k + 1) begin
            idx = MW'((int'(w_sel) + 1 + k) % NUM_M);
            if (!found && s_awvalid[idx]) begin
                w_nxt = idx;
                found = 1'b1;
            end
        end
    end

    assign m_awvalid = !w_busy && s_awvalid[w_nxt];
    assign m_awaddr  = s_awaddr[w_nxt];
    assign m_awlen   = s_awlen[w_nxt];
    assign m_awsize  = s_awsize[w_nxt];
    assign m_awburst = s_awburst[w_nxt];
    assign m_awid    = ID_W'(w_nxt);

    assign m_wvalid = w_busy && w_aw_done && !w_b_pend && s_wvalid[w_sel];
    assign m_wdata  = s_wdata[w_sel];
    assign m_wstrb  = s_wstrb[w_sel];
    assign m_wlast  = s_wlast[w_sel];
    assign m_bready = w_busy && w_b_pend && s_bready[w_sel];

    always_comb begin : w_ready
        integer i;
        for (i = 0; i < NUM_M; i = i + 1) begin
            s_awready[i] = (!w_busy) && (i[MW-1:0] == w_nxt) && m_awready;
            s_wready[i]  = w_busy && w_aw_done && !w_b_pend &&
                           (i[MW-1:0] == w_sel) && m_wready;
        end
    end

    always_comb begin : w_out
        integer i;
        for (i = 0; i < NUM_M; i = i + 1) begin
            s_bvalid[i] = w_busy && w_b_pend && (i[MW-1:0] == w_sel) && m_bvalid;
            s_bresp[i]  = m_bresp;
        end
    end

    // ------------------------------------------------------------------
    //  时序
    // ------------------------------------------------------------------
    always_ff @(posedge clk) begin
        if (rst) begin
            r_count <= 0;
            r_head <= 0;
            r_tail <= 0;
            r_sel     <= '0;
            r_locked  <= 1'b0;
            w_busy    <= 1'b0;
            w_aw_done <= 1'b0;
            w_b_pend  <= 1'b0;
            w_sel     <= '0;
            w_locked  <= 1'b0;
        end else begin
            // ---- 读 ----
            r_locked <= m_arvalid && !m_arready;
            if (m_arvalid) r_sel <= r_nxt;
            r_count <= r_count + 3'(r_push) - 3'(r_pop);
            if (r_push) begin
                owners[r_tail] <= r_nxt;
                r_tail <= r_tail + 1'b1;
            end
            if (r_pop) r_head <= r_head + 1'b1;

            // ---- 写 ----
            w_locked <= m_awvalid && !m_awready;
            if (!w_busy) begin
                if (m_awvalid) w_sel <= w_nxt;
                if (m_awvalid && m_awready) begin
                    w_busy    <= 1'b1;
                    w_aw_done <= 1'b1;
                    w_b_pend  <= 1'b0;
                end
            end else begin
                if (w_aw_done && !w_b_pend && m_wvalid && m_wready && m_wlast) begin
                    w_aw_done <= 1'b0;
                    w_b_pend  <= 1'b1;
                end
                if (w_b_pend && m_bvalid && m_bready) begin
                    w_b_pend <= 1'b0;
                    w_busy   <= 1'b0;
                    w_aw_done <= 1'b0;
                end
            end
        end
    end

    // 上游按 AXI 约定保持 VALID 和载荷, 锁定主设备即可保持整个地址通道。
`ifndef SYNTHESIS
`ifndef __ICARUS__
    assert property (@(posedge clk) disable iff (rst)
        m_arvalid && !m_arready |=> m_arvalid &&
        $stable({m_araddr, m_arid, m_arlen, m_arsize, m_arburst}));
    assert property (@(posedge clk) disable iff (rst)
        m_awvalid && !m_awready |=> m_awvalid &&
        $stable({m_awaddr, m_awid, m_awlen, m_awsize, m_awburst}));
`endif
`endif
endmodule

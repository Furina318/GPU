module tiny_global_mem (
    input  wire                    clk,
    input  wire                    rst,

    // ---- SM 侧: 行读 ----
    input  wire                    rd_valid,
    output logic                   rd_ready,       // 上一拍末接受
    input  wire [26:0]             rd_line,
    input  wire [7:0]              rd_wen,
    output logic                   rsp_valid,
    output logic [26:0]            rsp_line,
    output logic [7:0][31:0]       rsp_data,
    output logic                   rsp_err,

    // ---- SM 侧: 行写(单行缓冲) ----
    input  wire                    wr_valid,
    output logic                   wr_ready,
    input  wire [26:0]             wr_line,
    input  wire [7:0]              wr_wen,
    input  wire [7:0][31:0]        wr_wdata,

    // ---- 冲刷(bar.sync / exit) ----
    input  wire                    flush_req,
    output logic                   flush_done,
    output logic                   busy,
    output logic                   wr_err,         // 脉冲: 本次 AXI 写收到错误响应

    // ---- AXI4 主口 ----
    output logic                   m_arvalid,
    input  wire                    m_arready,
    output logic [31:0]            m_araddr,
    output logic [7:0]             m_arlen,
    output logic [2:0]             m_arsize,
    output logic [1:0]             m_arburst,
    output logic [3:0]             m_arid,

    input  wire                    m_rvalid,
    output logic                   m_rready,
    input  wire [31:0]             m_rdata,
    input  wire [1:0]              m_rresp,
    input  wire                    m_rlast,
    /* verilator lint_off UNUSEDSIGNAL */
    // 单主口, id 未参与路由(多主时由 axi_arb 用 id 分流)
    input  wire [3:0]              m_rid,

    output logic                   m_awvalid,
    input  wire                    m_awready,
    output logic [31:0]            m_awaddr,
    output logic [7:0]             m_awlen,
    output logic [2:0]             m_awsize,
    output logic [1:0]             m_awburst,
    output logic [3:0]             m_awid,

    output logic                   m_wvalid,
    input  wire                    m_wready,
    output logic [31:0]            m_wdata,
    output logic [3:0]             m_wstrb,
    output logic                   m_wlast,

    input  wire                    m_bvalid,
    output logic                   m_bready,
    input  wire [1:0]              m_bresp,
    input  wire [3:0]              m_bid
    /* verilator lint_on UNUSEDSIGNAL */
);

    // One outstanding 32-byte line. Block later loads and flushes until B,
    // so a partially masked store never needs a forwarding CAM.
    typedef enum logic [2:0] {IDLE, AR, READ, REPLY, AW, WRITE, RESP} state_t;
    state_t state;
    logic [2:0] beat;
    logic [7:0] enables;
    wire unused = &{1'b0, rd_wen};
    assign busy = state != IDLE;
    assign wr_ready = !busy;
    assign rd_ready = !busy && !wr_valid;
    assign flush_done = flush_req && !busy && !wr_valid && !rd_valid;
    assign m_arvalid = state == AR;
    assign m_awvalid = state == AW;
    assign m_araddr = {rsp_line, 5'b0};
    assign m_awaddr = m_araddr;
    assign m_arid = 0;
    assign m_awid = 0;
    assign m_arlen = 7;
    assign m_awlen = 7;
    assign m_arsize = 2;
    assign m_awsize = 2;
    assign m_arburst = 1;
    assign m_awburst = 1;
    assign m_rready = state == READ;
    assign m_wvalid = state == WRITE;
    assign m_wlast = beat == 7;
    assign m_wstrb = {4{enables[beat]}};
    assign m_wdata = rsp_data[beat];
    assign m_bready = state == RESP;
    assign wr_err = m_bready && m_bvalid && |m_bresp;
    assign rsp_valid = state == REPLY;

    always_ff @(posedge clk) begin
        if (rst) state <= IDLE;
        else case (state)
            IDLE: begin
                beat <= 0;
                rsp_err <= 0;
                if (wr_valid) begin
                    state <= AW;
                    rsp_line <= wr_line;
                    enables <= wr_wen;
                    rsp_data <= wr_wdata;
                end else if (rd_valid) begin
                    state <= AR;
                    rsp_line <= rd_line;
                end
            end
            AR: if (m_arready) state <= READ;
            READ: if (m_rvalid) begin
                rsp_data[beat] <= m_rdata;
                beat <= beat + 1'b1;
                if (|m_rresp || m_rlast != (beat == 7)) rsp_err <= 1;
                if (m_rlast) state <= REPLY;
            end
            REPLY: state <= IDLE;
            AW: if (m_awready) state <= WRITE;
            WRITE: if (m_wready) begin
                beat <= beat + 1'b1;
                if (m_wlast) state <= RESP;
            end
            RESP: if (m_bvalid) state <= IDLE;
            default: state <= IDLE;
        endcase
    end
endmodule

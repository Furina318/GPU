// ============================================================================
//  gfx2d_fetch —— 2D 引擎的只读 AXI4 取数通路
//
//  BLIT/DRAW 的源像素/顶点读取都走这里。v1 只做 1 outstanding:
//    * 32B 行 cache(默认 4 行), 同一源行的 16 个 RGB565 / 8 个 ARGB
//      像素只发一次 AXI 读;
//    * 请求是任意 4B 对齐字地址, 命中时下一拍返回, 缺失时发 8-beat INCR;
//    * 总线错误随响应返回, 由命令层统一映射到 GFX 错误码。
// ============================================================================

module gfx2d_fetch #(
    parameter int LINES  = 4,
    parameter int DATA_W = 32
) (
    input  wire        clk,
    input  wire        rst,

    // 像素/顶点取数请求
    input  wire        req_valid,
    input  wire        invalidate,
    output logic       req_ready,
    input  wire [31:2]  req_addr,
    output logic       rsp_valid,
    input  wire        rsp_ready,
    output logic [31:0] rsp_data,
    output logic       rsp_hit,
    output logic [31:0] rsp_hit_data,
    output logic [7:0][31:0] rsp_line_data,
    output logic       rsp_err,
    output logic       busy,

    // AXI4 read master(由 axi_arb 补 ID)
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

    localparam int WORDS  = 8;
    localparam int LIDX_W = (LINES > 1) ? $clog2(LINES) : 1;

    typedef enum logic [2:0] {
        S_IDLE,
        S_AR,
        S_READ
    } state_e;

    state_e state;

    logic [26:0]             tag_mem [LINES];
    logic [WORDS-1:0][31:0]  data_mem [LINES];
    logic                    vld [LINES];

    logic [26:0] req_line_q;
    logic [2:0]  req_word_q;
    logic [LIDX_W-1:0] victim;
    wire  [26:0] req_line = req_addr[31:5];
    logic [LIDX_W-1:0] rr;
    logic [2:0]  beat;
    logic        err_q;

    logic        hit;
    logic [LIDX_W-1:0] hit_idx;
    logic        free_found;
    logic [LIDX_W-1:0] free_idx;

    always_comb begin
        hit       = 1'b0;
        hit_idx   = '0;
        free_found = 1'b0;
        free_idx  = '0;
        for (int i = 0; i < LINES; i++) begin
            if (vld[i] && (tag_mem[i] == req_line)) begin
                hit     = 1'b1;
                hit_idx = LIDX_W'(i);
            end
            if (!vld[i]) begin
                free_found = 1'b1;
                free_idx   = LIDX_W'(i);
            end
        end
    end

    // A consumed response frees the slot for the next request on this edge.
    assign req_ready = (state == S_IDLE) && (!rsp_valid || rsp_ready);
    assign busy      = (state != S_IDLE) || rsp_valid;
    // Word bypass is a lookup only. The command issues no request on a
    // bypass hit, so no extra source response can leak into a target read.
    assign rsp_hit   = req_ready && hit;
    assign rsp_hit_data = data_mem[hit_idx][req_addr[4:2]];
    assign rsp_line_data = data_mem[victim];

    assign m_arvalid = (state == S_AR);
    assign m_araddr  = {req_line_q, 5'b0};
    assign m_arlen   = (DATA_W == 64) ? 8'd3 : 8'd7;
    assign m_arsize  = (DATA_W == 64) ? 3'b011 : 3'b010;
    assign m_arburst = 2'b01;
    assign m_rready  = (state == S_READ);

    always_ff @(posedge clk) begin
        if (rst) begin
            state    <= S_IDLE;
            rsp_valid <= 1'b0;
            rsp_data  <= 32'h0;
            rsp_err   <= 1'b0;
            beat      <= 3'd0;
            err_q     <= 1'b0;
            req_line_q <= 27'h0;
            req_word_q <= 3'd0;
            victim     <= '0;
            rr        <= '0;
            for (int i = 0; i < LINES; i++) begin
                vld[i]     <= 1'b0;
                tag_mem[i] <= 27'h0;
                data_mem[i] <= '0;
            end
        end else begin
            if (invalidate) begin
                for (int i = 0; i < LINES; i++) vld[i] <= 1'b0;
            end
            if (rsp_ready) begin
                rsp_valid <= 1'b0;
                rsp_err   <= 1'b0;
            end

            unique case (state)
                S_IDLE: begin
                    if (req_valid && req_ready) begin
                        req_line_q <= req_addr[31:5];
                        req_word_q <= req_addr[4:2];
                        if (hit) begin
                            // Return the entire requested line, including
                            // when the last miss filled a different cache slot.
                            victim <= hit_idx;
                            rsp_data <= data_mem[hit_idx][req_addr[4:2]];
                            rsp_valid <= 1'b1;
                        end else begin
                            if (free_found) victim <= free_idx;
                            else            victim <= rr;
                            beat  <= 3'd0;
                            err_q <= 1'b0;
                            state <= S_AR;
                        end
                    end
                end
                S_AR: begin
                    if (m_arready) state <= S_READ;
                end
                S_READ: begin
                    if (m_rvalid) begin
                        if (DATA_W == 64) begin
                            data_mem[victim][beat * 2]     <= m_rdata[31:0];
                            data_mem[victim][beat * 2 + 1] <= 32'(m_rdata >> 32);
                            if ((beat * 2) == req_word_q)     rsp_data <= m_rdata[31:0];
                            if ((beat * 2 + 1) == req_word_q) rsp_data <= 32'(m_rdata >> 32);
                        end else begin
                            data_mem[victim][beat] <= m_rdata[31:0];
                            if (beat == req_word_q) rsp_data <= m_rdata[31:0];
                        end
                        if (m_rresp != 2'b00) err_q <= 1'b1;
                        if (m_rlast || (beat == ((DATA_W == 64) ? 3'd3 : 3'd7))) begin
                            vld[victim]     <= (m_rresp == 2'b00) && !err_q;
                            tag_mem[victim] <= req_line_q;
                            rr              <= victim + 1'b1;
                            rsp_valid       <= 1'b1;
                            rsp_err         <= err_q || (m_rresp != 2'b00);
                            state           <= S_IDLE;
                        end else begin
                            beat <= beat + 3'd1;
                        end
                    end
                end
                default: state <= S_IDLE;
            endcase
        end
    end

endmodule

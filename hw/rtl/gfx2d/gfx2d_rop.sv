// ============================================================================
//  gfx2d_rop —— 2D 引擎的写合并缓冲(GFX.md §7)
//
//  与 SM 的 wcb 刻意分开:
//    * wcb 只有 32b 字掩码, 每 SM 一份, 嵌在 global_mem 里;
//    * 2D 需要字节 strobe(RGB565 半字)、任意字节地址、命令级 flush，
//      并且要独立成一个 AXI master。
//
//  每个 entry 是一条 32B 行, 按字地址合并; 出口把 8 个 beat 组成一次
//  AXI4 INCR 写(awlen=7), 每拍带 4-bit wstrb, 从而保留未写字节。
// ============================================================================

module gfx2d_rop #(
    parameter int ENTRIES = 8,
    parameter int DATA_W  = 32
) (
    input  wire        clk,
    input  wire        rst,

    // 像素写入
    input  wire        wr_valid,
    output logic       wr_ready,
    input  wire [31:2] wr_addr,
    input  wire [31:0] wr_data,
    input  wire [3:0]  wr_strb,

    // 整行写入: FILL 行快路径一次提交 32B, 免去 8 次字写入.
    input  wire        line_wr_valid,
    output logic       line_wr_ready,
    input  wire [26:0] line_wr_line,
    input  wire [WORDS-1:0][31:0] line_wr_data,
    input  wire [WORDS-1:0][3:0]  line_wr_strb,

    // 目标像素读转发(用于 SRC_OVER/ADD 读目标)
    input  wire [31:2] rd_addr,
    output logic       rd_hit,
    output logic [31:0] rd_data,
    output logic [3:0]  rd_be,

    // 命令级冲刷
    input  wire        flush_req,
    input  wire        err_clr,
    output logic       flush_done,
    output logic       busy,
    output logic       wr_err,
    output logic [1:0] outstanding_dbg,
    output logic [3:0] max_used,     // 调试/验证: 曾经同时驻留的最大行数

    // AXI4 write master(由 axi_arb 补 ID, 这里不驱动 awid)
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
    input  wire [1:0]   m_bresp
);

    localparam int WORDS = 8;
    localparam int EIDX_W = (ENTRIES > 1) ? $clog2(ENTRIES) : 1;

    typedef enum logic [1:0] {
        S_IDLE,
        S_AW,
        S_DATA
    } state_e;

    state_e state;

    logic                  vld [ENTRIES];
    logic [26:0]           line_mem [ENTRIES];
    logic [WORDS-1:0][31:0] data_mem [ENTRIES];
    logic [WORDS-1:0][3:0]  be_mem [ENTRIES];

    logic [26:0]           line_hold;
    logic [WORDS-1:0][31:0] data_hold;
    logic [WORDS-1:0][3:0]  be_hold;
    logic [WORDS-1:0][31:0] data_hold2;
    logic [WORDS-1:0][3:0]  be_hold2;
    logic [3:0]            beat;
    logic [3:0]            beat_max;
    logic [1:0]            outstanding;
    logic                  aw_hs;
    logic                  b_hs;
    logic                  flush_seen;
    logic [EIDX_W-1:0]     hold_idx;
    logic [EIDX_W-1:0]     hold2_idx;
    logic                  pair_mode;

    logic [26:0]           wr_line;
    logic [2:0]            word_idx;
    logic                  line_has_data;
    logic                  line_act;
    logic                  any_wr;
    logic [26:0]           any_line;
    logic                  empty;
    logic [3:0]            used_count;

    assign wr_line  = wr_addr[31:5];
    assign word_idx = wr_addr[4:2];
    assign line_has_data = |line_wr_strb;
    assign line_act      = line_wr_valid && line_has_data;
    assign any_wr        = wr_valid || line_act;
    assign any_line      = line_act ? line_wr_line : wr_line;

    logic [26:0] rd_line;
    logic [2:0]  rd_word;
    assign rd_line = rd_addr[31:5];
    assign rd_word = rd_addr[4:2];

    // 目标读先看 ROP 里尚未写出的行; 命令层再把未覆盖的字节与内存合并。
    always_comb begin
        rd_hit  = 1'b0;
        rd_data = 32'h0;
        rd_be   = 4'h0;
        for (int i = 0; i < ENTRIES; i++) begin
            if (!rd_hit && vld[i] && (line_mem[i] == rd_line)) begin
                rd_hit  = 1'b1;
                rd_data = data_mem[i][rd_word];
                rd_be   = be_mem[i][rd_word];
            end
        end
    end

    // 选出第一个可出队的 entry(组合)。
    logic                  have_out;
    logic [EIDX_W-1:0]     out_idx;
    logic                  hit_found;
    logic [EIDX_W-1:0]     hit_idx;
    logic                  free_found;
    logic [EIDX_W-1:0]     free_idx;
    logic                  any_free;
    logic                  leave_now;
    logic                  pair_found;
    logic [EIDX_W-1:0]     pair_idx;

    always_comb begin
        have_out  = 1'b0;
        out_idx   = '0;
        hit_found = 1'b0;
        hit_idx   = '0;
        free_found = 1'b0;
        free_idx  = '0;
        any_free  = 1'b0;

        // 先选第一个有效 entry, 再算"本拍是否出队"。
        for (int i = 0; i < ENTRIES; i++) begin
            // 出队行不能是本拍正在写的行, 否则 BLIT 的 fetch 气泡会在
            // 一行还没收齐时把它快照出去。
            if (vld[i] && !have_out && (flush_req || (line_mem[i] != any_line))) begin
                have_out = 1'b1;
                out_idx  = EIDX_W'(i);
            end
            if (!vld[i]) any_free = 1'b1;
        end

        // 命令写入期间不主动出队, 避免 BLIT 的 fetch 气泡把同一 32B 行拆成多次 AW;
        // 只有 flush 或 8 项全满且当前写不同行时才推进。
        leave_now = (state == S_IDLE) && have_out &&
                    (outstanding < 2'd2) &&
                    (flush_req || (!any_free &&
                     !(any_wr && (any_line == line_mem[out_idx]))));

        // 64-bit 出口把相邻两条 32B 行合成一次 64B INCR, 减少 AW/B 次数。
        pair_found = 1'b0;
        pair_idx   = '0;
        if (DATA_W == 64) begin
            for (int i = 0; i < ENTRIES; i++) begin
                if (!pair_found && (EIDX_W'(i) != out_idx) && vld[i] &&
                    (line_mem[i] == line_mem[out_idx] + 27'd1) &&
                    (line_mem[out_idx][6:0] != 7'h7F) &&
                    !(any_wr && (any_line == line_mem[i]))) begin
                    pair_found = 1'b1;
                    pair_idx   = EIDX_W'(i);
                end
            end
        end

        for (int i = 0; i < ENTRIES; i++) begin
            // 正在出队的 entry 本拍不能再接写入; 它下一拍就空出来了。
            if (!hit_found && !(leave_now && (out_idx == EIDX_W'(i))) &&
                vld[i] && (line_mem[i] == any_line)) begin
                hit_found = 1'b1;
                hit_idx   = EIDX_W'(i);
            end
            if (!free_found && !vld[i] &&
                !(leave_now && (out_idx == EIDX_W'(i)))) begin
                free_found = 1'b1;
                free_idx   = EIDX_W'(i);
            end
        end
    end

    assign wr_ready = hit_found || free_found;
    assign line_wr_ready = hit_found || free_found ||
                           (line_wr_valid && !line_has_data);

    logic [26:0]           out_line;
    logic [WORDS-1:0][31:0] out_data;
    logic [WORDS-1:0][3:0]  out_be;

    assign out_line  = line_mem[out_idx];
    assign out_data  = data_mem[out_idx];
    assign out_be    = be_mem[out_idx];

    always_comb begin
        empty      = 1'b1;
        used_count = 4'd0;
        for (int i = 0; i < ENTRIES; i++) begin
            if (vld[i]) begin
                empty      = 1'b0;
                used_count = used_count + 4'd1;
            end
        end
    end

    // flush 完成 = 没有 pending entry, 且所有已发 AW 的 B 都返回。
    assign aw_hs = m_awvalid && m_awready;
    assign b_hs  = m_bvalid  && m_bready;
    assign flush_done = flush_req && !flush_seen && empty &&
                        (state == S_IDLE) && (outstanding == 2'd0);
    assign busy       = (state != S_IDLE) || !empty || (outstanding != 2'd0);
    assign outstanding_dbg = outstanding;

    always_ff @(posedge clk) begin
        if (rst) begin
            state      <= S_IDLE;
            beat       <= 4'd0;
            flush_seen <= 1'b0;
            wr_err     <= 1'b0;
            max_used   <= 4'd0;
            hold_idx   <= '0;
            hold2_idx  <= '0;
            pair_mode  <= 1'b0;
            beat_max   <= 4'd0;
            outstanding <= 2'd0;
            line_hold  <= 27'h0;
            data_hold  <= '0;
            be_hold    <= '0;
            data_hold2 <= '0;
            be_hold2   <= '0;
            for (int i = 0; i < ENTRIES; i++) begin
                vld[i]      <= 1'b0;
                line_mem[i] <= 27'h0;
                data_mem[i] <= '0;
                be_mem[i]   <= '0;
            end
        end else begin
            if (err_clr) wr_err <= 1'b0;
            // B 通道独立于 AW/W: 发完 W 即可发下一笔 AW, 只限制在飞事务数。
            unique case ({aw_hs, b_hs})
                2'b10: outstanding <= outstanding + 2'd1;
                2'b01: outstanding <= outstanding - 2'd1;
                default: ;
            endcase
            if (b_hs && (m_bresp != 2'b00)) wr_err <= 1'b1;
            if (used_count > max_used) max_used <= used_count;

            if (!flush_req) flush_seen <= 1'b0;
            else if (flush_done) flush_seen <= 1'b1;

            // 字地址命中: 按字节 strobe 合并到已有行。
            if (any_wr && (hit_found || free_found) &&
                (line_act || (|wr_strb))) begin
                if (hit_found) begin
                    for (int w = 0; w < WORDS; w++) begin
                        if (line_wr_valid || (3'(w) == word_idx)) begin
                            for (int b = 0; b < 4; b++) begin
                                if (line_wr_valid ? line_wr_strb[w][b] : wr_strb[b]) begin
                                    data_mem[hit_idx][w][8*b +: 8] <=
                                        line_wr_valid ? line_wr_data[w][8*b +: 8]
                                                      : wr_data[8*b +: 8];
                                    be_mem[hit_idx][w][b] <= 1'b1;
                                end
                            end
                        end
                    end
                end else if (free_found) begin
                    vld[free_idx]      <= 1'b1;
                    line_mem[free_idx] <= any_line;
                    for (int w = 0; w < WORDS; w++) begin
                        if (line_wr_valid) begin
                            data_mem[free_idx][w] <= line_wr_data[w];
                            be_mem[free_idx][w]   <= line_wr_strb[w];
                        end else begin
                            data_mem[free_idx][w] <= (3'(w) == word_idx) ? wr_data : 32'h0;
                            be_mem[free_idx][w]   <= (3'(w) == word_idx) ? wr_strb : 4'h0;
                        end
                    end
                end
            end

            unique case (state)
                S_IDLE: begin
                    if (leave_now) begin
                        line_hold <= out_line;
                        data_hold <= out_data;
                        be_hold   <= out_be;
                        hold_idx  <= out_idx;
                        pair_mode <= pair_found;
                        if (pair_found) begin
                            data_hold2 <= data_mem[pair_idx];
                            be_hold2   <= be_mem[pair_idx];
                            hold2_idx  <= pair_idx;
                        end
                        beat      <= 4'd0;
                        beat_max  <= (DATA_W == 64) ? (pair_found ? 4'd7 : 4'd3) : 4'd7;
                        state     <= S_AW;
                    end
                end
                S_AW: begin
                    // AW 握手后才释放 entry, 这样 8 行可以真正同时驻留。
                    if (m_awready) begin
                        vld[hold_idx] <= 1'b0;
                        if (pair_mode) vld[hold2_idx] <= 1'b0;
                        state <= S_DATA;
                    end
                end
                S_DATA: begin
                    if (m_wready) begin
                        if (beat == beat_max) state <= S_IDLE;
                        else beat <= beat + 4'd1;
                    end
                end
                default: state <= S_IDLE;
            endcase
        end
    end

    assign m_awvalid = (state == S_AW);
    assign m_awaddr  = {line_hold, 5'b0};
    assign m_awlen   = (DATA_W == 64) ? (pair_mode ? 8'd7 : 8'd3) : 8'd7;
    assign m_awsize  = (DATA_W == 64) ? 3'b011 : 3'b010;
    assign m_awburst = 2'b01;

    assign m_wvalid = (state == S_DATA);
    generate
        if (DATA_W == 64) begin : g_w64
            assign m_wdata = pair_mode && (beat >= 4'd4)
                           ? {data_hold2[(beat - 4'd4) * 2 + 1], data_hold2[(beat - 4'd4) * 2]}
                           : {data_hold[beat * 2 + 1], data_hold[beat * 2]};
            assign m_wstrb = pair_mode && (beat >= 4'd4)
                           ? {be_hold2[(beat - 4'd4) * 2 + 1], be_hold2[(beat - 4'd4) * 2]}
                           : {be_hold[beat * 2 + 1], be_hold[beat * 2]};
            assign m_wlast = (state == S_DATA) && (beat == beat_max);
        end else begin : g_w32
            assign m_wdata = data_hold[beat];
            assign m_wstrb = be_hold[beat];
            assign m_wlast = (state == S_DATA) && (beat == 3'd7);
        end
    endgenerate

    // B 可以在 AW/W 进行中或 IDLE 时返回; 有在飞事务就接收。
    assign m_bready = (outstanding != 2'd0);

endmodule

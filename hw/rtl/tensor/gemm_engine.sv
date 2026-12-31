// 8×8 外积与 8 路点积共用乘法器。CP 已检查 word2..15，DMA 最多各一个在途读、写事务。
// 每个 A/B bank 存一条最多 512 B 的向量。K 分段不改变 INT32 累加顺序。
module gemm_engine #(
    parameter bit ENABLE_GEMV = 1,
    parameter bit MERGE_READS = 1,
    parameter bit OVERLAP_GEMV = 1,
    parameter bit WIDE_GEMV = 1,
    parameter bit PIPE_GEMV = 1,
    parameter bit WIDE_GEMM = 1
) (
    input  wire clk, rst,
    input  wire cmd_valid,
    output wire cmd_ready,
    input  wire cmd_wvalid,
    input  wire [31:0] cmd_wdata,
    input  wire cmd_wlast,
    output wire [2:0] status,
    output logic [7:0] error,
    input  wire err_clr,

    output wire m_arvalid,
    input  wire m_arready,
    output wire [31:0] m_araddr,
    output wire [7:0] m_arlen,
    output wire m_rready,
    input  wire m_rvalid,
    output wire m_arwide,   // 8 B beats on port B, otherwise 4 B on A
    input  wire [63:0] m_rdata,
    input  wire [1:0] m_rresp,
    input  wire m_rlast,

    output wire m_awvalid,
    input  wire m_awready,
    output wire [31:0] m_awaddr,
    output wire m_wvalid,
    input  wire m_wready,
    output wire [31:0] m_wdata,
    input  wire m_bvalid,
    output wire m_bready,
    input  wire [1:0] m_bresp
);

    typedef enum logic [4:0] {
        IDLE, PAYLOAD, INIT, TILE, SEGMENT, LINE, AR, R, PACK_B,
        ISSUE, DRAIN, C_AR, C_R, WRITE, RESPONSE, PUSH, READ_FAULT
    } state_t;
    state_t state;
    localparam logic [7:0] BAD_DESC = 1, READ_ERROR = 2, WRITE_ERROR = 3;

    logic [3:0] word_idx;
    logic [15:0] rows_left, cols, cols_left, depth, k_left, lda, ldb, ldc;
    logic [31:0] a_tile, b_base, b_tile, c_base, c_tile, a_seg, b_seg;
    logic transposed, accumulate, bad_desc, done, aw_sent, w_sent;
    wire [3:0] tm = rows_left >= 8 ? 4'd8 : rows_left[3:0];
    wire [3:0] tn = cols_left >= 8 ? 4'd8 : cols_left[3:0];
    // 行首不齐时预留 1 字，保证包含偏移的每行仍放得下 128 个字。
    wire aligned = lda[1:0] == 0 && (!transposed || ldb[1:0] == 0);
    wire [9:0] capacity = aligned ? 10'd512 : 10'd508;
    wire [9:0] tk = k_left > {6'b0, capacity} ? capacity : k_left[9:0];
    wire reuse_a = depth <= {6'b0, capacity} && cols_left != cols;

    // M=1、转置 B、行跨度按字对齐且 K 是 8 的倍数时，可沿 K 展开。
    logic gemv;
    logic [8:0] k_issue;
    wire [9:0] issue_next = {1'b0, k_issue} + (gemv ? 10'd8 : 10'd1);

    // 连续的 8 行共用一组 AXI INCR，每次至多 128 拍，不跨 4 KiB。
    logic load_b, read_failed;
    logic [31:0] src, rd_addr;
    logic [9:0] line_idx;
    logic [10:0] words_left;
    logic [7:0] beats_left;
    wire merge = MERGE_READS && aligned && depth == {6'b0, tk} &&
                 (load_b ? (transposed && ldb == depth && tn == 8) :
                           (lda == depth && tm == 8));
    logic [6:0] word_pos;
    wire pack_normal = load_b && !transposed;
    wire [9:0] line_size = pack_normal ? {6'b0, tn} : tk;
    wire [7:0] line_words = 8'((line_size + {8'b0, src[1:0]} + 10'd3) >> 2);
    wire [10:0] page_words = 11'd1024 - {1'b0, rd_addr[11:2]};
    wire [10:0] bounded = words_left > page_words ? page_words : words_left;
    // Addresses and line counters remain in 32-bit words. A wide beat
    // always covers one complete, aligned bank word, including at 4 KiB.
    // Both datapaths consume the same transposed B banks. Only GEMV
    // streams the last bank into the MACs and pipelines C writeback.
    wire wide_b = load_b && transposed && b_seg[2:0] == 0 &&
                  ldb[2:0] == 0 && tk[2:0] == 0 &&
                  (gemv ? WIDE_GEMV : WIDE_GEMM);
    wire [7:0] step_words = wide_b ? 8'd2 : 8'd1;
    wire [10:0] beats = wide_b ? bounded >> 1 : bounded;
    wire [7:0] burst = beats > 128 ? 8'd128 : beats[7:0];
    wire line_done = words_left == {3'b0, step_words};
    assign m_arwide = wide_b && (state == AR || state == R);
    wire [31:0] next_src = src + {16'b0, load_b ? ldb : lda};
    wire rd_fire = state == R && m_rvalid;
    // The eighth transposed row completes each 8-column GEMV vector.
    // Pair accepted beats, even across a burst or page split. The other
    // seven banks and A are already resident. Short tiles use ISSUE.
    wire stream_b = OVERLAP_GEMV && gemv && load_b && line_idx == 7;
    wire stream_issue = rd_fire && stream_b && (wide_b || word_pos[0]);
    wire issue = state == ISSUE || stream_issue;

    // 默认 B[K,N] 的每一行取最多 8 字节，去掉起始偏移后分发至 8 个 bank。
    logic [95:0] packed_row;
    wire [63:0] normal_row = packed_row[{2'b0, src[1:0], 3'b0} +: 64];
    always_ff @(posedge clk) begin
        if (rd_fire && pack_normal)
            packed_row[{word_pos[1:0], 5'b0} +: 32] <= m_rdata[31:0];
        else if (rd_fire && stream_b && !word_pos[0])
            packed_row[31:0] <= m_rdata[31:0];
    end

    // 同步读，每个 bank 容量仍为 512 B。相邻两字共用同一读地址。
    wire [7:0] a_lane [0:7], b_lane [0:7];
    wire [63:0] a_vec;
    wire [63:0] b_vec [0:7];
    for (genvar i = 0; i < 8; i++) begin : banks
        logic [1:0] a_offset, b_offset;
        logic [2:0] a_sel, b_sel;
        logic [63:0] a_word, b_word;
        wire [8:0] ai = k_issue + {7'b0, a_offset};
        wire [8:0] bi = k_issue + {7'b0, b_offset};
`ifdef TINY_GEMM
        tiny_gemm_bank bank (
            .clk(clk), .a_we(rd_fire && line_idx == i && !load_b),
            .word_pos(word_pos), .beat(m_rdata),
            .b_we(rd_fire && line_idx == i && load_b && transposed),
            .wide_b(wide_b), .pack_b(state == PACK_B),
            .pack_index(line_idx[8:0]), .pack_data(normal_row[i*8+:8]),
            .issue(issue), .bypass(i == 7 && stream_issue),
            .prev_word(packed_row[31:0]), .a_addr(ai[8:3]), .b_addr(bi[8:3]),
            .a_word(a_word), .b_word(b_word)
        );
`else
        logic [63:0] a_mem [0:63], b_mem [0:63];
        always_ff @(posedge clk) begin
            if (rd_fire && line_idx == i && !load_b) begin
                a_mem[word_pos[6:1]][{word_pos[0], 5'b0} +: 32] <= m_rdata[31:0];
            end
            if (rd_fire && line_idx == i && load_b && transposed) begin
                if (wide_b) b_mem[word_pos[6:1]] <= m_rdata;
                else b_mem[word_pos[6:1]][{word_pos[0], 5'b0} +: 32] <= m_rdata[31:0];
            end else if (state == PACK_B) begin
                b_mem[line_idx[8:3]][{line_idx[2:0], 3'b0} +: 8] <= normal_row[i*8 +: 8];
            end
            if (issue) begin
                a_word <= a_mem[ai[8:3]];
                // Bypass the bank being written. No read-during-write
                // semantics are required of the inferred memory.
                if (i == 7 && stream_issue) b_word <= wide_b ? m_rdata :
                                                        {m_rdata[31:0], packed_row[31:0]};
                else b_word <= b_mem[bi[8:3]];
            end
        end
`endif
        always_ff @(posedge clk) begin
            if (rd_fire && line_idx == i && !load_b) a_offset <= src[1:0];
            if (rd_fire && line_idx == i && load_b && transposed) b_offset <= src[1:0];
            else if (state == PACK_B) b_offset <= 0;
            if (issue) begin
                a_sel <= ai[2:0];
                b_sel <= bi[2:0];
            end
        end
        if (i == 0) begin : vector_a
            assign a_vec = a_word;
        end
        assign b_vec[i] = b_word;
        assign a_lane[i] = gemv ? a_vec[i*8 +: 8] : a_word[{a_sel, 3'b0} +: 8];
        assign b_lane[i] = b_word[{b_sel, 3'b0} +: 8];
    end

    logic mac_valid;
    logic [31:0] sums [0:63];
    always_ff @(posedge clk) mac_valid <= !rst && issue;
    for (genvar j = 0; j < 8; j++) begin : pe_col
        wire signed [15:0] prod [0:7];
        wire signed [16:0] pairs [0:3];
        wire signed [17:0] quads [0:1];
        wire signed [18:0] dot8 = quads[0] + quads[1];
        for (genvar i = 0; i < 4; i++) begin : reduce2
            assign pairs[i] = prod[2*i] + prod[2*i+1];
        end
        for (genvar i = 0; i < 2; i++) begin : reduce4
            assign quads[i] = pairs[2*i] + pairs[2*i+1];
        end
        for (genvar i = 0; i < 8; i++) begin : pe_row
            wire [7:0] rhs = gemv ? b_vec[j][i*8 +: 8] : b_lane[j];
`ifdef TINY_GEMM
            tiny_int8_mul mul (.a(a_lane[i]), .b(rhs), .product(prod[i]));
`else
            assign prod[i] = $signed(a_lane[i]) * $signed(rhs);
`endif
            wire signed [18:0] delta = (i == 0 && gemv) ? dot8 :
                                       {{3{prod[i][15]}}, prod[i]};
            always_ff @(posedge clk) begin
                if (state == TILE) sums[i*8+j] <= 0;
                else if (mac_valid && i < tm && j < tn)
                    sums[i*8+j] <= sums[i*8+j] + {{13{delta[18]}}, delta};
            end
        end
    end

    logic [2:0] wi, wj;
    logic [31:0] c_row, c_ptr, old_c;
    wire [31:0] next_c_row = c_row + {14'b0, ldc, 2'b0};
    wire [31:0] next_c_tile = c_base + {11'b0, ldc, 5'b0};
    wire last_n = cols_left <= 8;
    wire last_m = rows_left <= 8;
    wire last_k = k_left == {6'b0, tk};
    assign cmd_ready = state == IDLE || state == PAYLOAD;
    assign status = {|error, done, state != IDLE};
    assign m_arvalid = state == AR || state == C_AR;
    assign m_araddr = state == C_AR ? c_ptr : rd_addr;
    assign m_arlen = state == C_AR ? 0 : burst - 8'd1;
    assign m_rready = state == R || state == C_R;
    // One completed 8-column tile can drain on A while B feeds the next.
    // Only pipeline dense single-segment rows. Bound the B extent without
    // a new multiplier, conservatively rounding other K values up to 512.
    wire [32:0] b_end = {1'b0,b_base} + (depth == 128 ? {10'b0,cols,7'b0} : {8'b0,cols,9'b0});
    wire [32:0] c_end = {1'b0,c_base} + {15'b0,cols,2'b0};
    wire pipe_tile = PIPE_GEMV && gemv && wide_b && !accumulate && depth <= 512 &&
                     ldb == depth && cols[2:0] == 0 &&
                     (b_end <= {1'b0,c_base} || c_end <= {1'b0,b_base});
    logic wb_active, wb_response, wb_failed;
    logic [31:0] wb_data [0:7];
    wire writing = state == WRITE || (wb_active && !wb_response);
    assign m_awvalid = writing && !aw_sent;
    assign m_awaddr = c_ptr;
    assign m_wvalid = writing && !w_sent;
    assign m_wdata = wb_active ? wb_data[wj] : sums[{wi,wj}] + old_c;
    assign m_bready = state == RESPONSE || (wb_active && wb_response);

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
            wb_active <= 0;
            wb_response <= 0;
            wb_failed <= 0;
            done <= 0;
            error <= 0;
            aw_sent <= 0;
            w_sent <= 0;
        end else begin
            if (err_clr) error <= 0;
            // Shared AW/W/B handshakes. While the background writer runs,
            // the foreground only accesses A/B scratch and accumulators.
            if (writing) begin
                if (m_awready) aw_sent <= 1;
                if (m_wready) w_sent <= 1;
                if ((aw_sent || m_awready) && (w_sent || m_wready)) begin
                    if (wb_active) wb_response <= 1;
                    else state <= RESPONSE;
                end
            end
            if (m_bready && m_bvalid) begin
                aw_sent <= 0;
                w_sent <= 0;
                if (wb_active) begin
                    wb_response <= 0;
                    if (m_bresp != 0) wb_failed <= 1;
                    if (wj == 7 || m_bresp != 0) wb_active <= 0;
                    else begin
                        wj <= wj + 1'b1;
                        c_ptr <= c_ptr + 4;
                    end
                end
            end
            case (state)
                IDLE: if (cmd_valid) begin
                    done <= 0;
                    error <= 0;
                    wb_failed <= 0;
                    word_idx <= 2;
                    bad_desc <= 0;
                    state <= PAYLOAD;
                end
                PAYLOAD: if (cmd_wvalid) begin
                    case (word_idx)
                        2: a_tile <= cmd_wdata;
                        3: b_base <= cmd_wdata;
                        4: c_base <= cmd_wdata;
                        5: {cols, rows_left} <= cmd_wdata;
                        6: depth <= cmd_wdata[15:0];
                        7: {ldb, lda} <= cmd_wdata;
                        8: ldc <= cmd_wdata[15:0];
                        9: {transposed, accumulate} <= cmd_wdata[9:8];
                        default: if (cmd_wdata != 0) bad_desc <= 1;
                    endcase
                    word_idx <= word_idx + 1'b1;
                    if (cmd_wlast != (word_idx == 15)) begin
                        state <= IDLE;
                        error <= BAD_DESC;
                    end else if (cmd_wlast) state <= INIT;
                end
                INIT: if (bad_desc) begin
                    error <= BAD_DESC;
                    state <= IDLE;
                end else begin
                    gemv <= ENABLE_GEMV && rows_left == 1 && transposed &&
                            depth[2:0] == 0 && ldb[1:0] == 0 && lda[1:0] == 0;
                    if (lda == 0) lda <= depth;
                    if (ldb == 0) ldb <= transposed ? depth : cols;
                    if (ldc == 0) ldc <= cols;
                    cols_left <= cols;
                    b_tile <= b_base;
                    c_tile <= c_base;
                    state <= TILE;
                end
                TILE: begin
                    k_left <= depth;
                    a_seg <= a_tile;
                    b_seg <= b_tile;
                    state <= SEGMENT;
                end
                SEGMENT: begin
                    load_b <= reuse_a;
                    src <= reuse_a ? b_seg : a_seg;
                    line_idx <= 0;
                    k_issue <= 0;
                    state <= LINE;
                end
                LINE: begin
                    rd_addr <= {src[31:2], 2'b0};
                    words_left <= merge ? {line_words, 3'b0} : {3'b0, line_words};
                    word_pos <= 0;
                    read_failed <= 0;
                    state <= AR;
                end
                AR: if (m_arready) begin
                    beats_left <= burst;
                    state <= R;
                end
                R: if (m_rvalid) begin
                    rd_addr <= rd_addr + (wide_b ? 8 : 4);
                    if (stream_issue) k_issue <= issue_next[8:0];
                    if (merge && {1'b0, word_pos} + step_words == line_words) begin
                        word_pos <= 0;
                        if (!line_done) line_idx <= line_idx + 1'b1;
                    end else word_pos <= word_pos + step_words[6:0];
                    words_left <= words_left - {3'b0, step_words};
                    beats_left <= beats_left - 1'b1;
                    // 非末拍错误也要继续接收，释放仲裁器持有的读通道。
                    if (m_rresp != 0) read_failed <= 1;
                    if (m_rlast != (beats_left == 1) ||
                        (m_rlast && (read_failed || m_rresp != 0))) begin
                        if (wb_active) state <= READ_FAULT;
                        else begin
                            error <= wb_failed ? WRITE_ERROR : READ_ERROR;
                            state <= IDLE;
                        end
                    end else if (m_rlast && wb_failed) begin
                        // Finish the accepted burst even if C failed earlier.
                        error <= WRITE_ERROR;
                        state <= IDLE;
                    end else if (m_rlast) begin
                        if (!line_done) state <= AR;
                        else if (pack_normal) state <= PACK_B;
                        else if (line_idx + 10'd1 < {6'b0, load_b ? tn : tm}) begin
                            src <= next_src;
                            line_idx <= line_idx + 1'b1;
                            state <= LINE;
                        end else if (!load_b) begin
                            load_b <= 1;
                            line_idx <= 0;
                            src <= b_seg;
                            state <= LINE;
                        end else state <= stream_b ? DRAIN : ISSUE;
                    end
                end
                PACK_B: begin
                    src <= next_src;
                    line_idx <= line_idx + 1'b1;
                    state <= line_idx + 10'd1 == tk ? ISSUE : LINE;
                end
                ISSUE: begin
                    k_issue <= issue_next[8:0];
                    if (issue_next == tk) state <= DRAIN;
                end
                DRAIN: if (!last_k) begin
                    k_left <= k_left - {6'b0, tk};
                    a_seg <= a_seg + {22'b0, tk};
                    b_seg <= transposed ? b_seg + {22'b0, tk} : src;
                    state <= SEGMENT;
                end else if (pipe_tile) begin
                    state <= PUSH;
                end else begin
                    c_ptr <= c_tile;
                    c_row <= c_tile;
                    wi <= 0;
                    wj <= 0;
                    old_c <= 0;
                    state <= accumulate ? C_AR : WRITE;
                end
                READ_FAULT: if (!wb_active) begin
                    error <= wb_failed ? WRITE_ERROR : READ_ERROR;
                    state <= IDLE;
                end
                // DRAIN committed the last dot8. Hold the completed tile
                // until the preceding tile has received its last B response.
                PUSH: if (!wb_active) begin
                    c_ptr <= c_tile;
                    wi <= 0;
                    wj <= 0;
                    old_c <= 0;
                    if (wb_failed) begin
                        error <= WRITE_ERROR;
                        state <= IDLE;
                    end else if (last_n) state <= WRITE;
                    else begin
                        for (int j = 0; j < 8; j++) wb_data[j] <= sums[j];
                        wb_active <= 1;
                        cols_left <= cols_left - 8;
                        c_tile <= c_tile + 32;
                        b_tile <= b_tile + {13'b0, ldb, 3'b0};
                        state <= TILE;
                    end
                end
                C_AR: if (m_arready) state <= C_R;
                C_R: if (m_rvalid) begin
                    if (m_rresp != 0 || !m_rlast) begin
                        error <= READ_ERROR;
                        state <= IDLE;
                    end else begin
                        old_c <= m_rdata[31:0];
                        state <= WRITE;
                    end
                end
                WRITE: ; // Handled by the common write channel above.
                RESPONSE: if (m_bvalid) begin
                    if (m_bresp != 0) begin
                        error <= WRITE_ERROR;
                        state <= IDLE;
                    end else if ({1'b0, wj} + 4'd1 < tn) begin
                        wj <= wj + 1'b1;
                        c_ptr <= c_ptr + 4;
                        state <= accumulate ? C_AR : WRITE;
                    end else if ({1'b0, wi} + 4'd1 < tm) begin
                        wi <= wi + 1'b1;
                        wj <= 0;
                        c_row <= next_c_row;
                        c_ptr <= next_c_row;
                        state <= accumulate ? C_AR : WRITE;
                    end else if (!last_n) begin
                        cols_left <= cols_left - 8;
                        c_tile <= c_tile + 32;
                        b_tile <= b_tile + (transposed ? {13'b0, ldb, 3'b0} : 32'd8);
                        state <= TILE;
                    end else if (!last_m) begin
                        rows_left <= rows_left - 8;
                        cols_left <= cols;
                        a_tile <= a_tile + {13'b0, lda, 3'b0};
                        b_tile <= b_base;
                        c_base <= next_c_tile;
                        c_tile <= next_c_tile;
                        state <= TILE;
                    end else begin
                        done <= 1;
                        state <= IDLE;
                    end
                end
                default: state <= IDLE;
            endcase
        end
    end
endmodule

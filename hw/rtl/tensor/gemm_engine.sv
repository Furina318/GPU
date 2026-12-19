// CP 已校验长度、对齐、维度、步长和 flags。此处接收 word2..15，
// 一次只保留一个 AXI 事务。行列基址用加法递推，唯一的乘法是有符号 8x8。
module gemm_engine (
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
    output wire m_rready,
    input  wire m_rvalid,
    input  wire [31:0] m_rdata,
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

    typedef enum logic [3:0] {
        IDLE, PAYLOAD, INIT, READ_ADDR, READ_DATA, WRITE, RESPONSE
    } state_t;
    typedef enum logic [1:0] {OLD_C, A, B} operand_t;
    state_t state;
    operand_t operand;
    localparam logic [7:0] BAD_DESC = 1, READ_ERROR = 2, WRITE_ERROR = 3;

    logic [3:0] word_idx;
    logic [15:0] rows, cols, depth, row_idx, col_idx, k_idx;
    logic [15:0] lda, ldb, ldc;
    logic [31:0] a_row, b_base, b_col, c_row;
    logic [31:0] a_ptr, b_ptr, c_ptr, sum;
    logic transposed, accumulate, bad_desc, done, aw_sent, w_sent;
    logic signed [7:0] a_byte;

    wire [31:0] next_a_row = a_row + {16'b0, lda};
    wire [31:0] next_b_col = b_col + (transposed ? {16'b0, ldb} : 32'd1);
    wire [31:0] next_c_row = c_row + {14'b0, ldc, 2'b0};
    wire [31:0] rd_ptr = (operand == A) ? a_ptr : (operand == B) ? b_ptr : c_ptr;
    wire signed [7:0] lane = m_rdata[{rd_ptr[1:0], 3'b0} +: 8];
    wire signed [15:0] product = a_byte * lane;

    assign cmd_ready = (state == IDLE) || (state == PAYLOAD);
    assign status = {|error, done, state != IDLE};
    assign m_arvalid = state == READ_ADDR;
    assign m_araddr = {rd_ptr[31:2], 2'b0};
    assign m_rready = state == READ_DATA;
    // 地址和数据可分别反压，已握手的通道不可重复发送。
    assign m_awvalid = (state == WRITE) && !aw_sent;
    assign m_awaddr = c_ptr;
    assign m_wvalid = (state == WRITE) && !w_sent;
    assign m_wdata = sum;
    assign m_bready = state == RESPONSE;

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
            done <= 0;
            error <= 0;
            aw_sent <= 0;
            w_sent <= 0;
        end else begin
            if (err_clr) error <= 0;
            case (state)
                IDLE: if (cmd_valid) begin
                    done <= 0;
                    error <= 0;
                    word_idx <= 2;
                    bad_desc <= 0;
                    state <= PAYLOAD;
                end
                PAYLOAD: if (cmd_wvalid) begin
                    case (word_idx)
                        2: a_row <= cmd_wdata;
                        3: b_base <= cmd_wdata;
                        4: c_row <= cmd_wdata;
                        5: {cols, rows} <= cmd_wdata;
                        6: depth <= cmd_wdata[15:0];
                        7: {ldb, lda} <= cmd_wdata;
                        8: ldc <= cmd_wdata[15:0];
                        9: {transposed, accumulate} <= cmd_wdata[9:8];
                        // v1 只接收对称量化，未实现的零点/比例/移位不能静默忽略。
                        default: if (cmd_wdata != 0) bad_desc <= 1;
                    endcase
                    word_idx <= word_idx + 1'b1;
                    if (cmd_wlast != (word_idx == 15)) begin
                        state <= IDLE;
                        error <= BAD_DESC;
                    end else if (cmd_wlast) state <= INIT;
                end
                INIT: begin
                    if (bad_desc) begin
                        error <= BAD_DESC;
                        state <= IDLE;
                    end else begin
                        if (lda == 0) lda <= depth;
                        if (ldb == 0) ldb <= transposed ? depth : cols;
                        if (ldc == 0) ldc <= cols;
                        a_ptr <= a_row;
                        b_col <= b_base;
                        b_ptr <= b_base;
                        c_ptr <= c_row;
                        row_idx <= 0;
                        col_idx <= 0;
                        k_idx <= 0;
                        sum <= 0;
                        operand <= accumulate ? OLD_C : A;
                        state <= READ_ADDR;
                    end
                end
                READ_ADDR: if (m_arready) state <= READ_DATA;
                READ_DATA: if (m_rvalid) begin
                    if (m_rresp != 0 || !m_rlast) begin
                        error <= READ_ERROR;
                        state <= IDLE;
                    end else case (operand)
                        OLD_C: begin
                            sum <= m_rdata;
                            operand <= A;
                            state <= READ_ADDR;
                        end
                        A: begin
                            a_byte <= lane;
                            operand <= B;
                            state <= READ_ADDR;
                        end
                        B: begin
                            sum <= sum + {{16{product[15]}}, product};
                            if (k_idx + 16'd1 == depth) state <= WRITE;
                            else begin
                                k_idx <= k_idx + 1'b1;
                                a_ptr <= a_ptr + 1'b1;
                                b_ptr <= b_ptr + (transposed ? 32'd1 : {16'b0, ldb});
                                operand <= A;
                                state <= READ_ADDR;
                            end
                        end
                        default: state <= IDLE;
                    endcase
                end
                WRITE: begin
                    if (m_awready) aw_sent <= 1;
                    if (m_wready) w_sent <= 1;
                    if ((aw_sent || m_awready) && (w_sent || m_wready))
                        state <= RESPONSE;
                end
                RESPONSE: if (m_bvalid) begin
                    aw_sent <= 0;
                    w_sent <= 0;
                    if (m_bresp != 0) begin
                        error <= WRITE_ERROR;
                        state <= IDLE;
                    end else if (col_idx + 16'd1 == cols && row_idx + 16'd1 == rows) begin
                        done <= 1;
                        state <= IDLE;
                    end else begin
                        k_idx <= 0;
                        sum <= 0;
                        operand <= accumulate ? OLD_C : A;
                        state <= READ_ADDR;
                        if (col_idx + 16'd1 == cols) begin
                            row_idx <= row_idx + 1'b1;
                            col_idx <= 0;
                            a_row <= next_a_row;
                            a_ptr <= next_a_row;
                            b_col <= b_base;
                            b_ptr <= b_base;
                            c_row <= next_c_row;
                            c_ptr <= next_c_row;
                        end else begin
                            col_idx <= col_idx + 1'b1;
                            a_ptr <= a_row;
                            b_col <= next_b_col;
                            b_ptr <= next_b_col;
                            c_ptr <= c_ptr + 32'd4;
                        end
                    end
                end
                default: state <= IDLE;
            endcase
        end
    end
endmodule

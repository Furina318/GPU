// FPGA replacement for the reference MDU. One lane in flight at a time.
module mdu import core_pkg::*; #(
    // 8 lane 时 3 位; 与 EXU 的 LW 保持一致即可。
    parameter int TAG_W = 3
) (
    input  wire                      clk          ,
    input  wire                      rst          ,
    input  wire                      mdu_en       ,
    input  core_pkg::mdu_op_t        mdu_op       ,
    input  wire [            31:0]   mdu_src1     ,
    input  wire [            31:0]   mdu_src2     ,
    input  wire [             4:0]   mdu_rd       ,
    input  wire                      mdu_gpr_we   ,
    input  wire [            31:0]   mdu_pc       ,
    input  wire [            31:0]   mdu_inst     ,
    input  wire [       TAG_W-1:0]   mdu_tag      ,
    output logic                      mdu_ready    ,
    output logic                      mdu_done     ,
    output logic [            31:0]   mdu_result   ,
    output logic [             4:0]   mdu_done_rd  ,
    output logic                      mdu_done_gpr_we,
    output logic [            31:0]   mdu_done_pc  ,
    output logic [            31:0]   mdu_done_inst,
    output logic [       TAG_W-1:0]   mdu_done_tag ,
    input  wire                      mdu_done_ack
);

    typedef enum logic [1:0] {IDLE, DIVIDE, MULTIPLY, RESULT} state_t;
    state_t state;
    logic [31:0] divisor, remainder, quotient;
    logic [4:0] count;
    logic negate, rem_op, high;
    wire signed_div = mdu_op == MDU_DIV || mdu_op == MDU_REM;
    wire neg_a = signed_div && mdu_src1[31];
    wire neg_b = signed_div && mdu_src2[31];
    wire want_rem = mdu_op == MDU_REM || mdu_op == MDU_REMU;
    wire [32:0] trial = {remainder, quotient[31]};
    wire take = trial >= {1'b0, divisor};
    wire [31:0] next_r = take ? trial[31:0] - divisor : trial[31:0];
    wire [31:0] next_q = {quotient[30:0], take};
    wire [31:0] magnitude = rem_op ? next_r : next_q;

    logic signed [32:0] a, b;
    (* use_dsp = "yes" *) wire signed [63:0] product = a * b;

    // Hold the multiplier inputs and tag under backpressure. On an ACK
    // the next lane can replace them at the same edge, including a divide.
    logic [31:0] div_result;
    assign mdu_done = state == RESULT || state == MULTIPLY;
    assign mdu_ready = state == IDLE || (mdu_done && mdu_done_ack);
    assign mdu_result = state == MULTIPLY ?
                        (high ? product[63:32] : product[31:0]) : div_result;
    always_ff @(posedge clk) begin
        if (rst) state <= IDLE;
        else case (state)
            IDLE, MULTIPLY, RESULT: if (mdu_ready && mdu_en) begin
                mdu_done_tag <= mdu_tag;
                mdu_done_rd <= mdu_rd;
                mdu_done_pc <= mdu_pc;
                mdu_done_inst <= mdu_inst;
                mdu_done_gpr_we <= mdu_gpr_we;
                if (|mdu_op[3:0]) begin
                    a <= {mdu_src1[31] && mdu_op != MDU_MULHU, mdu_src1};
                    b <= {mdu_src2[31] && (mdu_op == MDU_MULH || mdu_op == MDU_MUL), mdu_src2};
                    high <= mdu_op != MDU_MUL;
                    state <= MULTIPLY;
                end else if (mdu_src2 == 0) begin
                    div_result <= want_rem ? mdu_src1 : '1;
                    state <= RESULT;
                end else begin
                    divisor <= neg_b ? -mdu_src2 : mdu_src2;
                    quotient <= neg_a ? -mdu_src1 : mdu_src1;
                    remainder <= '0;
                    rem_op <= want_rem;
                    negate <= want_rem ? neg_a : neg_a ^ neg_b;
                    count <= 31;
                    state <= DIVIDE;
                end
            end else if (mdu_ready) state <= IDLE;
            DIVIDE: begin
                remainder <= next_r;
                quotient <= next_q;
                count <= count - 1'b1;
                if (count == 0) begin
                    div_result <= negate ? -magnitude : magnitude;
                    state <= RESULT;
                end
            end
        endcase
    end
endmodule

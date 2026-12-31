`include "defines.vh"

// One instruction per warp. FPU and MDU have independent round-robin
// issuers and return {warp,lane} tags, so they may complete together.
module tiny_math import core_pkg::*; #(
    parameter int WARPS = `WARPS_PER_SM,
    parameter int LANES = `WARP_SIZE,
    parameter int DIV_SLOTS = 1,
    localparam int WW = $clog2(WARPS),
    localparam int LW = $clog2(LANES)
) (
    input wire clk, rst, start,
    input wire [WW-1:0] owner,
    input wire [LANES-1:0] mask,
    input wire [LANES-1:0][31:0] a, b, c,
    input wire fp, fold, imad,
    input wire mdu_op_t m_op,
    input wire fpu_op_t f_op,
    input wire [2:0] rm,
    output wire valid,
    input wire ready,
    output wire [WW-1:0] dest,
    output wire [LANES-1:0][31:0] result
);
    typedef logic [LANES-1:0] mask_t;
    typedef logic [LANES-1:0][31:0] vector_t;
    function automatic logic [LW-1:0] first(input mask_t bits);
        first = '0;
        for (int i = LANES-1; i >= 0; i--)
            if (bits[i]) first = LW'(i);
    endfunction

    logic [WARPS-1:0] active, is_fp, reduce_op, add_product;
    mask_t todo [WARPS], pending [WARPS];
    vector_t op_a [WARPS], op_b [WARPS], op_c [WARPS], values [WARPS];
    logic [31:0] accum [WARPS];
    mdu_op_t mops [WARPS];
    fpu_op_t fops [WARPS];
    logic [2:0] modes [WARPS];
    wire [WARPS-1:0] f_req, m_req, complete;
    wire [WW-1:0] fw, mw, frw, mrw;
    wire [LW-1:0] fl = first(todo[fw]);
    wire [LW-1:0] ml = first(todo[mw]);
    wire [LW-1:0] frl, mrl;
    wire f_ready, f_return, m_ready, m_return;
    logic f_valid;
    logic [WW+LW-1:0] f_tag;
    fpu_pkg::fpu_req_t freq;
    fpu_pkg::fpu_rsp_t frsp;
    wire [31:0] product;
    wire f_take = (|f_req) && (!f_valid || f_ready);
    wire m_take = (|m_req) && m_ready;
    tiny_rr #(WARPS) pick_f (.clk, .rst, .take(f_take), .requests(f_req), .grant(fw));
    tiny_rr #(WARPS) pick_m (.clk, .rst, .take(m_take), .requests(m_req), .grant(mw));
    tiny_rr #(WARPS) pick_w (.clk, .rst, .take(valid && ready), .requests(complete), .grant(dest));
    assign valid = |complete;
    assign result = reduce_op[dest] ? {LANES{accum[dest]}} : values[dest];

    // Adjacent active lanes can share a grant. Unpaired odd lanes and
    // operations with dependencies continue through the primary units.
    wire [LW-1:0] fl2 = fl | LW'(1);
    wire [LW-1:0] ml2 = ml | LW'(1);
    wire f_pair = f_take && !fl[0] && todo[fw][fl2] && !reduce_op[fw] &&
                  fops[fw][6:4] == 3'b001;
    wire m_pair = m_take && !ml[0] && todo[mw][ml2] && mops[mw] == MDU_MUL;
    logic f2_valid, m2_valid;
    logic [WW+LW-1:0] f2_tag;
    logic [WW-1:0] m2_warp;
    logic [LW-1:0] m2_lane;
    fpu_pkg::fpu_req_t freq2;
    fpu_pkg::fpu_rsp_t frsp2;
    wire f2_return, f2_ready;
    wire [WW-1:0] f2_warp;
    wire [LW-1:0] f2_lane;
    logic [31:0] mul_a, mul_b, mul_c;
    (* use_dsp = "yes" *) wire [31:0] mul2 = mul_a * mul_b + mul_c;
    always_ff @(posedge clk) begin
        if (rst) begin
            f2_valid <= 0;
            m2_valid <= 0;
        end else begin
            f2_valid <= f_pair;
            m2_valid <= m_pair;
            if (f_pair) begin
                f2_tag <= {fw,fl2};
                freq2.op <= fops[fw];
                freq2.rm <= modes[fw];
                freq2.src1 <= op_a[fw][fl2];
                freq2.src2 <= op_b[fw][fl2];
                freq2.src3 <= op_c[fw][fl2];
            end
            if (m_pair) begin
                m2_warp <= mw;
                m2_lane <= ml2;
                mul_a <= op_a[mw][ml2];
                mul_b <= op_b[mw][ml2];
                mul_c <= add_product[mw] ? op_c[mw][ml2] : 0;
            end
        end
    end
    fpu #(.ID_WIDTH(WW+LW), .DIV_SLOTS(1), .FMA_DSP(1'b1), .FMA_ONLY(1'b1)) u_companion (
        .clk, .rst, .valid(f2_valid), .ready(f2_ready), .req(freq2), .flush(1'b0),
        .flush_id('0), .fpu_id(f2_tag), .fpu_valid(f2_return),
        .fpu_id_o({f2_warp,f2_lane}), .fpu_rsp(frsp2)
    );

    // Register the crossbar output before the combinational FP converter.
    // Hold the entire request, including its tag, until accepted.
    always_ff @(posedge clk) begin
        if (rst) f_valid <= 0;
        else if (!f_valid || f_ready) begin
            f_valid <= |f_req;
            f_tag <= {fw, fl};
            freq.op <= fops[fw];
            freq.rm <= modes[fw];
            freq.src1 <= reduce_op[fw] ? accum[fw] : op_a[fw][fl];
            freq.src2 <= reduce_op[fw] ? op_a[fw][fl] : op_b[fw][fl];
            freq.src3 <= op_c[fw][fl];
        end
    end
    fpu #(.ID_WIDTH(WW+LW), .DIV_SLOTS(DIV_SLOTS), .FMA_DSP(1'b1)) u_fpu (
        .clk, .rst, .valid(f_valid), .ready(f_ready), .req(freq), .flush(1'b0),
        .flush_id('0), .fpu_id(f_tag), .fpu_valid(f_return),
        .fpu_id_o({frw,frl}), .fpu_rsp(frsp)
    );
    wire _unused = &{1'b0,frsp.fflags,frsp2.fflags,f2_ready};
    /* verilator lint_off PINCONNECTEMPTY */
    mdu #(.TAG_W(WW+LW)) u_mdu (
        .clk, .rst, .mdu_en(m_take), .mdu_op(mops[mw]),
        .mdu_src1(op_a[mw][ml]), .mdu_src2(op_b[mw][ml]), .mdu_tag({mw,ml}),
        .mdu_ready(m_ready), .mdu_done(m_return), .mdu_result(product),
        .mdu_done_tag({mrw,mrl}), .mdu_done_ack(1'b1),
        .mdu_rd('0), .mdu_gpr_we(1'b0), .mdu_pc('0), .mdu_inst('0),
        .mdu_done_rd(), .mdu_done_gpr_we(), .mdu_done_pc(), .mdu_done_inst()
    );
    /* verilator lint_on PINCONNECTEMPTY */
    wire [31:0] m_result = product + (add_product[mrw] ? op_c[mrw][mrl] : 32'b0);

    for (genvar w = 0; w < WARPS; w++) begin : contexts
        // pending includes unissued lanes. A fold has a true dependency
        // and can issue only when no earlier lane remains in flight.
        assign f_req[w] = active[w] && is_fp[w] && |todo[w] &&
                          (!reduce_op[w] || pending[w] == todo[w]);
        assign m_req[w] = active[w] && !is_fp[w] && |todo[w];
        assign complete[w] = active[w] && pending[w] == 0;
        always_ff @(posedge clk) begin
            if (rst) active[w] <= 0;
            else if (start && owner == WW'(w)) begin
                active[w] <= 1;
                is_fp[w] <= fp;
                reduce_op[w] <= fold;
                add_product[w] <= imad;
                op_a[w] <= a;
                op_b[w] <= b;
                op_c[w] <= c;
                accum[w] <= b[first(mask)];
                mops[w] <= m_op;
                fops[w] <= f_op;
                modes[w] <= rm;
                todo[w] <= mask;
                pending[w] <= mask;
            end else begin
                if (valid && ready && dest == WW'(w)) active[w] <= 0;
                if (f_take && fw == WW'(w)) todo[w][fl] <= 0;
                if (m_take && mw == WW'(w)) todo[w][ml] <= 0;
                if (f_pair && fw == WW'(w)) todo[w][fl2] <= 0;
                if (m_pair && mw == WW'(w)) todo[w][ml2] <= 0;
                if (f2_return && f2_warp == WW'(w)) begin
                    pending[w][f2_lane] <= 0;
                    values[w][f2_lane] <= frsp2.result;
                end else if (m2_valid && m2_warp == WW'(w)) begin
                    pending[w][m2_lane] <= 0;
                    values[w][m2_lane] <= mul2;
                end
                if (f_return && frw == WW'(w)) begin
                    pending[w][frl] <= 0;
                    values[w][frl] <= frsp.result;
                    if (reduce_op[w]) accum[w] <= frsp.result;
                end else if (m_return && mrw == WW'(w)) begin
                    pending[w][mrl] <= 0;
                    values[w][mrl] <= m_result;
                end
            end
        end
    end
endmodule

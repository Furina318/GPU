`include "defines.vh"

// The single-cycle portion of the SM. Long instructions leave this stage
// immediately; the math unit and LSU have their own operand storage.
module tiny_alu import core_pkg::*; #(
    parameter int LANES = `WARP_SIZE,
    localparam int LW = $clog2(LANES)
) (
    /* verilator lint_off UNUSEDSIGNAL */
    input wire dec_info_t dec,
    /* verilator lint_on UNUSEDSIGNAL */
    input wire [2:0] wid,
    input wire [LANES-1:0] mask,
    input wire [LANES-1:0][31:0] a, b,
    output logic [LANES-1:0][31:0] result,
    output logic [LANES-1:0] predicates
);
    for (genvar i=0; i<LANES; i++) begin : lanes
        wire [31:0] y;
        alu unit (.alu_op(dec.alu_op), .alu_src1(a[i]),
                  .alu_src2(dec.alu_src2_is_imm ? dec.imm : b[i]), .alu_result(y));
        wire eq = a[i] == b[i];
        wire lt = dec.setp_family == 1 ? a[i] < b[i] : $signed(a[i]) < $signed(b[i]);
        always_comb begin
            case (dec.setp_cond)
                0: predicates[i] = eq;
                1: predicates[i] = !eq;
                2: predicates[i] = lt;
                3: predicates[i] = !lt;
                4: predicates[i] = eq || lt;
                default: predicates[i] = !eq && !lt;
            endcase
        end
        logic [LW:0] src;
        always_comb begin
            case (dec.funct4)
                3: src = (LW+1)'(i) + {1'b0,b[i][LW-1:0]};
                4: src = {1'b0,LW'(i) ^ b[i][LW-1:0]};
                default: src = {1'b0,b[i][LW-1:0]};
            endcase
            if (dec.is_tmov) result[i] = 32'(i);
            else if (dec.is_wmov) result[i] = 32'(wid);
            else if (dec.fmt == FMT_R && dec.funct3 == 2)
                result[i] = (|b[i][31:LW] || src[LW] || !mask[src[LW-1:0]]) ?
                             a[i] : a[src[LW-1:0]];
            else result[i] = y;
        end
    end
endmodule

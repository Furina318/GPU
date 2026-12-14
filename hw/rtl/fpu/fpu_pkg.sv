`ifndef FPU_PKG_VH
`define FPU_PKG_VH

package fpu_pkg;

    typedef struct packed {
        logic [ 6:0] op;
        logic [ 2:0] rm;
        logic [31:0] src1;
        logic [31:0] src2;
        logic [31:0] src3;
    } fpu_req_t;

    typedef struct packed {
        logic [31:0] result;
        logic [ 4:0] fflags;
    } fpu_rsp_t;

endpackage

`endif

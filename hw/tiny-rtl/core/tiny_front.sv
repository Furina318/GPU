`include "defines.vh"

// One stack port for the entire SM. Resolve at most one frame per fetch
// cycle, including multiple nested branches that share a reconvergence PC.
module tiny_front #(
    parameter int WARPS = `WARPS_PER_SM,
    parameter int LANES = `WARP_SIZE,
    parameter int DEPTH = `SIMT_STACK_DEPTH,
    localparam int WW = $clog2(WARPS),
    localparam int SW = $clog2(DEPTH+1)
) (
    input wire clk, rst, launch,
    input wire [31:0] launch_pc,
    input wire [WW-1:0] owner, exec_warp,
    input wire [31:0] exec_pc,
    input wire fetch, advance, ipdom, branch,
    input wire [31:0] target, ipdom_pc,
    input wire [LANES-1:0] taken,
    output wire [31:0] pc,
    output wire [LANES-1:0] mask,
    output wire empty, read_en, bad_pc, missing, overflow
);
    typedef struct packed {
        logic [31:0] join_pc, fall_pc;
        logic [LANES-1:0] full_mask, fall_mask;
    } frame_t;
    // A frame's payload is immutable until pop. Keep the path bit
    // separate so switching paths never rewrites the whole stack entry.
    (* ram_style = "distributed" *) logic [$bits(frame_t)-1:0] frames [0:WARPS*DEPTH-1];
    logic [WARPS*DEPTH-1:0] second;
    logic [WARPS-1:0][31:0] pcs, joins;
    logic [WARPS-1:0][LANES-1:0] masks;
    logic [WARPS-1:0][SW-1:0] depths;
    logic [WARPS-1:0] armed;

    wire [SW-1:0] sp = depths[owner];
    localparam int AW = $clog2(WARPS*DEPTH);
    wire [AW-1:0] base = AW'(int'(owner)*DEPTH);
    wire [AW-1:0] slot = base + AW'(sp);
    wire [AW-1:0] tos = slot - 1'b1;
    frame_t top;
    assign top = frames[tos];
    assign pc = pcs[owner];
    assign mask = masks[owner];
    assign empty = sp == 0;
    wire resolve = fetch && !empty && top.join_pc == pc;
    wire switch_path = resolve && !second[tos] && top.fall_pc != pc;
    assign bad_pc = fetch && !resolve && (|pc[1:0] || pc >= `INSTR_SRAM_SIZE);
    assign read_en = fetch && !resolve && !bad_pc;

    wire [LANES-1:0] yes = mask & taken;
    wire [LANES-1:0] no = mask & ~taken;
    wire split = branch && |yes && |no;
    assign missing = split && !armed[owner];
    assign overflow = split && armed[owner] && sp == SW'(DEPTH);
    wire push = split && !missing && !overflow;
    // A branch exclusively owns the stack port. Ordinary PC updates
    // can run alongside a fetch or reconvergence on a different warp.
    wire [31:0] fall = exec_pc + 4;
    always_ff @(posedge clk) begin
        if (push) frames[slot] <= {joins[owner], fall, mask, no};
        if (push || switch_path) second[push ? slot : tos] <= switch_path;
    end
    always_ff @(posedge clk) begin
        if (rst || launch) begin
            pcs <= {WARPS{launch_pc}};
            armed <= '0;
            depths <= '0;
            masks <= '1;
        end else begin
            if (advance) begin
                pcs[exec_warp] <= fall;
                if (ipdom) begin
                    armed[exec_warp] <= 1;
                    joins[exec_warp] <= ipdom_pc;
                end
            end
            if (resolve) begin
                if (switch_path) begin
                    pcs[owner] <= top.fall_pc;
                    masks[owner] <= top.fall_mask;
                end else begin
                    masks[owner] <= top.full_mask;
                    depths[owner] <= sp - 1'b1;
                end
            end else if (branch) begin
                armed[owner] <= 0;
                pcs[owner] <= |yes ? target : fall;
                if (push) begin
                    depths[owner] <= sp + 1'b1;
                    masks[owner] <= yes;
                end
            end
        end
    end
endmodule

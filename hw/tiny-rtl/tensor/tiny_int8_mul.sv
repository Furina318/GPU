// Keep the attribute local to the product. The reduction tree and INT32
// accumulator are shared with the reference engine and retain their latency.
// Prevent Vivado from duplicating this product into both dot8 and the MAC.
(* keep_hierarchy = "yes" *)
module tiny_int8_mul (
    input wire signed [7:0] a, b,
    output wire signed [15:0] product
);
    (* use_dsp = "yes" *) wire signed [15:0] p = a * b;
    assign product = p;
endmodule

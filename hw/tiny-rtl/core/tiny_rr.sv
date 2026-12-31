// Round-robin arbitration. Advance only when the consumer takes the grant.
module tiny_rr #(
    parameter int N = 4,
    localparam int W = $clog2(N)
) (
    input wire clk, rst, take,
    input wire [N-1:0] requests,
    output logic [W-1:0] grant
);
    logic [W-1:0] last;
    always_comb begin
        grant = '0;
        for (int i = N; i > 0; i--)
            if (requests[(int'(last)+i) % N])
                grant = W'((int'(last)+i) % N);
    end
    always_ff @(posedge clk) begin
        if (rst) last <= W'(N-1);
        else if (take) last <= grant;
    end
endmodule

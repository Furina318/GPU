// The internal masters may wait for AW before producing W. Buffer AW so a
// downstream slave that waits for WVALID before AWREADY can make progress.
module tiny_aw_buffer (
    input wire clk, rst, valid,
    output wire ready,
    input wire [44:0] payload,
    output logic awvalid,
    input wire awready,
    output logic [44:0] aw
);
    assign ready = !awvalid;
    always_ff @(posedge clk) begin
        if (rst) awvalid <= 0;
        else if (ready) begin
            awvalid <= valid;
            if (valid) aw <= payload;
        end else if (awready) awvalid <= 0;
    end
endmodule

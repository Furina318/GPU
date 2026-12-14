// GFX §5.4: covered samples only. The four Q32 weighted sums lie in
// [0, area << 32]. Scale once to the destination range, round half up,
// then produce the 8 quotient bits by restoring division (no reciprocal).
// The rasterizer keeps area and pack565 stable until the pipe drains.
module gfx2d_interp (
    input  wire clk, rst,
    input  wire [63:0] area,
    input  wire pack565,
    input  wire [3:0][96:0] weighted, // B, G, R, A in ascending lane order
    input  wire [31:0] addr,
    input  wire covered,
    output wire advance,
    output wire empty,
    output wire valid,
    input  wire ready,
    output wire [31:0] pixel_addr,
    output wire [31:0] pixel
);
    logic [10:0] v;
    logic [31:0] address [0:10];
    logic [3:0][103:0] remainder [0:8];
    logic [3:0][7:0] quotient [0:8];

    // The model rounds the normalized interpolant to FP32 *before*
    // UNORM conversion. Near a half-step this can change the integer by 1.
    // For output k and scale s, t=(k-0.5)/s. Find the smallest FP32 value
    // L*h >= t, with h the spacing just below t. The true boundary is
    // (L-0.5)*h, inclusive iff L is even (round-to-nearest, ties-to-even).
    // Store s*((L-0.5)*h-t)*2^33 and L parity. All division here happens
    // at elaboration. No floating-point hardware or per-pixel divide by s.
    typedef logic [255:0][17:0] table_t;
    function automatic table_t thresholds(input int scale);
        table_t lut;
        longint signed u, l;
        logic signed [16:0] delta;
        int shift;
        lut = '0;
        for (int k = 1; k <= scale; k++) begin
            u = 2*k - 1;
            shift = 24; // h = 2^-shift, with 24 <= shift <= 32
            while ((u << (shift-24)) <= 64'(scale)) shift++;
            l = ((u << (shift-1)) + 64'(scale) - 1) / 64'(scale);
            delta = 17'((((2*l - 1) * scale) << (32-shift)) - (u << 32));
            lut[k] = {delta, l[0]};
        end
        return lut;
    endfunction
    localparam table_t T8 = thresholds(255);
    localparam table_t T6 = thresholds(63);
    localparam table_t T5 = thresholds(31);

    logic [3:0][7:0] boundary, rounded;
    logic [3:0][17:0] correction;
    logic signed [97:0] distance_q [4];

    assign valid = v[10];
    assign empty = !(|v);
    assign advance = !valid || ready;
    assign pixel_addr = address[10];
    assign pixel = pack565 ? {16'b0, rounded[2][4:0], rounded[1][5:0],
                               rounded[0][4:0]} : rounded;

    always_ff @(posedge clk) begin
        if (rst) v <= '0;
        else if (advance) v <= {v[9:0], covered};
    end

    always_ff @(posedge clk) begin
        if (advance) begin
            if (v[8]) begin
                address[9] <= address[8];
                for (int c = 0; c < 4; c++) begin
                    logic upper;
                    logic [7:0] k;
                    // Choose the closest half-step. At the upper endpoint
                    // k wraps to zero and k-1 gives the saturated maximum.
                    upper = remainder[8][c] >= {9'b0, area, 31'b0};
                    k = quotient[8][c] + 8'(upper);
                    boundary[c] <= k;
                    correction[c] <= !pack565 ? T8[k] : (c == 1) ? T6[k] : T5[k];
                    distance_q[c] <= {1'b0, remainder[8][c][95:0], 1'b0} -
                                     (upper ? {1'b0, area, 33'b0} : 98'b0);
                end
            end
            if (v[9]) begin
                address[10] <= address[9];
                for (int c = 0; c < 4; c++) begin
                    logic signed [97:0] cut;
                    cut = $signed({1'b0, area}) * $signed(correction[c][17:1]);
                    rounded[c] <= boundary[c] - 8'(distance_q[c] < cut ||
                                   (distance_q[c] == cut && correction[c][0]));
                end
            end
        end
    end

    // D = area * 2^32, D < 2^96. 255*D + D/2 fits in 104 bits.
    always_ff @(posedge clk) begin
        if (advance) begin
            if (covered) begin
                address[0] <= addr;
                quotient[0] <= '0;
                for (int c = 0; c < 4; c++) begin
                    logic [103:0] n;
                    n = 104'(weighted[c]);
                    remainder[0][c] <= (pack565 ? ((c == 1) ? n << 6 : n << 5)
                                                : n << 8) - n + {9'b0, area, 31'b0};
                end
            end
            for (int i = 0; i < 8; i++) begin
                if (v[i]) begin
                    address[i+1] <= address[i];
                    for (int c = 0; c < 4; c++) begin
                        logic [103:0] divisor, r;
                        divisor = {8'b0, area, 32'b0} << (7-i);
                        r = remainder[i][c];
                        remainder[i+1][c] <= (r >= divisor) ? r - divisor : r;
                        quotient[i+1][c] <= {quotient[i][c][6:0], r >= divisor};
                    end
                end
            end
        end
    end
endmodule

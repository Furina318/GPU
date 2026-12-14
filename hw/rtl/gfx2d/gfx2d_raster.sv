// One triangle at a time. Setup normalizes edge signs once and computes
// initial color numerators and their x/y gradients. Scan uses additions only.
// The command registers and vertex buffer remain stable through done.
module gfx2d_raster (
    input  wire clk, rst, start,
    input  wire [31:0] vbuf [0:17],
    input  wire [15:0] width, height,
    input  wire [31:0] base, stride,
    input  wire rgb565, blend, clip_en,
    input  wire [15:0] scissor_x, scissor_y, scissor_w, scissor_h,
    output wire valid,
    input  wire ready,
    output wire [31:0] pixel_addr, pixel,
    output wire done
);
    typedef logic signed [31:0] coord_t;
    // Differences need 33 signed bits. A determinant in the Q16 coordinate
    // square has magnitude < 2^64, even when it straddles both extremes.
    typedef logic signed [64:0] edge_t;
    typedef enum logic [2:0] {IDLE, SETUP, GRADIENT, SCAN, DRAIN} state_t;
    state_t state;

    // Round FP32 to fixed point, ties away from zero, saturating at int32.
    function automatic coord_t coord(input logic [31:0] bits);
        int shift;
        logic [31:0] mant, mag;
        shift = int'(bits[30:23]) - 127 - 23 + 16;
        mant = {8'b0, 1'b1, bits[22:0]};
        if (shift > 7) return bits[31] ? 32'sh8000_0000 : 32'sh7fff_ffff;
        if (shift < -24) return '0;
        if (shift >= 0) mag = mant << shift;
        else mag = (mant + (32'd1 << (-shift-1))) >> (-shift);
        return bits[31] ? -$signed(mag) : $signed(mag);
    endfunction

    // Unsigned Q32 represents every FP32 color from 2^-9 to 1 exactly,
    // including all nonzero UNORM8 conversion thresholds.
    function automatic logic [32:0] color(input logic [31:0] bits);
        int shift;
        logic [32:0] mant;
        shift = int'(bits[30:23]) - 127 - 23 + 32;
        mant = {9'b0, 1'b1, bits[22:0]};
        if (bits[31] || shift < -24) return '0;
        if (shift >= 9) return 33'h1_0000_0000;
        if (shift >= 0) return mant << shift;
        return (mant + (33'd1 << (-shift-1))) >> (-shift);
    endfunction

    function automatic edge_t orient(input edge_t e, input logic reverse);
        return reverse ? -e : e;
    endfunction

    function automatic edge_t determinant(input coord_t ax, ay, bx, by, px, py);
        logic signed [32:0] dx, dy, sx, sy;
        dx = 33'(bx) - 33'(ax);
        dy = 33'(by) - 33'(ay);
        sx = 33'(px) - 33'(ax);
        sy = 33'(py) - 33'(ay);
        return dx * sy - dy * sx;
    endfunction

    coord_t x [3], y [3];
    logic [3:0][32:0] rgba [3];
    edge_t raw_area;
    logic [63:0] area;
    coord_t xmin, xmax, ymin, ymax, bx0, bx1, by0, by1, cx, cy;
    logic [31:0] first_addr;
    always_comb begin
        raw_area = determinant(x[0], y[0], x[1], y[1], x[2], y[2]);
        xmin = x[0];
        xmax = x[0];
        ymin = y[0];
        ymax = y[0];
        for (int i = 1; i < 3; i++) begin
            if (x[i] < xmin) xmin = x[i];
            if (x[i] > xmax) xmax = x[i];
            if (y[i] < ymin) ymin = y[i];
            if (y[i] > ymax) ymax = y[i];
        end
        // Inclusive bounds on pixel centers. Keep the arithmetic signed
        // through clipping, including wholly off-screen triangles.
        bx0 = (xmin >>> 16) + coord_t'(xmin[15:0] > 16'h8000);
        by0 = (ymin >>> 16) + coord_t'(ymin[15:0] > 16'h8000);
        bx1 = (xmax >>> 16) - coord_t'(xmax[15:0] < 16'h8000);
        by1 = (ymax >>> 16) - coord_t'(ymax[15:0] < 16'h8000);
        if (bx0 < 0) bx0 = 0;
        if (by0 < 0) by0 = 0;
        if (bx1 >= coord_t'(width))  bx1 = coord_t'(width) - 1;
        if (by1 >= coord_t'(height)) by1 = coord_t'(height) - 1;
        if (clip_en && scissor_w != 0 && scissor_h != 0) begin
            if (bx0 < coord_t'(scissor_x)) bx0 = coord_t'(scissor_x);
            if (by0 < coord_t'(scissor_y)) by0 = coord_t'(scissor_y);
            if (bx1 >= coord_t'(scissor_x) + coord_t'(scissor_w))
                bx1 = coord_t'(scissor_x) + coord_t'(scissor_w) - 1;
            if (by1 >= coord_t'(scissor_y) + coord_t'(scissor_h))
                by1 = coord_t'(scissor_y) + coord_t'(scissor_h) - 1;
        end
        cx = {bx0[15:0], 16'h8000};
        cy = {by0[15:0], 16'h8000};
        first_addr = base + by0 * stride + (bx0 << (rgb565 ? 1 : 2));
    end

    edge_t e [3], row_e [3], step_x [3], step_y [3];
    logic [2:0] top_left;
    logic covered;
    logic [15:0] px, py, left, right, bottom;
    logic [31:0] addr, row_addr;
    always_comb begin
        covered = (state == SCAN);
        for (int i = 0; i < 3; i++)
            if (e[i] < 0 || (e[i] == 0 && !top_left[i])) covered = 1'b0;
    end

    // Nine setup cycles share one signed multiplier per channel across
    // the three vertices and three coefficients. Addition modulo 2^97 is
    // exact at covered samples: 0 <= sum(e_i * c_i) <= area * 2^32.
    logic [1:0] vertex, coeff;
    logic [3:0][96:0] weighted, row_color, inc_x, inc_y, partial, total;
    always_comb begin
        edge_t weight;
        weight = (coeff == 0) ? step_x[vertex] :
                 (coeff == 1) ? step_y[vertex] : e[vertex];
        for (int c = 0; c < 4; c++) begin
            logic signed [96:0] product;
            product = weight * $signed({1'b0, rgba[vertex][c]});
            total[c] = product + ((vertex == 0) ? 97'd0 : partial[c]);
        end
    end

    wire advance, empty;
    gfx2d_interp u_interp (
        .clk, .rst, .area, .pack565(rgb565 && !blend), .weighted, .addr,
        .covered, .advance, .empty, .valid, .ready, .pixel_addr, .pixel
    );
    assign done = (state == DRAIN) && empty;

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
        end else begin
            unique case (state)
                IDLE: if (start) begin
                    for (int i = 0; i < 3; i++) begin
                        x[i] <= coord(vbuf[6*i]);
                        y[i] <= coord(vbuf[6*i+1]);
                        rgba[i] <= {color(vbuf[6*i+5]), color(vbuf[6*i+2]),
                                    color(vbuf[6*i+3]), color(vbuf[6*i+4])};
                    end
                    state <= SETUP;
                end
                SETUP: begin
                    if (raw_area == 0 || bx0 > bx1 || by0 > by1) begin
                        state <= DRAIN;
                    end else begin
                        area <= 64'(orient(raw_area, raw_area < 0));
                        for (int i = 0; i < 3; i++) begin
                            // Edge opposite vertex i, normalized without
                            // reordering its color. GFX §5.3 top-left rule.
                            logic [1:0] a, b;
                            edge_t dx, dy, initial_e;
                            a = 2'((i+1) % 3);
                            b = 2'((i+2) % 3);
                            dx = orient(edge_t'(x[b]) - edge_t'(x[a]), raw_area < 0);
                            dy = orient(edge_t'(y[b]) - edge_t'(y[a]), raw_area < 0);
                            initial_e = orient(determinant(x[a], y[a], x[b], y[b], cx, cy),
                                               raw_area < 0);
                            e[i] <= initial_e;
                            row_e[i] <= initial_e;
                            top_left[i] <= dy > 0 || (dy == 0 && dx < 0);
                            step_x[i] <= (-dy) <<< 16;
                            step_y[i] <= dx <<< 16;
                        end
                        left <= bx0[15:0];
                        right <= bx1[15:0];
                        bottom <= by1[15:0];
                        px <= bx0[15:0];
                        py <= by0[15:0];
                        addr <= first_addr;
                        row_addr <= first_addr;
                        vertex <= 0;
                        coeff <= 0;
                        state <= GRADIENT;
                    end
                end
                GRADIENT: begin
                    partial <= total;
                    if (vertex == 2) begin
                        vertex <= 0;
                        coeff <= coeff + 1'b1;
                        if (coeff == 0) inc_x <= total;
                        else if (coeff == 1) inc_y <= total;
                        else begin
                            weighted <= total;
                            row_color <= total;
                            state <= SCAN;
                        end
                    end else vertex <= vertex + 1'b1;
                end
                SCAN: if (advance) begin
                    if (px == right && py == bottom) begin
                        state <= DRAIN;
                    end else if (px == right) begin
                        px <= left;
                        py <= py + 1'b1;
                        addr <= row_addr + stride;
                        row_addr <= row_addr + stride;
                        for (int i = 0; i < 3; i++) begin
                            row_e[i] <= row_e[i] + step_y[i];
                            e[i] <= row_e[i] + step_y[i];
                        end
                        for (int c = 0; c < 4; c++) begin
                            row_color[c] <= row_color[c] + inc_y[c];
                            weighted[c] <= row_color[c] + inc_y[c];
                        end
                    end else begin
                        px <= px + 1'b1;
                        addr <= addr + (rgb565 ? 32'd2 : 32'd4);
                        for (int i = 0; i < 3; i++) e[i] <= e[i] + step_x[i];
                        for (int c = 0; c < 4; c++) weighted[c] <= weighted[c] + inc_x[c];
                    end
                end
                DRAIN: if (empty) state <= IDLE;
                default: state <= IDLE;
            endcase
        end
    end
endmodule

`include "defines.vh"

// Verification only. The real peripheral sees uncompressed GPU addresses.
module tiny_gpu_wrap (
    input wire clk, rst,
    output wire irq,
    input wire ram_we,
    input wire [31:0] ram_addr, ram_wdata,
    output wire [31:0] ram_rdata,
    output logic [31:0] ctr_b_rd_bytes, ctr_b_wr_bytes,
    output logic [31:0] ctr_a_line_writes, ctr_a_read_span,
    output logic [2:0] peak_a_reads,
    input wire h_awvalid, h_wvalid, h_bready, h_arvalid, h_rready,
    output wire h_awready, h_wready, h_bvalid, h_arready, h_rvalid,
    input wire [11:0] h_awaddr, h_araddr,
    input wire [31:0] h_wdata,
    input wire [3:0] h_wstrb,
    output wire [31:0] h_rdata,
    output wire [1:0] h_bresp, h_rresp
);
    wire fabric_rst;
    wire m_axi_a_arvalid, m_axi_a_rready, m_axi_a_awvalid;
    wire m_axi_a_wvalid, m_axi_a_wlast, m_axi_a_bready;
    wire m_axi_a_arready, m_axi_a_rvalid, m_axi_a_rlast;
    wire m_axi_a_awready, m_axi_a_wready, m_axi_a_bvalid;
    wire [31:0] m_axi_a_araddr, m_axi_a_awaddr;
    wire [7:0] m_axi_a_arlen, m_axi_a_awlen;
    wire [2:0] m_axi_a_arsize, m_axi_a_awsize;
    wire [1:0] m_axi_a_arburst, m_axi_a_awburst;
    wire [31:0] m_axi_a_wdata;
    wire [3:0] m_axi_a_wstrb;
    wire [31:0] m_axi_a_rdata;
    wire [1:0] m_axi_a_rresp, m_axi_a_bresp;

    wire m_axi_b_arvalid, m_axi_b_rready, m_axi_b_awvalid;
    wire m_axi_b_wvalid, m_axi_b_wlast, m_axi_b_bready;
    wire m_axi_b_arready, m_axi_b_rvalid, m_axi_b_rlast;
    wire m_axi_b_awready, m_axi_b_wready, m_axi_b_bvalid;
    wire [31:0] m_axi_b_araddr, m_axi_b_awaddr;
    wire [7:0] m_axi_b_arlen, m_axi_b_awlen;
    wire [2:0] m_axi_b_arsize, m_axi_b_awsize;
    wire [1:0] m_axi_b_arburst, m_axi_b_awburst;
    wire [63:0] m_axi_b_wdata;
    wire [7:0] m_axi_b_wstrb;
    wire [63:0] m_axi_b_rdata;
    wire [1:0] m_axi_b_rresp, m_axi_b_bresp;
`ifdef TINY_ZYNQ_TEST
    assign fabric_rst = dut.fabric_rst;
    tiny_zynq dut (
        .resetn(!rst),
`else
    tiny_gpu dut (
`endif
        .s_axi_awvalid(h_awvalid), .s_axi_awready(h_awready), .s_axi_awaddr(h_awaddr),
        .s_axi_wvalid(h_wvalid), .s_axi_wready(h_wready), .s_axi_wdata(h_wdata),
        .s_axi_wstrb(h_wstrb), .s_axi_bvalid(h_bvalid), .s_axi_bready(h_bready),
        .s_axi_bresp(h_bresp), .s_axi_arvalid(h_arvalid), .s_axi_arready(h_arready),
        .s_axi_araddr(h_araddr), .s_axi_rvalid(h_rvalid), .s_axi_rready(h_rready),
        .s_axi_rdata(h_rdata), .s_axi_rresp(h_rresp), .*
    );

    function automatic logic [31:0] loc_addr(input logic [31:0] a);
        if (a >= `DDR_BASE)                       loc_addr = 32'h0100_0000 + (a - `DDR_BASE);
`ifdef TINY_ZYNQ_TEST
        else if (a >= 32'h1800_0000) loc_addr = 32'h0100_0000 + (a - 32'h1800_0000);
`endif
        else if (a >= `FB_BASE)                   loc_addr = 32'h0010_0000 + (a - `FB_BASE);
        else if (a >= `SEM_BASE)                  loc_addr = 32'h0002_0000 + (a - `SEM_BASE);
        else if (a >= `CONST_BASE)                loc_addr = 32'h0001_0000 + (a - `CONST_BASE);
        else if (a >= `CMD_QUEUE_BASE)            loc_addr = 32'h0000_0000 + (a - `CMD_QUEUE_BASE);
        else                                      loc_addr = 32'h01F0_0000 + {12'h0, a[19:0]};
    endfunction
`ifdef TINY_ZYNQ_TEST
    // Check PS addresses before the test RAM truncates any high bits.
    always_ff @(posedge clk) if (!fabric_rst) begin
        if (m_axi_a_arvalid) begin
            assert (m_axi_a_araddr < 32'h20000000);
            assert (m_axi_a_arsize == 2 && m_axi_a_arburst == 1 && m_axi_a_araddr[1:0] == 0);
            assert (int'(m_axi_a_araddr[11:0]) + (int'(m_axi_a_arlen)+1)*4 <= 4096);
        end
        if (m_axi_a_awvalid) assert (m_axi_a_awaddr < 32'h20000000);
        if (m_axi_b_arvalid) begin
            assert (m_axi_b_araddr < 32'h20000000);
            assert (m_axi_b_arsize == 3 && m_axi_b_arburst == 1 && m_axi_b_araddr[2:0] == 0);
            assert (int'(m_axi_b_araddr[11:0]) + (int'(m_axi_b_arlen)+1)*8 <= 4096);
        end
        if (m_axi_b_awvalid) assert (m_axi_b_awaddr < 32'h20000000);
    end
`endif
    // Delay B read addresses so the 2D/GEMV arbiter must hold its grant.
    logic [1:0] phase;
    always_ff @(posedge clk) phase <= fabric_rst ? 0 : phase + 1'b1;
    wire read_slot = phase == 0;
    wire ram_arready;
    assign m_axi_b_arready = read_slot && ram_arready;
    assert property (@(posedge clk) disable iff (fabric_rst)
        m_axi_b_arvalid && !m_axi_b_arready |=> m_axi_b_arvalid &&
            $stable({m_axi_b_araddr, m_axi_b_arlen, m_axi_b_arsize, m_axi_b_arburst}));

    // Model four ordered AR slots in front of the single-port RAM.
    // Only the latency benchmark page adds 24 clocks per request. All
    // four timers run concurrently, including behind a stalled R channel.
    logic [1:0] rd_head, rd_tail;
    logic [2:0] rd_count, in_flight;
    logic [31:0] rd_addr [4];
    logic [7:0] rd_len [4];
    logic [4:0] delay_q [4];
    wire ram_a_ready;
    wire offer = |rd_count && delay_q[rd_head] == 0;
    wire pop = offer && ram_a_ready;
    assign m_axi_a_arready = rd_count < 4;
    wire push = m_axi_a_arvalid && m_axi_a_arready;
    wire finish = m_axi_a_rvalid && m_axi_a_rready && m_axi_a_rlast;
    wire measured = m_axi_a_araddr[31:12] == 20'h1000a;
    logic measuring;
    logic [2:0] finished;
    always_ff @(posedge clk) begin
        if (fabric_rst) begin
            rd_head <= 0;
            rd_tail <= 0;
            rd_count <= 0;
            in_flight <= 0;
            peak_a_reads <= 0;
            measuring <= 0;
            finished <= 0;
            ctr_a_read_span <= 0;
        end else begin
            assert (in_flight <= 4);
            assert (!finish || in_flight != 0);
            rd_count <= rd_count + 3'(push) - 3'(pop);
            in_flight <= in_flight + 3'(push) - 3'(finish);
            for (int i=0; i<4; i++)
                if (delay_q[i] != 0) delay_q[i] <= delay_q[i] - 1'b1;
            if (pop) rd_head <= rd_head + 1'b1;
            if (push) begin
                rd_addr[rd_tail] <= m_axi_a_araddr;
                rd_len[rd_tail] <= m_axi_a_arlen;
                delay_q[rd_tail] <= measured ? 24 : 0;
                rd_tail <= rd_tail + 1'b1;
                if (measured) measuring <= 1;
            end
            if (measuring) begin
                if (peak_a_reads < in_flight) peak_a_reads <= in_flight;
                ctr_a_read_span <= ctr_a_read_span + 1;
                if (finish) begin
                    finished <= finished + 1'b1;
                    if (finished == 3) measuring <= 0;
                end
            end
        end
    end
    assert property (@(posedge clk) disable iff (fabric_rst)
        m_axi_a_arvalid && !m_axi_a_arready |=> m_axi_a_arvalid &&
            $stable({m_axi_a_araddr, m_axi_a_arlen, m_axi_a_arsize, m_axi_a_arburst}));

    // Wait for WVALID before accepting AW on either port.
    wire ready_a, ready_b;
    assign m_axi_a_awready = ready_a && m_axi_a_wvalid;
    assign m_axi_b_awready = ready_b && m_axi_b_wvalid;
    /* verilator lint_off PINCONNECTEMPTY */
    axi_ram_dual #(.DEPTH_WORDS(1<<22)) ram (
        .clk, .rst(fabric_rst),
        .a_arvalid(offer), .a_arready(ram_a_ready), .a_araddr(loc_addr(rd_addr[rd_head])),
        .a_arlen(rd_len[rd_head]), .a_rvalid(m_axi_a_rvalid), .a_rready(m_axi_a_rready),
        .a_rdata(m_axi_a_rdata), .a_rresp(m_axi_a_rresp), .a_rlast(m_axi_a_rlast),
        .a_awvalid(m_axi_a_awvalid && m_axi_a_wvalid), .a_awready(ready_a),
        .a_awaddr(loc_addr(m_axi_a_awaddr)), .a_awlen(m_axi_a_awlen),
        .a_wvalid(m_axi_a_wvalid), .a_wready(m_axi_a_wready), .a_wdata(m_axi_a_wdata),
        .a_wstrb(m_axi_a_wstrb), .a_wlast(m_axi_a_wlast), .a_bvalid(m_axi_a_bvalid),
        .a_bready(m_axi_a_bready), .a_bresp(m_axi_a_bresp),
        .b_arvalid(m_axi_b_arvalid && read_slot), .b_arready(ram_arready), .b_araddr(loc_addr(m_axi_b_araddr)),
        .b_arlen(m_axi_b_arlen), .b_rvalid(m_axi_b_rvalid), .b_rready(m_axi_b_rready),
        .b_rdata(m_axi_b_rdata), .b_rresp(m_axi_b_rresp), .b_rlast(m_axi_b_rlast),
        .b_awvalid(m_axi_b_awvalid && m_axi_b_wvalid), .b_awready(ready_b),
        .b_awaddr(loc_addr(m_axi_b_awaddr)), .b_awlen(m_axi_b_awlen),
        .b_wvalid(m_axi_b_wvalid), .b_wready(m_axi_b_wready), .b_wdata(m_axi_b_wdata),
        .b_wstrb(m_axi_b_wstrb), .b_wlast(m_axi_b_wlast), .b_bvalid(m_axi_b_bvalid),
        .b_bready(m_axi_b_bready), .b_bresp(m_axi_b_bresp),
        .stat_a_ar_cnt(), .stat_a_aw_cnt(), .stat_b_ar_cnt(), .stat_b_aw_cnt(),
        .host_we(ram_we), .host_addr(loc_addr(ram_addr)),
        .host_wdata(ram_wdata), .host_rdata(ram_rdata)
    );
    /* verilator lint_on PINCONNECTEMPTY */
    always_ff @(posedge clk) begin
        if (fabric_rst) begin
            ctr_b_rd_bytes <= 0;
            ctr_b_wr_bytes <= 0;
            ctr_a_line_writes <= 0;
        end else begin
            // CP and GEMM write single words. SM writes are eight-beat bursts.
            if (m_axi_a_awvalid && m_axi_a_awready && m_axi_a_awlen == 7)
                ctr_a_line_writes <= ctr_a_line_writes + 1;
            if (m_axi_b_rvalid && m_axi_b_rready) ctr_b_rd_bytes <= ctr_b_rd_bytes + 8;
            if (m_axi_b_wvalid && m_axi_b_wready)
                ctr_b_wr_bytes <= ctr_b_wr_bytes + $countones(m_axi_b_wstrb);
        end
    end
endmodule

// Ordered reads and a single write transaction. Addresses on the incoming
// side are GPU byte addresses. The PS side uses reserved physical memory.
// All incoming bursts are aligned INCR bursts confined to one 4 KiB page.
module tiny_window #(parameter DATA_W = 32, parameter READ_LIMIT = 1) (
    input wire clk, rst,
    input wire arvalid, output wire arready,
    input wire [31:0] araddr, input wire [7:0] arlen,
    output wire rvalid, input wire rready, output wire rlast,
    output wire [DATA_W-1:0] rdata, output wire [1:0] rresp,
    input wire awvalid, output wire awready,
    input wire [31:0] awaddr, input wire [7:0] awlen,
    input wire wvalid, output wire wready, input wire wlast,
    output wire bvalid, input wire bready, output wire [1:0] bresp,

    output wire m_arvalid, input wire m_arready,
    output wire [31:0] m_araddr, output wire [7:0] m_arlen,
    input wire m_rvalid, output wire m_rready, input wire m_rlast,
    input wire [DATA_W-1:0] m_rdata, input wire [1:0] m_rresp,
    output wire m_awvalid, input wire m_awready,
    output wire [31:0] m_awaddr, output wire [7:0] m_awlen,
    output wire m_wvalid, input wire m_wready,
    input wire m_bvalid, output wire m_bready, input wire [1:0] m_bresp
);
    function allowed;
        input [31:0] addr;
        begin
            allowed = (addr >= 32'h01000000 && addr < 32'h01001000) ||
                      (addr >= 32'h02000000 && addr < 32'h02008000) ||
                      (addr >= 32'h03000000 && addr < 32'h04000000) ||
                      (addr >= 32'h10000000 && addr < 32'h18000000) ||
                      (addr >= 32'h80000000 && addr < 32'h88000000);
        end
    endfunction
    function [31:0] physical;
        input [31:0] addr;
        begin
            physical = addr[31] ? {5'b00011,addr[26:0]} : addr;
        end
    endfunction

    // Complete an invalid read locally with the requested number of beats.
    reg [2:0] reads;
    reg bad_read;
    wire reading = |reads;
    wire legal = allowed(araddr);
    // Local DECERR must neither overtake older reads nor be overtaken.
    wire room = !bad_read && (legal ? reads < READ_LIMIT[2:0] : !reading);
    reg [7:0] remaining;
    assign m_arvalid = room && arvalid && legal;
    assign arready = room && (!legal || m_arready);
    assign m_araddr = physical(araddr);
    assign m_arlen = arlen;
    assign m_rready = reading && !bad_read && rready;
    assign rvalid = reading && (bad_read || m_rvalid);
    assign rdata = bad_read ? 0 : m_rdata;
    assign rresp = bad_read ? 2'b11 : m_rresp;
    assign rlast = bad_read ? remaining == 0 : m_rlast;
    wire push = arvalid && arready;
    wire pop = rvalid && rready && rlast;
    always @(posedge clk) begin
        if (rst) begin
            reads <= 0;
            bad_read <= 0;
        end else begin
            case ({push,pop})
                2'b10: reads <= reads + 1'b1;
                2'b01: reads <= reads - 1'b1;
                default: reads <= reads;
            endcase
            if (push && !legal) begin
                bad_read <= 1;
                remaining <= arlen;
            end else if (bad_read && rready) begin
                remaining <= remaining - 1'b1;
                if (rlast) bad_read <= 0;
            end
        end
    end

    // Capture AW independently of W. The PS may take W before AW.
    reg writing, bad_write, send_aw, data_done;
    reg [31:0] address;
    reg [7:0] length;
    assign awready = !writing;
    assign m_awaddr = address;
    assign m_awlen = length;
    assign m_awvalid = send_aw;
    assign m_wvalid = writing && !bad_write && !data_done && wvalid;
    assign wready = writing && !data_done && (bad_write || m_wready);
    assign bvalid = writing && data_done && (bad_write || m_bvalid);
    assign bresp = bad_write ? 2'b11 : m_bresp;
    assign m_bready = writing && data_done && !bad_write && bready;
    always @(posedge clk) begin
        if (rst) begin
            writing <= 0;
            send_aw <= 0;
        end else if (awvalid && awready) begin
            writing <= 1;
            bad_write <= !allowed(awaddr);
            send_aw <= allowed(awaddr);
            address <= physical(awaddr);
            length <= awlen;
            data_done <= 0;
        end else begin
            if (send_aw && m_awready) send_aw <= 0;
            if (wvalid && wready && wlast) data_done <= 1;
            if (bvalid && bready) writing <= 0;
        end
    end
endmodule

// Verilog module reference for Vivado IP Integrator. Keep all buses on FCLK0.
module tiny_zynq (
`ifdef TINY_VIDEO
    output wire [3:0] video_p, video_n,
`endif
    (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 CLK CLK" *)
    (* X_INTERFACE_PARAMETER = "XIL_INTERFACENAME CLK, ASSOCIATED_BUSIF S_AXI:M_AXI_A:M_AXI_B, ASSOCIATED_RESET resetn" *)
    input wire clk,
    (* X_INTERFACE_INFO = "xilinx.com:signal:reset:1.0 RST RST" *)
    (* X_INTERFACE_PARAMETER = "XIL_INTERFACENAME RST, POLARITY ACTIVE_LOW" *)
    input wire resetn,
    (* X_INTERFACE_INFO = "xilinx.com:signal:interrupt:1.0 IRQ INTERRUPT" *)
    (* X_INTERFACE_PARAMETER = "XIL_INTERFACENAME IRQ, SENSITIVITY LEVEL_HIGH" *)
    output wire irq,
    (* X_INTERFACE_PARAMETER = "XIL_INTERFACENAME S_AXI, PROTOCOL AXI4LITE, DATA_WIDTH 32, ADDR_WIDTH 12, HAS_PROT 0, HAS_CACHE 0, HAS_LOCK 0, HAS_QOS 0, HAS_REGION 0, NUM_READ_OUTSTANDING 1, NUM_WRITE_OUTSTANDING 1" *)
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI AWVALID" *)
    input wire s_axi_awvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI AWREADY" *)
    output wire s_axi_awready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI AWADDR" *)
    input wire [11:0] s_axi_awaddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI WVALID" *)
    input wire s_axi_wvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI WREADY" *)
    output wire s_axi_wready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI WDATA" *)
    input wire [31:0] s_axi_wdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI WSTRB" *)
    input wire [3:0] s_axi_wstrb,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI BVALID" *)
    output wire s_axi_bvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI BREADY" *)
    input wire s_axi_bready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI BRESP" *)
    output wire [1:0] s_axi_bresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI ARVALID" *)
    input wire s_axi_arvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI ARREADY" *)
    output wire s_axi_arready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI ARADDR" *)
    input wire [11:0] s_axi_araddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI RVALID" *)
    output wire s_axi_rvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI RREADY" *)
    input wire s_axi_rready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI RDATA" *)
    output wire [31:0] s_axi_rdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 S_AXI RRESP" *)
    output wire [1:0] s_axi_rresp,
    (* X_INTERFACE_PARAMETER = "XIL_INTERFACENAME M_AXI_A, PROTOCOL AXI4, DATA_WIDTH 32, ADDR_WIDTH 32, HAS_PROT 0, HAS_CACHE 0, HAS_LOCK 0, HAS_QOS 0, HAS_REGION 0, NUM_READ_OUTSTANDING 4, NUM_WRITE_OUTSTANDING 1" *)
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A AWVALID" *)
    output wire m_axi_a_awvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A AWREADY" *)
    input wire m_axi_a_awready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A AWADDR" *)
    output wire [31:0] m_axi_a_awaddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A AWLEN" *)
    output wire [7:0] m_axi_a_awlen,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A AWSIZE" *)
    output wire [2:0] m_axi_a_awsize,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A AWBURST" *)
    output wire [1:0] m_axi_a_awburst,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A WVALID" *)
    output wire m_axi_a_wvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A WREADY" *)
    input wire m_axi_a_wready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A WDATA" *)
    output wire [31:0] m_axi_a_wdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A WSTRB" *)
    output wire [3:0] m_axi_a_wstrb,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A WLAST" *)
    output wire m_axi_a_wlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A BVALID" *)
    input wire m_axi_a_bvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A BREADY" *)
    output wire m_axi_a_bready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A BRESP" *)
    input wire [1:0] m_axi_a_bresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A ARVALID" *)
    output wire m_axi_a_arvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A ARREADY" *)
    input wire m_axi_a_arready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A ARADDR" *)
    output wire [31:0] m_axi_a_araddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A ARLEN" *)
    output wire [7:0] m_axi_a_arlen,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A ARSIZE" *)
    output wire [2:0] m_axi_a_arsize,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A ARBURST" *)
    output wire [1:0] m_axi_a_arburst,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A RVALID" *)
    input wire m_axi_a_rvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A RREADY" *)
    output wire m_axi_a_rready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A RDATA" *)
    input wire [31:0] m_axi_a_rdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A RRESP" *)
    input wire [1:0] m_axi_a_rresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_A RLAST" *)
    input wire m_axi_a_rlast,
    (* X_INTERFACE_PARAMETER = "XIL_INTERFACENAME M_AXI_B, PROTOCOL AXI4, DATA_WIDTH 64, ADDR_WIDTH 32, HAS_PROT 0, HAS_CACHE 0, HAS_LOCK 0, HAS_QOS 0, HAS_REGION 0, NUM_READ_OUTSTANDING 1, NUM_WRITE_OUTSTANDING 1" *)
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B AWVALID" *)
    output wire m_axi_b_awvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B AWREADY" *)
    input wire m_axi_b_awready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B AWADDR" *)
    output wire [31:0] m_axi_b_awaddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B AWLEN" *)
    output wire [7:0] m_axi_b_awlen,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B AWSIZE" *)
    output wire [2:0] m_axi_b_awsize,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B AWBURST" *)
    output wire [1:0] m_axi_b_awburst,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B WVALID" *)
    output wire m_axi_b_wvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B WREADY" *)
    input wire m_axi_b_wready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B WDATA" *)
    output wire [63:0] m_axi_b_wdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B WSTRB" *)
    output wire [7:0] m_axi_b_wstrb,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B WLAST" *)
    output wire m_axi_b_wlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B BVALID" *)
    input wire m_axi_b_bvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B BREADY" *)
    output wire m_axi_b_bready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B BRESP" *)
    input wire [1:0] m_axi_b_bresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B ARVALID" *)
    output wire m_axi_b_arvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B ARREADY" *)
    input wire m_axi_b_arready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B ARADDR" *)
    output wire [31:0] m_axi_b_araddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B ARLEN" *)
    output wire [7:0] m_axi_b_arlen,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B ARSIZE" *)
    output wire [2:0] m_axi_b_arsize,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B ARBURST" *)
    output wire [1:0] m_axi_b_arburst,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B RVALID" *)
    input wire m_axi_b_rvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B RREADY" *)
    output wire m_axi_b_rready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B RDATA" *)
    input wire [63:0] m_axi_b_rdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B RRESP" *)
    input wire [1:0] m_axi_b_rresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 M_AXI_B RLAST" *)
    input wire m_axi_b_rlast
);
    wire fabric_rst;
    wire gpu_m_axi_a_awvalid;
    wire gpu_m_axi_a_awready;
    wire [31:0] gpu_m_axi_a_awaddr;
    wire [7:0] gpu_m_axi_a_awlen;
    wire gpu_m_axi_a_wvalid;
    wire gpu_m_axi_a_wready;
    wire gpu_m_axi_a_bvalid;
    wire gpu_m_axi_a_bready;
    wire [1:0] gpu_m_axi_a_bresp;
    wire gpu_m_axi_a_arvalid;
    wire gpu_m_axi_a_arready;
    wire [31:0] gpu_m_axi_a_araddr;
    wire [7:0] gpu_m_axi_a_arlen;
    wire gpu_m_axi_a_rvalid;
    wire gpu_m_axi_a_rready;
    wire [31:0] gpu_m_axi_a_rdata;
    wire [1:0] gpu_m_axi_a_rresp;
    wire gpu_m_axi_a_rlast;
    wire gpu_m_axi_b_awvalid;
    wire gpu_m_axi_b_awready;
    wire [31:0] gpu_m_axi_b_awaddr;
    wire [7:0] gpu_m_axi_b_awlen;
    wire gpu_m_axi_b_wvalid;
    wire gpu_m_axi_b_wready;
    wire gpu_m_axi_b_bvalid;
    wire gpu_m_axi_b_bready;
    wire [1:0] gpu_m_axi_b_bresp;
    wire gpu_m_axi_b_arvalid;
    wire gpu_m_axi_b_arready;
    wire [31:0] gpu_m_axi_b_araddr;
    wire [7:0] gpu_m_axi_b_arlen;
    wire gpu_m_axi_b_rvalid;
    wire gpu_m_axi_b_rready;
    wire [63:0] gpu_m_axi_b_rdata;
    wire [1:0] gpu_m_axi_b_rresp;
    wire gpu_m_axi_b_rlast;

    tiny_gpu gpu (
        .clk(clk), .rst(!resetn), .irq(irq), .fabric_rst(fabric_rst),
        .s_axi_awvalid(s_axi_awvalid),
        .s_axi_awready(s_axi_awready),
        .s_axi_awaddr(s_axi_awaddr),
        .s_axi_wvalid(s_axi_wvalid),
        .s_axi_wready(s_axi_wready),
        .s_axi_wdata(s_axi_wdata),
        .s_axi_wstrb(s_axi_wstrb),
        .s_axi_bvalid(s_axi_bvalid),
        .s_axi_bready(s_axi_bready),
        .s_axi_bresp(s_axi_bresp),
        .s_axi_arvalid(s_axi_arvalid),
        .s_axi_arready(s_axi_arready),
        .s_axi_araddr(s_axi_araddr),
        .s_axi_rvalid(s_axi_rvalid),
        .s_axi_rready(s_axi_rready),
        .s_axi_rdata(s_axi_rdata),
        .s_axi_rresp(s_axi_rresp),
        .m_axi_a_awvalid(gpu_m_axi_a_awvalid),
        .m_axi_a_awready(gpu_m_axi_a_awready),
        .m_axi_a_awaddr(gpu_m_axi_a_awaddr),
        .m_axi_a_awlen(gpu_m_axi_a_awlen),
        .m_axi_a_awsize(m_axi_a_awsize),
        .m_axi_a_awburst(m_axi_a_awburst),
        .m_axi_a_wvalid(gpu_m_axi_a_wvalid),
        .m_axi_a_wready(gpu_m_axi_a_wready),
        .m_axi_a_wdata(m_axi_a_wdata),
        .m_axi_a_wstrb(m_axi_a_wstrb),
        .m_axi_a_wlast(m_axi_a_wlast),
        .m_axi_a_bvalid(gpu_m_axi_a_bvalid),
        .m_axi_a_bready(gpu_m_axi_a_bready),
        .m_axi_a_bresp(gpu_m_axi_a_bresp),
        .m_axi_a_arvalid(gpu_m_axi_a_arvalid),
        .m_axi_a_arready(gpu_m_axi_a_arready),
        .m_axi_a_araddr(gpu_m_axi_a_araddr),
        .m_axi_a_arlen(gpu_m_axi_a_arlen),
        .m_axi_a_arsize(m_axi_a_arsize),
        .m_axi_a_arburst(m_axi_a_arburst),
        .m_axi_a_rvalid(gpu_m_axi_a_rvalid),
        .m_axi_a_rready(gpu_m_axi_a_rready),
        .m_axi_a_rdata(gpu_m_axi_a_rdata),
        .m_axi_a_rresp(gpu_m_axi_a_rresp),
        .m_axi_a_rlast(gpu_m_axi_a_rlast),
        .m_axi_b_awvalid(gpu_m_axi_b_awvalid),
        .m_axi_b_awready(gpu_m_axi_b_awready),
        .m_axi_b_awaddr(gpu_m_axi_b_awaddr),
        .m_axi_b_awlen(gpu_m_axi_b_awlen),
        .m_axi_b_awsize(m_axi_b_awsize),
        .m_axi_b_awburst(m_axi_b_awburst),
        .m_axi_b_wvalid(gpu_m_axi_b_wvalid),
        .m_axi_b_wready(gpu_m_axi_b_wready),
        .m_axi_b_wdata(m_axi_b_wdata),
        .m_axi_b_wstrb(m_axi_b_wstrb),
        .m_axi_b_wlast(m_axi_b_wlast),
        .m_axi_b_bvalid(gpu_m_axi_b_bvalid),
        .m_axi_b_bready(gpu_m_axi_b_bready),
        .m_axi_b_bresp(gpu_m_axi_b_bresp),
        .m_axi_b_arvalid(gpu_m_axi_b_arvalid),
        .m_axi_b_arready(gpu_m_axi_b_arready),
        .m_axi_b_araddr(gpu_m_axi_b_araddr),
        .m_axi_b_arlen(gpu_m_axi_b_arlen),
        .m_axi_b_arsize(m_axi_b_arsize),
        .m_axi_b_arburst(m_axi_b_arburst),
        .m_axi_b_rvalid(gpu_m_axi_b_rvalid),
        .m_axi_b_rready(gpu_m_axi_b_rready),
        .m_axi_b_rdata(gpu_m_axi_b_rdata),
        .m_axi_b_rresp(gpu_m_axi_b_rresp),
        .m_axi_b_rlast(gpu_m_axi_b_rlast)
    );

    tiny_window #(.DATA_W(32), .READ_LIMIT(4)) window_a (
        .clk(clk), .rst(fabric_rst),
        .m_awvalid(m_axi_a_awvalid),
        .awvalid(gpu_m_axi_a_awvalid),
        .m_awready(m_axi_a_awready),
        .awready(gpu_m_axi_a_awready),
        .m_awaddr(m_axi_a_awaddr),
        .awaddr(gpu_m_axi_a_awaddr),
        .m_awlen(m_axi_a_awlen),
        .awlen(gpu_m_axi_a_awlen),
        .m_wvalid(m_axi_a_wvalid),
        .wvalid(gpu_m_axi_a_wvalid),
        .m_wready(m_axi_a_wready),
        .wready(gpu_m_axi_a_wready),
        .wlast(m_axi_a_wlast),
        .m_bvalid(m_axi_a_bvalid),
        .bvalid(gpu_m_axi_a_bvalid),
        .m_bready(m_axi_a_bready),
        .bready(gpu_m_axi_a_bready),
        .m_bresp(m_axi_a_bresp),
        .bresp(gpu_m_axi_a_bresp),
        .m_arvalid(m_axi_a_arvalid),
        .arvalid(gpu_m_axi_a_arvalid),
        .m_arready(m_axi_a_arready),
        .arready(gpu_m_axi_a_arready),
        .m_araddr(m_axi_a_araddr),
        .araddr(gpu_m_axi_a_araddr),
        .m_arlen(m_axi_a_arlen),
        .arlen(gpu_m_axi_a_arlen),
        .m_rvalid(m_axi_a_rvalid),
        .rvalid(gpu_m_axi_a_rvalid),
        .m_rready(m_axi_a_rready),
        .rready(gpu_m_axi_a_rready),
        .m_rdata(m_axi_a_rdata),
        .rdata(gpu_m_axi_a_rdata),
        .m_rresp(m_axi_a_rresp),
        .rresp(gpu_m_axi_a_rresp),
        .m_rlast(m_axi_a_rlast),
        .rlast(gpu_m_axi_a_rlast)
    );
    tiny_window #(.DATA_W(64)) window_b (
        .clk(clk), .rst(fabric_rst),
        .m_awvalid(m_axi_b_awvalid),
        .awvalid(gpu_m_axi_b_awvalid),
        .m_awready(m_axi_b_awready),
        .awready(gpu_m_axi_b_awready),
        .m_awaddr(m_axi_b_awaddr),
        .awaddr(gpu_m_axi_b_awaddr),
        .m_awlen(m_axi_b_awlen),
        .awlen(gpu_m_axi_b_awlen),
        .m_wvalid(m_axi_b_wvalid),
        .wvalid(gpu_m_axi_b_wvalid),
        .m_wready(m_axi_b_wready),
        .wready(gpu_m_axi_b_wready),
        .wlast(m_axi_b_wlast),
        .m_bvalid(m_axi_b_bvalid),
        .bvalid(gpu_m_axi_b_bvalid),
        .m_bready(m_axi_b_bready),
        .bready(gpu_m_axi_b_bready),
        .m_bresp(m_axi_b_bresp),
        .bresp(gpu_m_axi_b_bresp),
        .m_arvalid(m_axi_b_arvalid),
        .arvalid(gpu_m_axi_b_arvalid),
        .m_arready(m_axi_b_arready),
        .arready(gpu_m_axi_b_arready),
        .m_araddr(m_axi_b_araddr),
        .araddr(gpu_m_axi_b_araddr),
        .m_arlen(m_axi_b_arlen),
        .arlen(gpu_m_axi_b_arlen),
        .m_rvalid(m_axi_b_rvalid),
        .rvalid(gpu_m_axi_b_rvalid),
        .m_rready(m_axi_b_rready),
        .rready(gpu_m_axi_b_rready),
        .m_rdata(m_axi_b_rdata),
        .rdata(gpu_m_axi_b_rdata),
        .m_rresp(m_axi_b_rresp),
        .rresp(gpu_m_axi_b_rresp),
        .m_rlast(m_axi_b_rlast),
        .rlast(gpu_m_axi_b_rlast)
    );
`ifdef TINY_VIDEO
    tiny_hdmi video(
        .clk(clk), .resetn(resetn),
        .aw(gpu_m_axi_a_awvalid && gpu_m_axi_a_awready),
        .addr(gpu_m_axi_a_awaddr),
        .beat(gpu_m_axi_a_wvalid && gpu_m_axi_a_wready),
        .last(m_axi_a_wlast), .strb(m_axi_a_wstrb), .data(m_axi_a_wdata),
        .video_p(video_p), .video_n(video_n));
`endif
endmodule

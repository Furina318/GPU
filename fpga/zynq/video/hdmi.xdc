# Navigator Zynq FPGA guide V2.0, section 3.2, HDMI pin table.
# Negative mates are selected by the differential output buffers.
set_property PACKAGE_PIN G19 [get_ports {video_p[0]}]
set_property PACKAGE_PIN K19 [get_ports {video_p[1]}]
set_property PACKAGE_PIN J20 [get_ports {video_p[2]}]
set_property PACKAGE_PIN J18 [get_ports {video_p[3]}]
set_property IOSTANDARD TMDS_33 [get_ports {video_p[*] video_n[*]}]

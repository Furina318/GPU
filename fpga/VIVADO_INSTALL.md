# 领航者 7020 上板准备

适用于 VMware 中的 Ubuntu 22.04.3 x86-64。推荐 Vivado ML Standard 2024.1，该版本支持 [Ubuntu 22.04.3](https://docs.amd.com/r/2024.1-English/ug973-vivado-release-notes-install-license/Supported-Operating-Systems) 和 [XC7Z020](https://docs.amd.com/r/2024.1-English/ug973-vivado-release-notes-install-license/Supported-Devices)，Standard 版无需单独购买许可证。

## 1. 准备磁盘空间

建议安装前留出 80–100 GB 可用空间，方便后续综合和布局布线。[一份 2024.1 Linux 安装示例](https://people-ece.vse.gmu.edu/coursewebpages/ECE/ECE545/F24/resources/Vivado_Installation_Linux.pdf#page=4) 勾选了 Zynq-7000 和 Artix-7，显示下载 13.52 GB、需要 57.82 GB 磁盘空间。只选 Zynq-7000 时，以安装器的 Disk Space Required 为准。

这台虚拟机原先的虚拟硬盘总容量为 50 GiB。建议先备份虚拟机，确认宿主机有足够的空闲空间，完全关机，在 VMware 的虚拟机设置中选择硬盘 → 扩展，将总容量调到 150 GB。启动 Ubuntu 后检查磁盘和根分区。

```bash
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS
findmnt -no SOURCE,FSTYPE /
df -h /
```

如果可用空间已经足够，直接进入第 2 步。只有当 `sda` 已扩容、根分区仍是 `/dev/sda3`、文件系统为 ext4、分区 3 位于磁盘末尾且后方有新空闲空间时，才按下列步骤继续。若设备名、分区布局或文件系统不同，停下核对。

```bash
sudo apt update
sudo apt install cloud-guest-utils
sudo growpart -N /dev/sda 3
```

确认预览显示分区 3 起始扇区不变、容量变大，再运行下列命令。任一步报错就暂停，先检查输出。参见 [Ubuntu growpart 手册](https://manpages.ubuntu.com/manpages/jammy/man1/growpart.1.html)。

```bash
sudo growpart /dev/sda 3 && sudo resize2fs /dev/sda3
df -h /
```

## 2. 下载并安装 Vivado

在 Ubuntu 图形桌面打开终端，准备兼容库和当前用户可写的安装目录。

```bash
sudo apt update
sudo apt install libtinfo5 libncurses5
mkdir -p "$HOME/Xilinx"
```

打开 [AMD 2024.1 下载页](https://www.amd.com/en/support/downloads/adaptive-socs-and-fpgas/development-tools/2024-1.html)，选择 Linux Self Extracting Web Installer（291.61 MB）。登录 AMD 账号，保存到 `~/Downloads`。核对下载页提供的校验信息，将下载的安装器重命名为 `vivado-2024.1.bin`。

```bash
cd "$HOME/Downloads"
chmod u+x vivado-2024.1.bin
./vivado-2024.1.bin
```

1. 登录后选择 **Download and Install Now → Vivado → Vivado ML Standard**。
2. 在器件列表中仅勾选 **SoCs → Zynq-7000**，保留安装器自动要求的依赖。先做 PL 逻辑与 JTAG 调试时可跳过 Vitis Embedded Development、DocNav 和其他器件系列。要开发 ARM 端程序时再添加 Vitis Embedded。
3. 安装根目录填 `/home/qing/Xilinx`。核对剩余空间与安装摘要，阅读并接受适用协议，开始安装。若提示缺库，参考 [AMD 依赖库说明](https://docs.amd.com/r/2024.1-English/ug973-vivado-release-notes-install-license/Checking-Required-Libraries)。

## 3. 安装 JTAG 驱动

按 [AMD Linux 电缆驱动说明](https://docs.amd.com/r/2024.1-English/ug973-vivado-release-notes-install-license/Install-Cable-Drivers)，完成 Vivado 安装后在 Bash 中执行一次。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
vivado -version
(
  cd "$XILINX_VIVADO/data/xicom/cable_drivers/lin64/install_script/install_drivers" &&
  sudo ./install_drivers
)
sudo udevadm control --reload-rules
```

重新插拔下载器的 USB 线，在 VMware 中将 Digilent USB Device 连接到 Ubuntu。若要按 JTAG 模式启动，先关闭板卡电源，按[领航者硬件指南](https://www.openedv.com/thread-331198-1-1.html)将 BOOT 开关 1、2 均拨到 ON，接好 JTAG 排线和板卡电源后上电。

## 4. 验证下载器和芯片

用普通用户执行以下检查。脚本会查找本机这只 Digilent 下载器的当前节点，尝试以读写模式打开后立即关闭，不发送数据。

```bash
lsusb -d 0403:6014
python3 - <<'PY'
import os
from pathlib import Path

for path in Path('/sys/bus/usb/devices').glob('*/serial'):
    if path.read_text().strip() != 'C305B665ABCD':
        continue
    bus = int((path.parent / 'busnum').read_text())
    dev = int((path.parent / 'devnum').read_text())
    node = f'/dev/bus/usb/{bus:03d}/{dev:03d}'
    print(node)
    os.close(os.open(node, os.O_RDWR))
    print('USB 读写权限正常')
    break
else:
    print('未找到这只下载器，请检查 VMware USB 直通')
PY
```

若报 `Permission denied`，先检查驱动脚本是否成功完成，再确认已重新插拔并连接到虚拟机。普通用户能打开 USB 节点后，启动 Vivado。

```bash
source "$HOME/Xilinx/Vivado/2024.1/settings64.sh"
vivado
```

选择 **Open Hardware Manager → Open Target → Auto Connect**。出现 `xc7z020` 或 `xc7z020_1` 才确认 JTAG 能访问芯片。若只看到下载器，检查底板电源、排线方向和启动设置。扫描不需要工程或 bitstream。

首次下载可用[正点原子领航者资料盘](https://www.openedv.com/docs/boards/fpga/zdyz_linhanz%28V2%29.html)中与板卡版本匹配的 7020 LED 例程。在例程工程中执行 **Generate Bitstream**，右键目标器件，选择 **Program Device** 并载入生成的 `.bit`。确认 DONE 指示灯和例程 LED 状态。此操作会替换当前 PL 配置，掉电失效。

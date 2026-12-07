#!/usr/bin/env bash
set -euo pipefail

if (( $# != 3 )); then
    echo "Usage: $0 BITSTREAM PCI_BDF DIGILENT_SERIAL" >&2
    exit 2
fi
bitstream=$(realpath -e -- "$1")
bdf=$2
serial=$3
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
vivado=${VIVADO:-/opt/Xilinx/Vivado/2018.2/bin/vivado}
[[ $bdf =~ ^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$ && $serial =~ ^[[:alnum:]]+$ && -s $bitstream && -x $vivado ]]
pci=/sys/bus/pci/devices/$bdf
[[ $(<"$pci/vendor") == 0x10ee && $(<"$pci/device") == 0x7028 ]]
[[ $(basename "$(readlink "$pci/driver")") == xdma ]]
command -v fuser >/dev/null
command -v setfacl >/dev/null
sudo -v

nodes=()
for entry in "$pci"/xdma/xdma*; do
    node=/dev/${entry##*/}
    [[ ! -c $node ]] || nodes+=("$node")
done
if (( ${#nodes[@]} == 0 )); then
    echo "No XDMA character devices found for $bdf" >&2
    exit 1
fi
if sudo fuser -s "${nodes[@]}"; then
    echo "The XDMA endpoint is in use" >&2
    exit 1
fi

rescan() {
    printf '1\n' | sudo tee /sys/bus/pci/rescan >/dev/null
}
trap rescan EXIT
printf '1\n' | sudo tee "$pci/remove" >/dev/null
"$vivado" -mode batch -source "$here/program.tcl" -tclargs "$bitstream" "$serial"
for (( attempt=0; attempt<10; attempt++ )); do
    rescan
    udevadm settle
    [[ ! -r "$pci/vendor" ]] || break
    sleep 1
done
trap - EXIT
if [[ ! -r "$pci/vendor" ]]; then
    echo "FPGA was programmed, but PCIe endpoint $bdf did not reappear after rescan" >&2
    exit 1
fi
[[ $(<"$pci/vendor") == 0x10ee && $(<"$pci/device") == 0x7028 ]]
[[ $(basename "$(readlink "$pci/driver")") == xdma ]]
users=("$pci"/xdma/xdma*_user)
if (( ${#users[@]} != 1 )) || [[ ! -e ${users[0]} ]]; then
    echo "No unique XDMA user BAR device appeared for $bdf" >&2
    exit 1
fi
user_device=/dev/${users[0]##*/}
[[ -c $user_device ]]
sudo setfacl -m "u:$(id -un):rw" "$user_device"
echo "XDMA_USER_DEVICE=$user_device"

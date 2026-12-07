#!/usr/bin/env bash
set -euo pipefail

if (( $# != 2 )); then
    echo "Usage: $0 PCI_BDF ROOT_PORT_BDF" >&2
    exit 2
fi
bdf=$1
port_bdf=$2
pattern='^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$'
[[ $bdf =~ $pattern && $port_bdf =~ $pattern ]]
pci=/sys/bus/pci/devices/$bdf
port=/sys/bus/pci/devices/$port_bdf
[[ $(<"$port/class") == 0x060400 && $(basename "$(readlink "$port/driver")") == pcieport ]]
bus=$((16#${bdf:5:2}))
[[ $(<"$port/secondary_bus_number") == "$bus" && $(<"$port/subordinate_bus_number") == "$bus" && ${bdf:0:4} == "${port_bdf:0:4}" ]]
if [[ -e "$pci" && ( $(<"$pci/vendor") != 0x10ee || $(<"$pci/device") != 0x7028 ) ]]; then
    echo "Unexpected PCIe device at $bdf" >&2
    exit 1
fi
sudo -v
power_control=$(<"$port/power/control")
restore_power() {
    printf '%s\n' "$power_control" | sudo tee "$port/power/control" >/dev/null
}
trap restore_power EXIT
printf 'on\n' | sudo tee "$port/power/control" >/dev/null

scan_port() {
    for (( attempt=0; attempt<5; attempt++ )); do
        printf '1\n' | sudo tee "$port/rescan" >/dev/null
        udevadm settle
        [[ ! -r "$pci/vendor" ]] || return 0
        sleep 1
    done
    return 1
}

if ! scan_port; then
    # A secondary bus reset is safe here only when this dedicated bus is empty.
    downstream=("$port"/"${bdf:0:7}":*)
    if [[ -e ${downstream[0]} ]]; then
        echo "PCIe bus behind $port_bdf contains another device" >&2
        exit 1
    fi
    sudo setpci -s "$port_bdf" BRIDGE_CONTROL=0040:0040
    trap 'sudo setpci -s "$port_bdf" BRIDGE_CONTROL=0000:0040; restore_power' EXIT
    sleep 0.1
    sudo setpci -s "$port_bdf" BRIDGE_CONTROL=0000:0040
    trap restore_power EXIT
    sleep 2
    if ! scan_port; then
        sudo lspci -s "$port_bdf" -vv | sed -n '/LnkCtl:/,+9p'
        echo "PCIe endpoint $bdf is still missing after waking and resetting $port_bdf" >&2
        exit 1
    fi
fi

lspci -Dnnk -s "$bdf"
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

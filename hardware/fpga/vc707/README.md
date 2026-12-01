# VC707 PCIe deployment

The VC707 build targets `xc7vx485tffg1761-2` with Vivado 2018.2 and XDMA 4.1. The PCIe endpoint retains `10ee:7028` and Gen2 ×8. The XDMA user BAR reaches the ABI 5.0 command controller through a 32-bit AXI4-Lite clock converter and mailbox. The NPU runs at 50 MHz. The XDMA memory-mapped channels reach a dual-port staging BRAM at `0xc0000000`.

## Build

Run Vivado from a new build directory, passing the repository root as the Tcl argument.

```sh
vivado -mode batch -source "$repo/hardware/fpga/vc707/build.tcl" -tclargs "$repo"
```

The script writes `timing.rpt`, `utilization.rpt`, and `drc.rpt` after routing. It writes `chipdesign_vc707.bit` after setup and hold checks pass.

## Configure and verify

Confirm the PCIe BDF belongs to the VC707 and that users have stopped issuing XDMA requests. `deploy.sh` uses sudo for PCIe detachment, bus rescan and the user BAR device ACL. It invokes Vivado as the SSH user to program FPGA configuration SRAM.

```sh
bash "$repo/hardware/fpga/vc707/deploy.sh" "$build/chipdesign_vc707.bit" "$pci_bdf" "$cable_serial"
```

Use the `XDMA_USER_DEVICE` reported by `deploy.sh` in the following commands, along with a compiled ABI 5.0 package directory, packed input and golden output.

```sh
python3 "$repo/software/host/nocpu_pcie.py" --device /dev/xdma0_user status
python3 "$repo/software/host/nocpu_pcie.py" --device /dev/xdma0_user infer \
  --package "$package" --input "$frame" --expected "$golden"
```

The inference smoke test loads the model once, executes the frame twice and compares both outputs byte for byte. The host serializes sessions through an exclusive lock on the user device.

If Vivado reports `DONE=1 CRC_ERROR=0` and the PCIe endpoint is missing, recover the already-programmed card using its upstream PCIe root port. The recovery script wakes the port and rescans. If the bus remains empty, it resets the secondary bus once before rescanning again.

```sh
bash "$repo/hardware/fpga/vc707/recover_pcie.sh" "$pci_bdf" "$root_port_bdf"
```

If the root-port recovery still leaves the endpoint absent, verify `DONE=1 CRC_ERROR=0` in the Vivado programming log and warm-reboot the host with the VC707 powered. After boot, use `lspci -Dnnk -d 10ee:7028` to confirm the endpoint and its `xdma` binding. Use the matching XDMA user BAR node for the status check and inference. Reapply the device ACL if the node was recreated without user write access.

## Profile a tiled ResNet model

From the repository root with NumPy and ONNX installed, run the compiled plan and its matching quantized sample batch.

```sh
python3 -m software.compiler.profile_vc707 \
  --plan "$tiled_plan" --samples "$samples_npz" \
  --device "$xdma_user_device" --frames 5 --report "$profile_json"
```

The profiler compares each output tensor with the integer graph oracle and saves the output values, wall time, per-layer tile and model-load times, and per-command mailbox totals. The reported NPU compute time converts the hardware job cycles at 50 MHz. Frame wall time includes host tiling and reduction, model and input writes, `MODEL_COMMIT`, execution, and output readback. Add `--npu-counters` in a second run to capture SRAM stalls and MAC waits per tile. The extra counter reads are included in that run's wall time and reported separately as `npu_counter_reads_ms`.

Add `--dma` to either inference command to transfer model, input and output blocks through XDMA. The SSH user needs write access to `xdma*_h2c_0`, read access to `xdma*_c2h_0` and read/write access to the matching user BAR node. The host holds the mailbox lock from the first staging write through the final readback. Use the same lock for other clients of the staging window.

User BAR offset `0x18` advertises the `DMA1` capability. A bulk command uses `0x80` for staging-to-SRAM or `0x81` for SRAM-to-staging, with the ABI byte address in the address register and the word count in the data register. Both directions start at staging offset zero. The copy engine replays the original word operations, stops at the first controller error and signals one completion for the block. An error may follow earlier accepted words, so the caller starts a new model or input transaction before retrying. DMA transfers are padded to 16 bytes, while the copy command uses the actual word count. The report records both the logical SRAM payload and the padded DMA byte counts.

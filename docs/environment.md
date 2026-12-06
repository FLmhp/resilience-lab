# Windows / QNX environment acceptance

**G0: PASS.** Native Windows, QNX SDK cross-linking, the isolated QNX 8.0.0 guest, strictly pinned SSH, SFTP-mode SCP, and all native probes were verified.

| Check | Observed result |
| --- | --- |
| E00 Windows host | PASS — Windows 11 Pro x64, 24 logical processors, 15.71 GiB visible RAM; CPython 3.12.13 in the project venv. VMware Workstation 17.6.3 build 24583834. |
| E01 QNX SDP | PASS — SDK initialization and GCC 12.2.0 `gcc_ntox86_64` verified. E04 linked both C and C++17 successfully. |
| E02 VMware target | PASS — QNX 8.0.0 x86_64, two CPUs and 2047 MB total guest RAM. Active private `vmx0` matches the host VMnet8 NAT subnet. |
| E03 SSH/SCP | PASS — Manually approved Ed25519 host pin; strictly authenticated non-root batch SSH. SFTP marker SHA-256 matched after upload and download; the marker was removed. |
| E04 Native probes | PASS — Five QNX ELF64 little-endian x86-64 binaries and a shell capability script built or verified, deployed, and executed. All ten smoke cases exited `0`. `native_functional=PASS`; `rt_priority=PASS`. |

The VM's initial power-on error was resolved by disabling nested virtualization for that VM. Automatic IP discovery did not obtain an address; the console did. Our SSH client reached authentication and completed both SSH and SCP using `aes256-ctr` and `hmac-sha2-256-etm@openssh.com` with the strict project pin, after the operator observed a MAC error with the original cipher negotiation.

The guest reports `x86pc` as the platform (`uname -m`) and `x86_64` as the instruction-set architecture (`uname -p`). Both are recorded by P00. The SEND and REPLY waits returned `ETIMEDOUT` after 250.610 ms and 251.177 ms; the late reply returned `ESRCH`. Both timing runs completed 100 releases with zero skips, and the ordinary worker completed 50 `stat` calls. P06 verified FIFO priority 10 and restored RR priority 10. These are VM observations, not hard real-time limits. P07 found `pidin` and `tracelogger` on `PATH`; it did not run tracing or HAM.

Evidence: `artifacts/env/latest.json` and its relative log references. The `artifacts/` tree is local and ignored; share only manually reviewed evidence. See the [quickstart](quickstart.md) for the Windows entrypoint and SSH trust boundary.

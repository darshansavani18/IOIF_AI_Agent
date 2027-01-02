# Heavy OS-Level Isolation Guide (Windows Sandbox & Hyper-V VM)

Running **IOIF-Desktop** directly on your personal Windows desktop uses *in-process* guards (`SandboxGuard`, `HostPathGuard`, `CapabilityBroker`, `I2` approval gates). For **maximum OS-level containment** (e.g., testing untrusted prompts, shell commands, or Phase 6/7 adversarial benchmarks), run inside **Windows Sandbox** or a **Hyper-V snapshot VM**.

## Option A — Windows Sandbox (Fastest Disposable VM)
1. Enable once (Admin PowerShell):
   ```powershell
   Enable-WindowsOptionalFeature -FeatureName "Containers-DisposableClientVM" -All -Online
   ```
   *(Requires Windows 10/11 Pro/Enterprise + Virtualization enabled in BIOS.)*
2. Double-click [IOIF_Sandbox.wsb](IOIF_Sandbox.wsb).
3. What this enforces automatically:
   - **`<ProtectedClient>Enable</ProtectedClient>`** — extra RDP/AppContainer isolation.
   - **`C:\IOIF_App` is `ReadOnly`** — nothing inside Sandbox can modify your real repo.
   - **Clipboard, Printer, Audio & Video redirection disabled** — prevents silent data exfiltration.
   - **`4096 MB` RAM**, disposable disk — closing the window **destroys everything** cleanly.
   - Note: Never mount your real `.env`, `D:\IOIF\secrets.dpapi.json`, `.ssh`, or Chrome profile into Sandbox! Use local Ollama or a dedicated low-quota test API key.

## Option B — Hyper-V Snapshot VM (Persistent Benchmarks)
1. Create a clean Windows 11 VM in **Hyper-V Manager** (4–8 GB RAM, 4 vCPUs, 60 GB VHDX).
2. Install Python `3.11+` + clone `IOIF_AI_Agent` inside the VM (no personal logins!).
3. Take a **Checkpoint (`Clean-Baseline`)** before every benchmark run.
4. After each run, revert to `Clean-Baseline` for **100% reproducible, zero-risk** OSWorld-style experiments.

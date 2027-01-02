# IOIF-Desktop Native App (`React + TypeScript + Tauri 2 + Rust`)

Flagship graphical desktop UI talking directly to the existing Python IOIF-Desktop kernel on `http://127.0.0.1:8765`.

## Built-In Flagship Themes (Live Switcher in Top Bar!)
1. **Solar Amber & Warm Graphite** *(Default)*
2. **Emerald & Obsidian**
3. **Pearl Daylight & Sage Glass** *(Light Mode)*
4. **Titanium Monochrome & Signal Crimson** *(Nothing-OS Dot-Matrix Orb)*

## Run Right Now (No Rust Required Yet!)
1. Start the Python backend (`http://127.0.0.1:8765`).
2. Either open **`http://127.0.0.1:8765/app/`** (serves compiled `desktop-ui/dist/`!) **OR** run:
   ```powershell
   cd desktop-ui
   npm run dev
   ```
   and open `http://localhost:5173`.

## Build Native Windows `.exe` with Tauri 2 (Once Rust + VS C++ Build Tools Are Installed)
```powershell
npm install -D @tauri-apps/cli@2
npx tauri build
```
Output installer: `desktop-ui/src-tauri/target/release/bundle/nsis/`.

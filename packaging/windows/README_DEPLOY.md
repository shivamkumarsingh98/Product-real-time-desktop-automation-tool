# Deploying DeskPilot to Other Windows Laptops (`.exe` + `install.ps1` + `winget`)

Honest note: **`winget install DeskPilot`** only becomes available globally *after* you publish a real GitHub Release `.exe` and Microsoft merges your PR into `microsoft/winget-pkgs`. Until then, share `DeskPilot-Setup.exe` directly or host `install.ps1`.

## 1. Build `DeskPilot-Setup.exe` (on your Windows PC)
```powershell
pip install pyinstaller keyring
pyinstaller packaging/windows/deskpilot.spec
# Compile installer with Inno Setup (https://jrsoftware.org/isdl.php)
iscc packaging\windows\installer.iss
```
Output: `dist\DeskPilot-Setup.exe`

## 2. Compute SHA256 hash
```powershell
Get-FileHash dist\DeskPilot-Setup.exe -Algorithm SHA256
```

## 3. Publish GitHub Release
1. Upload `dist\DeskPilot-Setup.exe` and `packaging\windows\install.ps1` to tag `v0.1.0`.
2. Update `<OWNER>/<REPO>` in `install.ps1` and `winget/DeskPilot.yaml`.

## 4. Test on Another Laptop (Single Command)
```powershell
irm https://github.com/<OWNER>/<REPO>/releases/latest/download/install.ps1 | iex
deskpilot setup
deskpilot run
```

## 5. Submit to Winget (`winget install DeskPilot`)
1. Fork `microsoft/winget-pkgs`.
2. Add `packaging/windows/winget/DeskPilot.yaml` (with real URL + SHA256) under `manifests/d/DeskPilot/DeskPilot/0.1.0/`.
3. Validate with `winget validate --manifest ...` and open a PR.

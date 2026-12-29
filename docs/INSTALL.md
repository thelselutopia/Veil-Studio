# Installation & Deployment Guide

Veil Studio runs its core 3D catalog, Material browser, Scene Composer, and job server using **Python 3.10+ standard library only**. No pip packages, API keys, or cloud accounts are needed to start composing scenes locally.

---

## 1. System Requirements

- **Python:** 3.10 or newer
- **Browser:** Modern WebGL2 browser — Chromium, Chrome, or Edge recommended for borderless `--app` window mode
- **Optional Local Tools:**
  - **Blender 4.2+ / 5.x** for Cycles stills, orthographic VTT battlemaps, `.blend` exports, previs pass exports, and live Soundstage re-skinning
  - **Pillow** for JPEG/WebP battlemaps and packs containing JPEG/WebP. PNG works in pure Python. For an activated virtual environment use `python -m pip install -e ".[images]"`. For a tool install use `uv tool install --force --editable --with Pillow .` or `pipx inject veil-studio Pillow`, matching your installer.
  - **FFmpeg** for 4-track Audio Mix & Video Mux and cached video frame extraction

---

## 2. Linux

### One-Command Install (`./install.sh`)

The installer requests Pillow for JPEG and WebP support. If installation fails, it retries without optional dependencies. PNG works either way.

```bash
git clone https://github.com/thelselutopia/Veil-Studio.git
cd Veil-Studio
./install.sh
```

Keep the source checkout in place. The viewer and content directories are required alongside the editable Python package. Set `PYTHON` to select an interpreter.

`./install.sh` installs the `veil-studio` CLI (preferring `uv tool install`, then `pipx`, then editable pip install) and installs a Linux desktop entry and SVG icon at:

- `~/.local/share/applications/veil-studio.desktop`

After installation, **Veil Studio** appears natively in standard Linux app launchers.

### Manual CLI Install

```bash
# Recommended if you use uv
uv tool install --editable .

# Or with pipx
pipx install --editable .

# Or editable install for development
python3 -m pip install -e .
```

### Zero-Install Launch from Source

```bash
./launch_viewer.sh
# Or directly:
python3 studio_server.py --host 127.0.0.1 --port 4329
```

Use `VIEWER_PORT=8080 ./launch_viewer.sh` to pick a different starting port. If the requested port is busy, `./launch_viewer.sh` selects a free loopback port automatically.

### First Steps

1. Open **3D Studio → Cast** to meet the **Studio Artist Mannequin**, the built-in poseable stand-in. Place it from the **Cast** filter in Scene Composer.
2. Click **+ Import** to add your own props, rigged characters, PBR materials, portraits, audio or 2D battlemaps to the open project.
3. Click **Packs** in the header to import a `.zip` pack, mount a pack folder, or switch the starter content off. See [Live Pack Manager](PACKS.md#5-live-pack-manager).

### CLI Options

| Command / Flag | Description |
|---|---|
| `veil-studio` | Starts the loopback server and opens a borderless Chromium/Chrome/Edge `--app` window (exits cleanly when the window closes) |
| `veil-studio --server` | Headless server mode (no browser window) for systemd, SSH tunnels, or Tailscale Serve |
| `--host <addr>` | Bind address (default `127.0.0.1`; keep loopback-only unless fronted by an authenticated proxy) |
| `--port <int>` | Listening port (default `4329`; pass `0` for an ephemeral port) |
| `--allow-pack-root <path>` | Permit absolute content and cast directories beneath this trusted root for all mounted packs (repeatable) |
| `--pack-dir <path>` | Mount an external content pack directory (repeatable; overrides `packs.json` and `VEIL_PACK_DIRS`) |
| `--workspace <path>` | Store uploads, saved scenes, renders, outputs, and job cache in a custom directory |

---

## 3. macOS

1. Ensure Python 3.10+ is installed (`python3 --version`).
2. Clone and install:

   ```bash
   git clone https://github.com/thelselutopia/Veil-Studio.git
   cd Veil-Studio
   ./install.sh
   ```

3. Run `veil-studio`. If Google Chrome or Microsoft Edge is installed, it opens a borderless `--app` window; otherwise it opens your default browser. You can also install the interface as a Progressive Web App from the browser menu (backed by `viewer/manifest.webmanifest`).
4. Optional local engines via Homebrew:

   ```bash
   brew install --cask blender
   brew install ffmpeg
   ```

5. Put user pack registry entries in `$HOME/.config/veil-studio/packs.json` (or point `VEIL_STUDIO_CONFIG_DIR` elsewhere).

---

## 4. Windows

1. Install Python 3.10+ (enable **Add python.exe to PATH**).
2. Clone and install from PowerShell:

   ```powershell
   git clone https://github.com/thelselutopia/Veil-Studio.git
   cd Veil-Studio
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e .
   ```

3. Run `veil-studio` to open a borderless Edge/Chrome `--app` window (or fall back to your default browser).
4. Set optional paths in PowerShell:

   ```powershell
   $env:BLENDER_BIN = "C:\Program Files\Blender Foundation\Blender 5.0\blender.exe"
   $env:VEIL_PACK_DIRS = "$env:USERPROFILE\veil-packs\noir;$env:USERPROFILE\veil-packs\city"
   veil-studio
   ```

Note that `VEIL_PACK_DIRS` uses `;` on Windows and `:` on Linux/macOS (`os.pathsep`).

---

## 5. Optional Local & Cloud Engine Setup

Check which tools are ready at any time inside the **Engine Room** tab or via `GET /api/capabilities`. Unavailable engines are clearly marked instead of failing mid-job.

- **Blender:** Ensure `blender` is on `PATH` or set `BLENDER_BIN`. On first Soundstage render, Veil Studio auto-builds the starter `.blend` directly from the core props and 12 core materials.
- **FFmpeg:** Ensure `ffmpeg` and `ffprobe` are on `PATH` for 4-track audio mixing, video muxing, and frame extraction. It also converts JPEG and WebP maps when you import a material. PNG maps work without it.
- **Local Audio ($0):** Start any optional local service you want to use:
  - `earshot` CLI on `PATH` (252-sound local foley bank)
  - ACE-Step 1.5 at `http://127.0.0.1:8085` (or set `VEIL_STUDIO_ACESTEP_URL`)
  - ZONOS3-Mini at `http://127.0.0.1:1919` (or set `VEIL_STUDIO_ZONOS3_URL`)
- **Cloud GPU & API Keys:** Never commit keys into a repository. Place optional values (`ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_*` or `VEIL_VOICE_*`, `VEIL_STUDIO_R2_BUCKET`, Colab CLI paths) in a private file with owner-only permissions:

  ```bash
  mkdir -p ~/.config/veil-studio
  chmod 700 ~/.config/veil-studio
  touch ~/.config/veil-studio/studio.env
  chmod 600 ~/.config/veil-studio/studio.env
  export VEIL_STUDIO_ENV_FILE="$HOME/.config/veil-studio/studio.env"
  ```

---

## 6. Where Your Files Live

| Data | Default location | Override |
|---|---|---|
| Scenes, imports, renders and projects | `<studio>/workspace` | `--workspace` or `VEIL_STUDIO_WORKSPACE` |
| Pack list and on/off choices | `~/.config/veil-studio/packs.json` | `VEIL_STUDIO_CONFIG_DIR` |
| Packs imported from `.zip` | `~/.config/veil-studio/imported-packs/` | `VEIL_STUDIO_CONFIG_DIR` |

Back up both folders to keep your work and your packs. Folders added with **Mount Folder** stay where they are and need their own backup.

---

## 7. Headless Server, systemd & Tailscale Serve

Use `--server` mode for long-running background services on Linux. Keep `--host 127.0.0.1` so the backend never binds directly to a LAN or public interface.

### Example systemd User Unit

Create `~/.config/systemd/user/veil-studio.service`:

```ini
[Unit]
Description=Veil Studio Local Soundstage Server
After=network.target

[Service]
Type=simple
EnvironmentFile=-%h/.config/veil-studio/studio.env
ExecStart=%h/.local/bin/veil-studio --server --host 127.0.0.1 --port 4329 --workspace %h/.local/share/veil-studio/workspace
Restart=on-failure
RestartSec=3
UMask=0077
NoNewPrivileges=yes

[Install]
WantedBy=default.target
```

Enable and verify:

```bash
systemctl --user daemon-reload
systemctl --user enable --now veil-studio.service
curl -s http://127.0.0.1:4329/api/health
```

### Private Remote Access via Tailscale Serve

Expose the loopback server privately to your tailnet with automatic TLS and tailnet ACLs:

```bash
tailscale serve --bg http://127.0.0.1:4329
```

Review [SECURITY.md](SECURITY.md) before configuring any reverse proxy or subpath forwarding rules.

---

## Environment Variables

### Core, Packs & Runtime

| Variable | Default | Purpose |
|---|---|---|
| `VEIL_PACK_DIRS` | unset | External pack directories separated by `:` (Linux/macOS) or `;` (Windows) |
| `VEIL_STUDIO_CONFIG_DIR` | `~/.config/veil-studio` | Directory containing user `packs.json` registry |
| `VEIL_STUDIO_WORKSPACE` | `<studio>/workspace` | Override workspace directory for uploads, scenes, renders, outputs, and job cache |
| `VEIL_STUDIO_ENV_FILE` | unset | Optional `chmod 600` `.env` file loaded for API keys and service settings |
| `VEIL_STUDIO_CAST_REFS_DIR` | `<workspace>/cast_refs` | Directory scanned for Studio Dailies Cast Reference Portraits |
| `BLENDER_BIN` | `blender` on `PATH` | Path to Blender executable for Cycles renders, battlemaps, and `.blend` exports |
| `VIEWER_PORT` | `4329` | Preferred port used by `./launch_viewer.sh` |

### Voices & ElevenLabs

| Variable | Default | Purpose |
|---|---|---|
| `ELEVENLABS_API_KEY` | unset | ElevenLabs API key (checked after stored keys, before `VEIL_STUDIO_ENV_FILE`) |
| `VEIL_VOICE_DETECTIVE` / `ELEVENLABS_VOICE_DETECTIVE` | unset | Voice ID alias pair for the Detective preset |
| `VEIL_VOICE_WITNESS` / `ELEVENLABS_VOICE_WITNESS` | unset | Voice ID alias pair for the Witness preset |
| `VEIL_VOICE_NARRATOR` / `ELEVENLABS_VOICE_NARRATOR` | unset | Voice ID alias pair for the Narrator preset |
| `ELEVENLABS_VOICES` | unset | Optional JSON/mapping override for additional ElevenLabs voices |

Packs can also register custom voice presets directly in `pack.json` under `voices`.

### Local Title Cards ($0)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `VEIL_STUDIO_BLOODSHOT_DIR` | unset | Bloodshot folder, after its own `scripts/bloodshot setup`. A `bloodshot` command on `PATH` that links into that folder also works |

Linux and macOS only. Studio builds cards in its own engine copy under `workspace/cache/bloodshot` (a few hundred MB, safe to delete) and never writes to your Bloodshot folder. Lower-thirds save as WebM with a transparent background. Preview a card's generated source without a GPU with `python scripts/bloodshot_card.py --preset lower_third --title "Ada Vale" --dry-run`.

### Local Audio Engines ($0)

| Variable | Default | Purpose |
|---|---|---|
| `VEIL_STUDIO_ACESTEP_URL` | `http://127.0.0.1:8085` | Local ACE-Step 1.5 server URL (score & seamless ambience) |
| `VEIL_STUDIO_ZONOS3_URL` | `http://127.0.0.1:1919` | Local ZONOS3-Mini TTS server URL |
| `VEIL_STUDIO_MIRLI_URL` | `http://127.0.0.1:17494` | Optional local Mirli Sound Studio URL |
| `VEIL_STUDIO_VOICESTUDIO_URL` | unset | Optional local Voice Studio TTS endpoint URL |

### Optional Cloud GPU / Colab Pipelines

| Variable | Default | Purpose |
|---|---|---|
| `VEIL_STUDIO_COLAB_IDEOGRAM` | `colab-ideogram` | Path to `colab-ideogram` CLI for Ideogram 4.6 generation & relighting |
| `VEIL_STUDIO_COLAB_PREVIS` | `colab-previs` | Path to `colab-previs` CLI for grey-box/depth previs-to-35mm video |
| `VEIL_STUDIO_COLAB_CTL` | unset | Optional path to Colab control CLI for live status & emergency stop |
| `VEIL_STUDIO_COLAB_FOLEY` | `colab-foley` | Path to `colab-foley` CLI for HunyuanVideo-Foley video-synced audio |
| `VEIL_STUDIO_SIGN_RESCUE` | `sign-rescue` | Path to `sign-rescue` CLI for local/Colab 3D sign compositing |
| `VEIL_STUDIO_R2_BUCKET` | unset | Cloudflare R2 bucket name for presigned model/media transfer to Colab |

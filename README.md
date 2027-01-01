# Veil Studio 2.3.0

Block out a tabletop encounter, rehearse a camera angle, or turn a floor plan into a set. Veil Studio gives GMs, indie filmmakers and worldbuilders a local 3D soundstage that runs in a browser. You can arrange props, pose characters and save scenes without a cloud account.

![Quiet Soundstage showing the starter office, Room Inspector and shot strip](docs/screenshots/composer_studio.png)

## Quick start

Install Git and Python 3.10 or newer, and use a browser with WebGL2. Keep the clone in place after installation. Studio loads the viewer and starter assets from it.

### Linux and macOS

```bash
git clone https://github.com/thelselutopia/Veil-Studio.git && cd Veil-Studio && ./install.sh
veil-studio
```

On Linux you can also open **Veil Studio** from the app launcher. If the command isn't on your PATH yet, run `./launch_viewer.sh` from the checkout.

### Windows PowerShell

```powershell
git clone https://github.com/thelselutopia/Veil-Studio.git
cd Veil-Studio
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
veil-studio
```

For later sessions, activate the same environment before running `veil-studio`.

### Optional tools

- **Blender 4.2+ or 5.x** renders local Cycles stills and orthographic battlemaps. Add **FFmpeg** for audio mixing and video muxing.
- **Pillow** supports JPEG and WebP battlemaps and textures in Dungeondraft packs. PNG works in pure Python. In an activated virtual environment, run `python -m pip install -e ".[images]"`. See [installation](docs/INSTALL.md) for other installers.
- **Provider keys** go in **Settings → AI Providers & Keys**. Skip them for local scene work.

## AI Companion / MCP Mode (`veil-studio mcp`)

Let an AI companion dress a set, pose cast and queue a local still, then open the saved take in Scene Composer to direct it. Run `veil-studio mcp` or attach to an open window with `veil-studio mcp --url http://127.0.0.1:4329`. Paid jobs are disabled by default. See the [MCP setup guide](docs/MCP.md) and [Set-Dresser & Grip skill](skills/veil-studio/SKILL.md).

## New in v2.3.0

- **Backlot Set Mode.** Stage a full `.blend` or `.glb` set. Surface raycasting places props on the scenery, and camera bookmarks recall the set’s saved views.
- **Peg-Doll Previs.** Switch between **Full Cast**, **Peg-Doll** and **Clean Plate**. Armless, color-coded stand-ins keep each performer easy to follow while you block a shot.
- **Scene Composer.** The stage takes roughly 65% of the desktop layout. The Inspector follows your selection. Use the Shot & Variant Strip to save camera, lighting and cast choices, reorder shots and preview the sequence. Save the scene to keep the shots in its JSON.
- **Three dark themes.** Choose Quiet Soundstage, Noir Gold or Slate / Teal without changing scene lighting or materials.
- **Drafts and exports.** Browser autosave keeps a local draft when storage is available. A tab-close warning guards unsaved edits. Quick Draft PNG captures the viewport instantly, including visible guides. Match Battlemap Cam Crop uses the camera center and 3:2 span. Snap rounds outward to whole 1.5 m cells.
- **Pipeline Desk.** Move between Picture, Motion, Audio and Deliver. Auto uses free local tools only. Optional local Finish tools include Cam-Finish and Photo Ruler. Select the paid OpenAI Images provider explicitly to use `gpt-image-2.6-sunburst`, `gpt-image-1.5` or `gpt-image-1`.

## New in v2.1.0

### Grab Limbs (Level 2 IK)

In Scene Composer, choose **Grab Limbs (IK)** and drag a hand or foot into place. The elbow or knee bends with it. Save the pose to reuse it in another scene.

![Posing a mannequin with limb controls](docs/screenshots/composer_ik_posing.png)

### Top-Down Lit 3D Battlemap Camera

Switch to an orthographic view above the set. Hide the ceiling, adjust the span and use the grid to check how many squares the room covers while keeping the scene lighting.

![Lit room seen from above with a tactical grid](docs/screenshots/composer_battlemap_cam.png)

### 1-Click Pack Builder Wizard

Open **Packs → Build Pack (.zip)**, select the items to share and give the pack a name. The wizard builds a downloadable archive with its manifest.

![Pack Builder with selectable project content](docs/screenshots/pack_builder.png)

## Optional Content Packs & Reference Example

Download [`veil-pack-fantasy-tavern-dungeon-v1.0.zip` from the v2.1.0 release](https://github.com/thelselutopia/Veil-Studio/releases/tag/v2.1.0). The optional pack includes **12 watertight fantasy props, 6 seamless PBR materials, 2 lighting presets and 2 staged room templates**.

Use **Packs → Import `.zip`** for one-click import, then open the tavern template in Scene Composer. To build your own pack, unzip the archive and use its `pack.json`, folder layout and room templates as a working blueprint.

![Fantasy tavern template loaded in Scene Composer](docs/screenshots/fantasy_pack_preview.png)

[Read the pack format guide](docs/PACKS.md)

## Projects & Imports

### 1. Start a project on Studio Home

Choose **New Project**, then jump into Scene Composer. Each workspace keeps its own scenes, imports, dailies and active pack selection. Home shows which providers are ready and brings you back to recent renders.

![Studio Home with projects, pack and provider counts, and quick launch buttons](docs/screenshots/studio_home.png)

### 2. Choose a cast and dress the set

Explore **3D Studio** and try a live color tint. The Core starter pack includes 35 3D assets (34 props and a 65-bone Mixamo Studio Artist Mannequin) plus 12 PBR materials.

![Props, Cast and Materials tabs with a live red tint on the taxi](docs/screenshots/studio_library.png)

Use **Packs** to switch collections live or import a `.zip`. The pure-Python Dungeondraft unpacker extracts materials from `.dungeondraft_pack` files. For individual files, drag props, rigged cast, PBR materials, portraits, audio or 2D battlemaps into **Import**. See the [pack guide](docs/PACKS.md) for supported formats.

### 3. Block the action

In **Scene Composer**, choose an empty room and upload a **Battlemap Floor** blueprint. Adjust its width, offset and opacity to line up the walls. Leave it out of the render to use it as a placement guide.

![A synthetic observatory floor plan with scale and opacity controls](docs/screenshots/composer_battlemap.png)

Choose **Cast → Generic NPCs**, place the mannequin and click **Pose Joints**. Select a gold joint and drag a rotation ring. Level 1 Mixamo posing includes five grips per hand — relaxed, fist, pointing, open and holding. **Save Custom Pose** stores the rotations and grips for reuse. Blender applies the same values one-to-one when rendering.

## Finish a shot in Pipeline Desk

Choose the job first, then select a provider. Try **Titles → Local / Free ($0)** to create a title card. Other options include Google Gemini Omni and Nano Banana, RunPod, ComfyUI, ElevenLabs, Colab CLI and custom HTTP webhooks with fal.ai, Replicate and Higgsfield templates.

![Slate / Teal Pipeline Desk with starter dailies and the four workflow tabs](docs/screenshots/pipeline_desk.png)

**Auto uses only local tools ($0). Choose a paid provider explicitly to accept charges.** Check the destination before sending media. The [provider guide](docs/PROVIDERS.md) covers setup and connection tests. The SecretStore API accepts keys and returns configuration status only. Keys are stored locally as plaintext with owner-only permissions (`0600` on POSIX).

![Settings showing local tools and an unconfigured Gemini key](docs/screenshots/settings_providers.png)

## Connect a bridge

[FlowBridge and VeilBridge for Foundry VTT](examples/plugins/) are starter templates. Plugins are disabled by default and pinned by SHA-256. Review the code before enabling a bridge because it runs inside Studio. Read the [plugin guide](docs/PLUGINS.md) and [security notes](docs/SECURITY.md) before extending Studio or exposing it beyond localhost.

## Development

Run `python3 tests/test_veil_studio.py` for a standard-library smoke test. With Chromium installed, run the full suite serially from the checkout.

```bash
uv run --no-project --with pytest --with playwright --with pillow python -m pytest tests/
```

[MIT license](LICENSE)

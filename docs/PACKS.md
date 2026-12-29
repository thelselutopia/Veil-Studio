# External Content Packs (v1)

Veil Studio separates its open-source **Core Starter Pack** from private, studio-specific, or expansion asset libraries. Any directory containing a `pack.json` manifest (or auto-detected `assets/` / `materials/` folders) can be mounted cleanly at runtime with **zero file duplication and zero symlinks**.

---

## Optional Content Packs & Reference Example

Download [`veil-pack-fantasy-tavern-dungeon-v1.0.zip` from the v2.1.0 release](https://github.com/thelselutopia/Veil-Studio/releases/tag/v2.1.0). The optional pack includes **12 watertight fantasy props, 6 seamless PBR materials, 2 lighting presets and 2 staged room templates**.

Use **Packs → Import `.zip`** for one-click import, then open the tavern template in Scene Composer. To build your own pack, unzip the archive and use its `pack.json`, folder layout and room templates as a working blueprint.

![Fantasy tavern template loaded in Scene Composer](screenshots/fantasy_pack_preview.png)

## Building and staging packs in v2.1.0

### 1-Click Pack Builder Wizard

Open **Packs → Build Pack (.zip)**, select the items to share and give the pack a name. The wizard builds a downloadable archive with its manifest.

![Pack Builder with selectable project content](screenshots/pack_builder.png)

### Grab Limbs (Level 2 IK)

In Scene Composer, choose **Grab Limbs (IK)** and drag a hand or foot into place. The elbow or knee bends with it. Save the pose to reuse it in another scene.

![Posing a mannequin with limb controls](screenshots/composer_ik_posing.png)

### Top-Down Lit 3D Battlemap Camera

Switch to an orthographic view above the set. Hide the ceiling, adjust the span and use the grid to check how many squares the room covers while keeping the scene lighting.

![Lit room seen from above with a tactical grid](screenshots/composer_battlemap_cam.png)

## 1. Directory Layout

```text
<pack-dir>/
├── pack.json                  # Pack metadata, collection labels, branding, voices, stage pointers
├── assets/
│   ├── <category>/<slug>/     # <slug>.glb, <slug>_iso.png, <slug>_meta.json (+ optional quad/svg)
│   ├── cast/<slug>/           # Rigged actor GLBs + <slug>_meta.json
│   ├── skyboxes/*.png         # Equirectangular 360° skyboxes (PNG/JPG/JPEG/WebP)
│   └── backdrops/*.png        # Panoramic horizon backdrops (PNG/JPG/JPEG/WebP)
├── materials/
│   └── <slug>/                # maps/{slug}_{albedo,roughness,metallic,normal}.png, maps/export.json, <slug>_meta.json
├── templates/
│   └── *.json                 # Declarative Scene Composer starter templates
└── stage/
    ├── presets.json           # Optional Soundstage swap presets
    ├── soundstage.blend       # Optional prebuilt .blend for live slot overrides
    └── renders/               # Optional preset_*.png preview renders
```

> **Note:** Skyboxes and backdrops always live under `assets/skyboxes/` and `assets/backdrops/`, not under `stage/`.

---

## 2. `pack.json` Schema (v1)

```json
{
  "schema_version": 1,
  "id": "noir-expansion",
  "title": "Noir Expansion Pack",
  "version": "1.0.0",
  "priority": 100,
  "branding": {
    "title": "Noir Studio",
    "subtitle": "Modular Soundstage"
  },
  "collections": {
    "waterfront": { "label": "Waterfront & Docks", "order": 120 },
    "transit": { "label": "Subway & Transit", "order": 130 }
  },
  "cast_groups": {
    "pcs": ["lead_investigator"],
    "monsters": ["harbor_ghoul"]
  },
  "ui": {
    "delete_modal": {
      "title": "Strike this take?",
      "keep_label": "Keep it",
      "confirm_label": "Strike it"
    }
  },
  "cast_refs_dirs": [
    "cast-refs"
  ],
  "voices": [
    { "id": "lead", "label": "Lead Investigator", "env": "ELEVENLABS_VOICE_DETECTIVE" }
  ],
  "soundstage": {
    "blend": "stage/soundstage.blend",
    "presets_file": "stage/presets.json",
    "comparison_png": "stage/soundstage_swap.png"
  }
}
```

### Field Reference

| Field | Type | Required | Description |
|---|---|---|---|
| `schema_version` | integer | Yes | Must be `1` |
| `id` | string | Yes | Unique pack identifier used in `/packs/<pack_id>/...` URLs (letters, digits, `_`, `-`) |
| `title` | string | Yes | Human-readable pack title shown in Engine Room |
| `version` | string | Yes | Semantic version string (e.g., `"1.0.0"`) |
| `priority` | integer | No | Merge priority; higher values override duplicate slugs from lower-priority packs (Core is `0`) |
| `branding` | object | No | Optional `{ "title", "subtitle" }` override for the viewer header |
| `collections` | object | No | Map of `<collection_slug>` to `{ "label", "order" }` for catalog grouping and sort order |
| `cast_groups` | object | No | Map of `pcs`, `named`, `generic` or `monsters` to a list of cast slugs. Sets the Scene Composer cast category for each actor |
| `ui.delete_modal` | object | No | Optional delete dialog wording: `title` (up to 60 characters), `keep_label` and `confirm_label` (up to 32 each). Plain text only; Core always ships the neutral wording |
| `cast_refs_dirs` | array | No | Additional directories scanned for Studio Dailies Cast Reference Portraits |
| `voices` | array | No | Voice presets `{ "id", "label", "env" }` surfaced in Dialogue / Lip-Sync selectors |
| `soundstage` | object | No | Optional relative paths for `blend`, `presets_file`, and `comparison_png` |

---

## 3. Content File Formats

### Props & Rigged Cast

Each asset lives in `assets/<category>/<slug>/` with `<slug>.glb`, `<slug>_iso.png`, and `<slug>_meta.json`:

```json
{
  "slug": "harbor_lantern",
  "title": "Harbor Brass Lantern",
  "category": "street",
  "summary": "Weathered brass bulkhead lantern with caged glass lens.",
  "source": "blender",
  "dimensions_m": [0.24, 0.24, 0.42],
  "files": {
    "glb": "assets/street/harbor_lantern/harbor_lantern.glb",
    "iso_png": "assets/street/harbor_lantern/harbor_lantern_iso.png"
  }
}
```

For rigged actors, place the folder under `assets/cast/<slug>/` and set `"category": "cast"` and `"rig": "mixamo"` (or your bone map) so Scene Composer unlocks Pose, Head Turn, and Head Tilt controls. The built-in `assets/cast/studio_mannequin/` is a complete example, with the bone names, scale (metres), facing (−Y in Blender) and T-pose that the pose library expects.

Scene Composer sorts cast into **PCs**, **Named Cast**, **Generic NPCs** and **Monsters**. List slugs under `cast_groups` in `pack.json`, or set `"cast_group"` in an actor's `_meta.json` (`pcs`, `named_cast`, `generic_npcs` or `monsters`). Actors without either are sorted by their `role`, `category` or `tags`, then by a guess from the name. The guess never picks PCs, so name those yourself. When exporting with `scripts/export_uv_pack_manifest.py`, pass `--pc-slugs actor_one,actor_two` to populate `cast_groups.pcs` from existing cast slugs.

### Patina PBR Materials

Each material lives in `materials/<slug>/` with `<slug>_meta.json` and `maps/`:

```json
{
  "slug": "wet_slate_tile",
  "title": "Wet Slate Roof Tile",
  "category": "exterior",
  "summary": "Layered dark slate shingles darkened by rain.",
  "resolution": 1024,
  "sheet_png": "materials/wet_slate_tile/wet_slate_tile_sheet.png",
  "maps": {
    "albedo": "materials/wet_slate_tile/maps/wet_slate_tile_albedo.png",
    "roughness": "materials/wet_slate_tile/maps/wet_slate_tile_roughness.png",
    "metallic": "materials/wet_slate_tile/maps/wet_slate_tile_metallic.png",
    "normal": "materials/wet_slate_tile/maps/wet_slate_tile_normal.png"
  }
}
```

### Declarative Scene Templates (`templates/*.json`)

Scene Composer populates its starter dropdown dynamically from `templates/*.json` across Core and enabled packs:

```json
{
  "id": "dockside_night",
  "title": "Dockside Night",
  "group": "Noir Expansion",
  "scene": {
    "shell": {
      "width_m": 12,
      "depth_m": 10,
      "height_m": 6,
      "outdoor": true,
      "has_ceiling": false,
      "extended_floor": true,
      "walls": { "back": false, "left": false, "right": false, "front": false },
      "skybox": "noir_night",
      "backdrop": "waterfront_docks",
      "backdrop_rot_deg": 0,
      "backdrop_height_m": 0,
      "backdrop_scale": 1,
      "materials": {
        "wall_interior": "brooklyn_noir_brick",
        "wall_exterior": "brooklyn_noir_brick",
        "floor_main": "alley_cobblestone_wet",
        "ceiling_main": "office_aged_plaster",
        "trim_wood": "oxidized_cast_iron"
      }
    },
    "lighting": {
      "mood": "sodium_street",
      "exposure": 0.35,
      "key_angle_deg": 240,
      "key_elevation_deg": 38,
      "key_color": null,
      "key_strength": 1,
      "fill_softness": 0.45,
      "haze": 0,
      "hide_actors": false
    },
    "lights": [],
    "camera": {
      "pos": [2.8, -4.2, 1.6],
      "target": [0, 1.5, 1.1],
      "lens_mm": 28,
      "motion": "static"
    },
    "items": [
      { "id": "item_1", "slug": "nyc_cast_iron_streetlamp", "pos": [1.8, 3.2, 0], "rot_z_deg": 180, "scale": 1, "pose": "standing_idle", "head_yaw_deg": 0, "head_pitch_deg": 0 }
    ]
  }
}
```

Any item may also carry a color tint: `"tint": "#1f7a80"` (six-digit hex) and an optional `"tint_strength"` from 0 to 1 (default 0.9). The live preview and the Blender render use the same blend. Items without a tint keep their original materials. A malformed value is dropped when the pack loads, with a warning in the server log.

---

## 4. Discovery & Precedence Order

Packs are discovered and merged in strict order (higher tier / higher `priority` wins on duplicate slugs):

1. **Built-in Core Starter Pack** (`id: "core"`, `priority: 0`).
2. **User Pack Registry** — `~/.config/veil-studio/packs.json` (or `$VEIL_STUDIO_CONFIG_DIR/packs.json`):

   ```json
   {
     "packs": [
       { "path": "/path/to/noir-expansion", "enabled": true, "allowed_roots": ["/path/to/noir-library"] }
     ]
   }
   ```

3. **Environment & CLI Overrides** (highest precedence) — `VEIL_PACK_DIRS` (`:` on Linux/macOS, `;` on Windows) and repeated `--pack-dir <path>` flags.

By default, `content_root` and entries in `cast_refs_dirs` must be relative to the selected folder. Traversal, symlink components and symlinked descriptors are rejected. For a separate asset library, give the descriptor an absolute path and pass `--allow-pack-root /path/to/library` on startup. Repeat the flag for separate cast directories. CLI approvals apply to **all mounted packs** and include descendants, so choose narrow roots. For persistent approval scoped to one pack, add absolute directory paths to its `allowed_roots` array in the operator’s `packs.json` as shown above. Removing an entry revokes that approval on the next registry refresh. Independent CLI approvals still apply. The registry ignores `allowed_roots` in a pack’s own `pack.json`. A descriptor cannot grant itself permission. Invalid content roots skip the pack. Invalid cast paths skip only that entry. The server logs discovery warnings at startup and on rescan.

Click **Rescan All** in the Pack Manager, or **Rescan Packs** in **Engine Room** (or call `POST /api/packs/rescan`), to reload newly added packs without restarting the server.

---

## 5. Live Pack Manager

The **Packs** button in the header opens the Pack Manager. Every change applies to 3D Studio, Materials, Soundstage, Scene Composer and Pipeline Desk at once, and is saved in `packs.json` so it survives a restart.

### Turn packs on and off

Every pack has a switch, including Core. Turn Core off and a fantasy pack on, and the studio holds only the fantasy pack's content. Turn Core back on and everything returns. A pack that is off stays in the list, but its assets, materials, templates and presets leave the catalog, and scenes that need them will not load or render until it is on again.

| Source | Where it comes from | Can be removed |
|---|---|---|
| `core` | Ships with Veil Studio | No, only switched off |
| `linked` | A folder you mounted, or a `packs.json` entry | Yes. Only the link goes, never the folder |
| `imported` | A `.zip` unpacked by the studio | Yes, with its unpacked files |
| `env` | `VEIL_PACK_DIRS` or `--pack-dir` | No. Switch it off, or start the server without it |

### Import a `.zip` pack

Zip the pack folder and drop it on the Pack Manager. `pack.json`, `assets/` or `materials/` may sit at the top of the archive or inside one enclosing folder. If there is no `pack.json`, the studio writes one from the file name or the name you enter. The pack is unpacked into `<config dir>/imported-packs/<name>/`. Importing the same archive again adds a second copy under a new name.

An archive is refused as a whole, and nothing is left on disk, when it:

- is over 250 MiB, unpacks to more than 500 MiB or holds more than 2,000 entries
- contains an absolute path, a drive letter, a backslash, `..` or a symlink
- contains web pages, scripts, stylesheets or programs, such as `.html`, `.js`, `.css`, `.py`, `.sh`, `.exe` or `.so`
- contains a damaged PNG or a GLB that links to outside files
- points `content_root` or `cast_refs_dirs` outside the pack
- has no `pack.json`, `assets/` or `materials/`

Text and EXIF blocks are removed from every PNG. macOS extras (`__MACOSX`, `.DS_Store`) are skipped.

### Mount and remove folders

**Mount Folder** takes the full path of a pack folder on the computer that runs the studio. Paths that go through a symlink, the filesystem root and folders without pack content are refused.

**Remove** never deletes a linked folder, even if the request asks for it. Files are deleted only when the pack sits directly inside the studio's own `imported-packs` folder.

### API

| Route | Body | Result |
|---|---|---|
| `GET /api/packs` | none | `packs`, each with `id`, `title`, `version`, `priority`, `enabled`, `source`, `removable`, `toggleable`, `assets`, `cast`, `materials`, `templates` and `path` |
| `POST /api/packs/toggle` | `{"id": "core", "enabled": false}` | `packs` |
| `POST /api/packs/add` | `{"path": "/path/to/pack"}` | `pack`, `packs` |
| `POST /api/packs/import-zip` | The `.zip` bytes, with an `X-Filename` header and an optional `X-Title` | `pack`, `packs` |
| `POST /api/packs/remove` | `{"id": "my-pack", "delete_files": true}` | `packs` |

Refused requests return `400` with an `error` message, or `413` when the upload is too large.

### Packs or single imports?

A pack is shared by all projects. To add one character or texture to the open project only, use **+ Import** instead. See [Projects & Imports](../README.md#projects--imports).

---

## 6. Runtime Serving & Blender Multi-Pack Resolution

- **`GET /api/manifest`** returns the merged catalog (`schema_version`, `branding`, `packs`, `collections`, `assets`, `materials`, `skyboxes`, `backdrops`, `templates`, `stage`, `voices`).
- **`GET /packs/<pack_id>/<relpath>`** serves read-only files strictly from `<pack_root>/{assets,materials,stage}` with pre-resolve symlink rejection. Core assets continue serving from `../assets/...`, `../materials/...`, and `../stage/renders/...`.
- **Blender jobs (`compose_scene.py`, `swap_stage.py`)** receive an immutable job snapshot JSON containing `_resolved_paths` mapping every referenced GLB, Patina map directory, skybox, and backdrop to its exact path on disk — no copying or symlinking into Core is required.

---

## 7. Generating a Pack Manifest (`scripts/export_uv_pack_manifest.py`)

For an existing trusted studio checkout, generate a descriptor in a separate empty directory. The exporter runs code from that checkout and leaves the asset library in place.

```bash
python3 scripts/export_uv_pack_manifest.py /path/to/studio --out /path/to/my-pack
```

Verify the pack mounts cleanly without modifying Core:

```bash
veil-studio --server --host 127.0.0.1 --port 4331 --pack-dir /path/to/my-pack --allow-pack-root /path/to/studio
curl -s http://127.0.0.1:4331/api/packs
curl -s http://127.0.0.1:4331/api/health
```

Before sharing or publishing a pack publicly, strip embedded PNG workflow JSON, EXIF, and local workstation paths with:

```bash
python3 scripts/strip_png_metadata.py /path/to/my-pack
```

## Backlot sets

An enabled directory pack can provide a complete environment in place of the
modular room. Under the pack's content root, create one folder per set, such as
`sets/market_plaza/`. Use the same origin, scale and orientation in both models.

| File | Purpose |
| --- | --- |
| `set.json` | Required UTF-8 metadata, up to 64 KiB |
| `preview.glb` | Required self-contained browser model and Blender fallback |
| `thumb.png` | Optional browser thumbnail |
| `set.blend` | Optional full-detail Blender source, kept off the HTTP media route |

Use metres and Z up in the metadata, with XYZ dimensions in `bounds_m` and
an XYZ placement point in `spawn_pos`. For example, save this as `set.json`.

```json
{
  "slug": "market_plaza",
  "title": "Market Plaza",
  "category": "Urban",
  "description": "A stone arcade surrounds a raised square.",
  "bounds_m": [40, 20, 12],
  "spawn_pos": [2, 1, 0.3],
  "default_camera": "wide",
  "cameras": [
    {"id": "wide", "label": "Arcade Wide", "pos": [0, -10, 2],
     "target": [0, 0, 2], "lens_mm": 28}
  ]
}
```

The slug must match the folder. Slugs and unique camera IDs match
`^[a-z0-9][a-z0-9_-]{0,63}$`. Use printable single lines up to 120 characters
for title, category and labels, and 1024 for description. Bounds range from
0.001 to 1000 metres per axis. Coordinates range from −500 to 500 metres.
Spawn defaults to the origin. Supply up to 64 optional camera bookmarks with
12–200 mm lenses and at least 1 cm between position and target. If specified,
`default_camera` must name a bookmark. Avoid symlinks anywhere in the path.

Browse `GET /api/sets`, the manifest's `sets` array or MCP
`search_catalog(kind="set")`. Set `shell.mode` to `"backlot"` and
`shell.backlot_set` to the slug. Scale defaults to 1 and clamps to 0.1–10
(`backlot_scale`). Rotation around Z defaults to zero (`backlot_rot_deg`).
Set `backlot_use_set_lights` to JSON `false` to omit model lights. Studio
retains its camera and practical lights. Return to `"modular"` for room walls.

Use trusted, self-contained packs. Blender appends objects from the optional
source with script auto-execution disabled. Bake driver-dependent effects
before export. Set cameras are discarded, so publish viewpoints as bookmarks.

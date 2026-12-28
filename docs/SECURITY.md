# Security Model & Safe Deployment

Veil Studio is a **single-user local workstation application** that executes local binaries (Blender, FFmpeg, and optional audio/cloud CLIs) and manages files inside its configured workspace. It is designed to run on loopback (`127.0.0.1`) and must **never** be exposed directly to the public internet without an authenticating TLS proxy.

---

## 1. Loopback-Only Binding

- By default, `veil-studio`, `studio_server.py`, and `./launch_viewer.sh` bind strictly to `127.0.0.1`.
- Do not pass `--host 0.0.0.0` on shared or untrusted networks: the built-in server has no multi-user authentication layer.

---

## 2. Static File Allowlist & Symlink Guard

- Only explicit read-only asset trees are exposed over static HTTP:
  - Core: `/viewer/`, `/assets/`, `/materials/`, `/stage/renders/`, `/docs/`
  - Mounted packs: `/packs/<pack_id>/{assets,materials,stage}/`
- Repository source files (`studio_server.py`, `veil_studio/`, `scripts/`, `stage/*.py`), dotfiles (`.git`, `.env`), and raw `workspace/` paths are denied.
- Static handlers reject NUL bytes, backslashes, and `..` traversal segments.
- **Pre-resolve symlink checks** inspect every un-resolved path component before resolving, preventing symlinks from escaping an allowlisted directory.
- Pack descriptors cannot authorize external directories. Use repeated `--allow-pack-root` flags only for folders you trust every mounted pack to access. See [pack discovery](PACKS.md).
- Asset, material and stage routes reject directory indexes, web documents, scripts, styles and unknown extensions. Only approved media and JSON types display inline. SVG, Patina, Blender, Sculta, Markdown and text files download as sandboxed opaque bytes, including behind proxies that preserve only the content type.
- Imported files are served only from `/api/imports/file/<project>/`, by exact name and type: `assets/{custom,cast}/<slug>/<slug>.glb`, a material's `<slug>_sheet.png`, `maps/export.json` and `maps/<slug>_<channel>.png` under `materials/<slug>/`, `portraits/<slug>.{png,jpg,jpeg,webp}` and `audio/<slug>.{wav,mp3,ogg}`. Anything else in those folders returns 404, and symlinks are refused.
- Dynamic workspace media and scene downloads use opaque 16-hex IDs managed by the allowlisted `FileRegistry`.

---

## 3. CSRF, Origin & Host Protection

- **`Host` validation** accepts only loopback hostnames (`127.0.0.1`, `localhost`, `[::1]`) to mitigate DNS rebinding attacks.
- **Mutating `POST` routes** (such as `/api/files/delete`, `/api/upload`, `/api/imports/*`, `/api/packs/*`, `/api/projects/*`, `/api/colab/stop`, `/api/jobs/<id>/cancel`, `/api/stage/render`, `/api/previs/*`, `/api/rescue/*`, `/api/pipeline/*`, and `/api/sound/*`):
  - Reject `Sec-Fetch-Site: cross-site` and mismatched `Origin` headers.
  - Require `Content-Type: application/json` for JSON API endpoints so arbitrary web tabs cannot fire un-preflighted cross-origin requests.
  - Remain compatible with local owner-authenticated reverse proxies that intentionally strip the `Origin` header when forwarding to loopback.
- **Defensive HTTP headers** are sent on responses:
  - `X-Content-Type-Options: nosniff`
  - `Referrer-Policy: no-referrer`
  - `X-Frame-Options: SAMEORIGIN`

---

## 4. Input Validation & Subprocess Sanitization

- JSON routes validate field types and ranges before touching disk or queuing work, returning structured `400 Bad Request` JSON instead of unhandled `500` errors.
- Request bodies are capped (`256 KiB` for JSON payloads, `68 MiB` for material maps sent as JSON, `250 MiB` for media and pack uploads) with strict file-extension allowlists.
- Imports (`/api/imports/upload`) are checked by content as well as extension, and limited to 50 MiB for props, cast and audio, 100 MiB for material archives and 20 MiB for portraits. GLB files that link to outside addresses are refused, so opening a prop never contacts another server. File names with slashes, drive letters, control characters or a leading dot are refused.
- PNG text and EXIF blocks are removed on import, including every PNG inside an archive. JPEG and WebP portraits are stored unchanged, and so are JPEG and WebP images inside a pack, so any camera or location data in them stays. JPEG and WebP material maps are converted to PNG.
- Project slugs match `^[a-z0-9][a-z0-9_-]{0,63}$`. Project folders reached through a symlink are not opened.
- Pack and material archives are checked entry by entry and unpacked into a private staging folder, which is renamed into place only when everything passes. Absolute paths, drive letters, backslashes, `..`, NUL bytes, symlinks, web documents, scripts and programs are refused, along with archives over the limits in the table below. A refused archive leaves nothing behind.

  | Archive | Compressed | Unpacked | Entries |
  |---|---|---|---|
  | Pack (`/api/packs/import-zip`) | 250 MiB | 500 MiB | 2,000 |
  | Material (`/api/imports/upload`) | 100 MiB | 200 MiB | 2,000 |

- An imported pack cannot point `content_root` or `cast_refs_dirs` at folders outside itself, and cannot use the Core pack's id.
- Deleting is limited to files the studio created:
  - `/api/packs/remove` refuses Core. It deletes files only for packs directly inside `<config dir>/imported-packs/`, and never for linked folders, whatever the request says.
  - `/api/imports/delete` works only inside the open project's `imports/` folder. Core and pack content cannot be deleted.
  - `/api/projects/delete` refuses the Default project.
  - None of them follow symlinks.
- `packs.json` is written with owner-only permissions and replaced in one step. It holds folder paths, and `GET /api/packs` returns them, so anyone who can open the studio can see where your packs are stored.
- All subprocesses invoke executable argv lists with `shell=False`, reject NUL bytes (`\x00`), and guard free-text fields against leading-dash (`-`) CLI flag injection.
- Title cards compile only the templates built into `scripts/bloodshot_card.py`. User text is limited to letters, digits and simple punctuation, and is placed in string constants. No route accepts Bloodshot source code.
- Missing optional tools (such as Blender, FFmpeg, or Colab CLIs) fail fast at preflight with `503 Service Unavailable` and clear setup details instead of crashing inside a background job.
- The frontend uses DOM nodes and text content instead of parsing untrusted HTML or executing dynamic code to prevent DOM XSS.

---

## 5. Secrets & Asset Metadata Hygiene

- Keep API keys (such as `ELEVENLABS_API_KEY`) out of git repositories and pack directories. Load them through your shell environment or a `chmod 600` file referenced by `VEIL_STUDIO_ENV_FILE`.
- Blender Cycles renders and AI image generators often embed workstation file paths, EXIF blocks, or workflow JSON inside PNG `tEXt` / `iTXt` / `zTXt` / `eXIf` chunks. Always run `scripts/strip_png_metadata.py` before publishing assets or screenshots.

---

## 6. Running Safely Behind a Local Reverse Proxy or Tailscale Serve

To access Veil Studio remotely from your own devices:

1. **Keep the backend on loopback:**

   ```bash
   veil-studio --server --host 127.0.0.1 --port 4329
   ```

2. **Enforce authentication and TLS at the proxy layer.** For example, use **Tailscale Serve** gated by your tailnet ACLs, or a local owner-authenticated reverse proxy.
3. **Subpath proxy contract:** The viewer resolves API calls and assets using relative URLs (`../api/...`, `../assets/...`, `../materials/...`, `../packs/...`), so mounting under a subpath prefix (such as `/studio/`) works without rewriting JS bundles. Ensure your proxy:
   - Forwards `Range`, `Content-Type`, and `X-Filename` headers (needed for MP4 video scrubbing and uploads). Imports also send `X-Import-Kind` and `X-Title`, with the same values in the query string for proxies that drop them. Cast and material imports add `X-Cast-Group` and `X-Tile-Size`, and pack imports need `X-Filename` as a header.
   - Rewrites the root redirect `Location: viewer/` to `<prefix>/viewer/`.
   - Preserves `Host` as `127.0.0.1:4329` (or strips `Origin` only after verifying owner authentication at the proxy).
4. **Harden systemd services:** Run as an unprivileged user with `UMask=0077`, `NoNewPrivileges=yes`, and restricted permissions on `VEIL_STUDIO_ENV_FILE` and your workspace directory (see [INSTALL.md](INSTALL.md)).

## Provider credentials and outbound requests

Use the write-only key fields in [Settings](PROVIDERS.md). The local secret store atomically replaces `secrets.json` using owner-only mode `0600`. The file is plaintext. Protect its backups and restrict access to the workstation account. Clearing a saved key can expose an environment fallback to Studio. Revoke a compromised key with its issuer.

The API returns key status only. Job logs and error messages redact configured secret values of at least eight characters and recognized credential patterns. Avoid placing secrets in prompts, URLs, workflow JSON, filenames, tool arguments or ordinary settings. Redaction cannot recognize every transformed value. Treat tool paths as executable code and configure only trusted binaries.

The provider network guard (`net_guard`) checks schemes and resolved addresses before requests, validates redirects and keeps credential headers off redirected requests. Use HTTPS for external services. Enable private network access only for trusted destinations. Link-local metadata addresses, multicast and unspecified addresses remain blocked. Media downloads are size-limited and checked against file signatures before installation.

Connection tests contact the configured service. Remote generation can send prompts and selected media off the workstation and incur charges. Review webhook destinations and provider permissions before enabling them. Host, Origin, fetch-site and JSON content-type checks protect the settings, connection-test and job submission routes against cross-site requests. Local processes still have access to the loopback API.

# Drop-in bridges

Plugins run trusted Python in the Studio process and JavaScript in the Studio origin. Review every file before enabling one. API permissions help prevent mistakes. They cannot sandbox code or revoke JavaScript already running in an open tab. Reload open tabs after toggling a bridge. Content packs remain data-only.

## Install and approve

From a source checkout, copy one example into a new folder under the configuration directory.

```sh
mkdir -p ~/.config/veil-studio/plugins
cp -R examples/plugins/flow-bridge ~/.config/veil-studio/plugins/
```

Edit the installed example's empty `ENDPOINT` to point to your public HTTPS adapter. Keep credentials out of URLs, source files and manifests. Use a terminal in the checkout to store the credential privately. Replace the secret name for another adapter as described in its README.

```python
from getpass import getpass
from pathlib import Path
from veil_studio.settings import SecretStore

store = SecretStore(Path.home() / ".config" / "veil-studio")
store.set("plugin:flow-bridge:flow_api_key", getpass("Adapter token: "))
```

Open **Settings → Bridges & Plugins**. New installations start disabled. Review the permissions and SHA-256, then enable and reload. The hash covers every regular file in sorted relative-path order, including documentation. Keep caches, logs and generated files elsewhere. Links are rejected. Studio saves the approved hash and approval time in private `plugins.json`. A changed hash disables the plugin. Inspect the changes before reapproving. API clients should pass the reviewed digest as `approve_hash` to the toggle or reapprove endpoint to catch intervening edits.

## Build a bridge

Use a folder name matching `^[a-z0-9][a-z0-9_-]{0,47}$`. Its `manifest.json` must use the same ID. Omit unused entry files and request only the permissions needed.

```json
{
  "id": "sample",
  "title": "Sample",
  "version": "1.0.0",
  "description": "Check the local bridge.",
  "author": "Community",
  "backend": "plugin.py",
  "frontend": "ui.js",
  "permissions": ["routes", "toolbar"],
  "requires_secrets": []
}
```

In `plugin.py`, register handlers once. Studio supplies the query and JSON body in that order. Handlers return an HTTP status and JSON object.

```python
def register(ctx):
    ctx.add_route("GET", "check", lambda query, body: (200, {"ok": True}))
```

| PluginContext member | Access |
| --- | --- |
| `plugin_id` | Manifest ID |
| `add_route(method, subpath, handler)` | `routes` for GET or POST under `/api/plugins/<id>/`. Use relative segments and avoid the reserved static prefix. |
| `register_provider(provider)` | `provider` for a provider with ID `plugin:<id>` |
| `submit_job(...)` | `jobs` forwards to the Studio job manager |
| `files.resolve_id(fid)`, `files.scan()` | `files_read` for registered media and a copied inventory |
| `settings` | Read-only view of the supplied `plugins.<id>` section. The stock settings schema has no custom sections yet, so examples keep endpoint defaults in reviewed source. |
| `secrets.get(name)` | Only declared names, read from `plugin:<id>:<name>`. Never return credentials or remote diagnostics. |

Use `net_guard.safe_http_request` and unredirected authorization headers for exports. See [Flow](../examples/plugins/flow-bridge/README.md) and [Foundry](../examples/plugins/veil-bridge/README.md) for the receiver formats.

## Browser entry

Studio imports enabled frontend modules on startup. Use the frozen `window.VeilStudioPlugins` API and declare the matching frontend permission. A frontend requires at least one of `toolbar`, `tab`, or `provider`. The browser API is shared by all trusted modules. Use unique IDs and render untrusted labels with `textContent`.

```js
window.VeilStudioPlugins.registerToolbarAction({
  id: 'sample-check', target: 'topbar', label: 'Check bridge',
  async onClick() {
    const response = await fetch('../api/plugins/sample/check');
    window.alert(response.ok ? 'Bridge ready' : 'Check failed');
  },
});
```

Toolbar targets include `topbar`, `dailies` and `composer`. Filter items with `match(item)`. Use `registerTab({id, label, mount(container, studio)})` for a workspace tab and `registerProviderUI(providerId, {renderOptions, collectParams})` for job options. Studio reads registrations with `getToolbarActions(target)`, `getTabs()` and `getProviderUI(providerId)`. Relative module assets are served under `../api/plugins/<id>/static/`. Only JS, MJS, CSS, SVG and JSON files are eligible, so treat those files as public.

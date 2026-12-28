# Foundry VTT export

Send a battlemap, backdrop or cutscene to a Foundry webhook. This adapter requires your own public HTTPS receiver. It accepts a bearer-authenticated JSON POST with `name`, base64 `data` and `kind` (asset kind (battlemap, backdrop or cutscene)). Return a 2xx response under 64 KiB. Media is limited to 25 MiB.

Copy this folder into the plugins directory. Set `ENDPOINT` in the installed plugin.py to the full receiver URL without credentials. Store the token as `plugin:veil-bridge:foundry_api_key` using [the private setup steps](../../../docs/PLUGINS.md). Review and approve the installed files, reload Studio and choose **Send to Foundry** on a matching daily. Confirm only media intended for that receiver.

# Storyboards for Flow

Send a frame and prompt to a storyboard service. This adapter requires your own public HTTPS receiver. It accepts a bearer-authenticated JSON POST with `name`, base64 `data` and `prompt` (storyboard prompt). Return a 2xx response under 64 KiB. Media is limited to 25 MiB.

Copy this folder into the plugins directory. Set `ENDPOINT` in the installed plugin.py to the full receiver URL without credentials. Store the token as `plugin:flow-bridge:flow_api_key` using [the private setup steps](../../../docs/PLUGINS.md). Review and approve the installed files, reload Studio and choose **Export frame** on a matching daily. Confirm only media intended for that receiver.

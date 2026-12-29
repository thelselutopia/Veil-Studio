# Veil Studio MCP

The AI Set-Dresser assembles a first take. The human Director opens it in Scene Composer, adjusts the blocking and signs off on the shot. The adapter uses Python 3.10+ and the standard library. Follow the [quick start](../README.md#quick-start) first.

## Choose one connection

```sh
veil-studio mcp
```

The client starts a private Studio on an ephemeral IPv4 loopback port. It uses the usual workspace and configuration (default `~/.config/veil-studio`). Use `--config-dir DIR` for another configuration or set `VEIL_STUDIO_WORKSPACE` to separate project files. Closing stdin, SIGINT or SIGTERM stops the embedded server and cancels unfinished jobs. Keep the client connected while rendering.

Already have Studio open? Attach to that instance so both sides share the project, packs and queue. Avoid running two servers on the same workspace.

```sh
veil-studio mcp --url http://127.0.0.1:4329
```

Use the window's actual port. Only HTTP origins on `127.0.0.1`, `localhost` (pinned to IPv4) and `[::1]` are accepted. Paths, credentials, queries, fragments and redirects are refused. Use a trusted Studio instance and the same configuration directory for local redaction. Disconnecting leaves the attached server running.

## Connect a client

Use an absolute executable path if the GUI cannot find `veil-studio`. From a checkout you can also run `python -m veil_studio mcp`. The server waits for JSON-RPC on stdin. It supports MCP 2024-11-05 and 2025-03-26 with newline JSON or Content-Length framing.

### Claude Desktop and Cursor

Merge this entry into Claude Desktop's `claude_desktop_config.json` or Cursor's project `.cursor/mcp.json`. Restart or reload the client.

```json
{
  "mcpServers": {
    "veil-studio": { "command": "veil-studio", "args": ["mcp"] }
  }
}
```

For an open Studio window use this version instead.

```json
{
  "mcpServers": {
    "veil-studio": { "command": "veil-studio", "args": ["mcp", "--url", "http://127.0.0.1:4329"] }
  }
}
```

### Codex

Choose one registration command.

```sh
codex mcp add veil-studio -- veil-studio mcp
```

```sh
codex mcp add veil-studio -- veil-studio mcp --url http://127.0.0.1:4329
```

### Orca

Add a local stdio MCP server named `veil-studio`. Enter command `veil-studio` and argument `mcp`. For an attached session enter each argument from this server entry separately.

```json
{"command":"veil-studio","args":["mcp","--url","http://127.0.0.1:4329"]}
```

If using a single command field, paste either command under **Choose one connection**. Verify the connection with `studio_status`.

## Teach the agent and stage a take

Point the agent at [skills/veil-studio/SKILL.md](../skills/veil-studio/SKILL.md) or copy the entire `skills/veil-studio` folder into the client's skills directory, for example `.claude/skills/` or `.agents/skills/` in a project. Reload skills. The instructions also work as a context file for Antigravity or Orca.

> Inspect my active packs. Create a project called Night Shift, find a diner template and save a new take called night_shift with a warm practical light over the counter. Verify the saved scene and tell me how to open it. Stay local.

Save any human edits before switching projects. Refresh the saved scene list or reopen Scene Composer and load the named take. Saving updates the project on disk and leaves the current editor buffer alone.

## Free tools

Results are JSON inside MCP text content. Use returned IDs and slugs exactly.

| Tool | Arguments and behavior |
| --- | --- |
| `studio_status` | Health, active project and job, queue length, pack counts and ready providers |
| `list_projects` | Projects with scene, import and output counts and remembered packs |
| `create_project` | `title`, optional `switch` (default true) |
| `switch_project` | `id` restores remembered pack selection and reports `packs_switched` |
| `list_packs` | Installed packs, enabled flags, sources and content counts |
| `toggle_pack` | `id`, boolean `enabled` changes the live selection |
| `search_catalog` | Optional `kind` (all, prop, cast, material, preset, template), `query`, `category`, `limit` (1–100, default 25) |
| `list_scenes` | Saved names and enabled starter templates |
| `get_scene` | Exactly one of `name` or `template_id` |
| `save_scene` | `name`, full `scene` object. Creates or replaces a validated scene. Match the internal name or omit it |
| `list_poses` | Built-ins, 15 Mixamo joints, five grips and custom poses |
| `save_custom_pose` | `title`, optional `base_pose`, `bone_rotations` (XYZ degrees), `hand_grips` |
| `render_still` | `scene_name`, optional `wait` (false), `timeout_s` (10–300, default 120). Local Blender Cycles only |
| `list_dailies` | Optional `kind` (all, image, video, audio, portrait), `limit` (1–50, default 20) |

## Spending and privacy

The default 14 tools cannot submit paid provider jobs. Local rendering uses Studio's Composer render endpoint and requires Blender. A wait timeout leaves the job running while Studio stays open.

Only launching with `--allow-paid` adds `run_pipeline_job`. It accepts `job_type`, `mode`, `provider` and a `params` object passed as job inputs to `/api/jobs/execute`. It returns a job ID and status. **Enabling this permits real charges without another server prompt.** Require explicit human approval before submitting a paid job. Restart without the flag to disable it.

No MCP tool reads or writes provider credentials. Keep keys in Studio settings. Your AI client receives tool results including project names and scene data, so choose a client appropriate for your material.

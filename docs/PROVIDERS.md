# Choosing a provider

Open **Settings** to set tool paths, local service URLs and defaults for image, video, voice and lip-sync, audio, and titles. Changes apply to new requests immediately. Use **AI Providers & Keys** to enable an adapter, enter a key if needed, and run **Test Connection**. This read-only check submits no generation job. A successful probe cannot guarantee model access, quota or output quality.

Choose a specific provider in Pipeline Desk to control where inputs go. **Auto** uses only local tools ($0). Paid providers require explicit selection. Check the destination and billing terms before sending prompts, portraits, audio or footage. Keep cloud providers disabled for local-only work.

| Provider | Setup and use |
|---|---|
| Local Free (`local_free`) | Point Studio at Blender and FFmpeg. Configure earshot for effects, ACE-Step for audio, ZONOS3 for speech or Bloodshot for titles as needed. Local tools require no provider key. |
| Google Gemini (`google_gemini`) | Save `GEMINI_API_KEY`. Choose Nano Banana or Imagen for stills and Gemini Omni (default `gemini-omni-1.2-flash`) for video. To refine a previous take, keep the video and its sibling `<stem>.meta.json` together in project outputs. The selector uses the interaction ID to continue the remote conversation. |
| Colab CLI (`colab_cli`) | Install and authenticate the CLI and configure the helper paths for your workflows. GPU sessions consume compute units. The Colab strip in Auto mode requires an enabled adapter and an available CLI. Select Always or Never to override it. |
| RunPod Serverless (`runpod`) | Save `RUNPOD_API_KEY`, supply an endpoint ID per job type and choose a payload preset matching your worker. Check worker pricing before submitting. |
| ComfyUI (`comfyui`) | Set the server URL, select workflows and supply `COMFYUI_API_KEY` if required. Restrict private network access to a trusted local or LAN instance. Review workflow nodes before use. |
| ElevenLabs (`elevenlabs`) | Save `ELEVENLABS_API_KEY`, select a model and map voice roles to voice IDs. Check your account quota for dialogue and effects. |
| Open HTTP Webhooks (`http:<id>`) | Start from a fal.ai, Replicate or Higgsfield template. Verify the target host, supported jobs, request fields and output mapping against your endpoint. Save credentials separately under a dedicated `custom:<id>` key. Templates are starting points and require an account with the chosen service. |

## Keys and configuration

Studio stores non-secret preferences in `settings.json` and writes keys to `secrets.json` with owner-only permissions (`0600`) in the configuration directory (default `~/.config/veil-studio`). These are plaintext files. Keep the directory private and outside projects and packs. The API reports only whether a key is configured, its source and update time.

Stored keys take precedence over environment variables and the configured environment file or `.env`. Gemini also recognizes `GOOGLE_API_KEY`. **Clear** removes the saved override. If a fallback exists, the key will still appear configured. Remove that fallback too if you want to disable access.

## HTTP clients

Read `GET /api/providers` for enabled providers, readiness, modes, option schemas, defaults and webhook templates. Inspect `GET /api/settings` for tool probes and key status. Send partial preferences to `POST /api/settings` and individual key changes to `POST /api/settings/secrets`. Use JSON and the same origin for all POSTs.

For example, a client with a configured local effects bank can send this body to `POST /api/jobs/execute`, replacing the sound ID with a catalog entry.

```json
{
  "job_type": "audio",
  "mode": "sfx",
  "provider": "local_free",
  "inputs": {"sound_id": "catalog-id"},
  "options": {}
}
```

A successful submission returns HTTP 200 with a job. Follow it in `GET /api/jobs`. Invalid parameters return 400 and unavailable providers return 503. The job keeps the output folder of the project active at submission. Legacy Pipeline, Previs, Rescue and Sound submissions retain HTTP 202 and accept optional `provider` and `provider_options` fields.

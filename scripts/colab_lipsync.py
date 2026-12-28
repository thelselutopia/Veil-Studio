#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["boto3", "numpy", "pillow"]
# ///
"""Drive a still with a recording or a locally synthesized ElevenLabs v4 line.

The lab's two-stage LTX-2.5 graph runs on a dedicated headless Colab session.
--dry-run prints the graph offline, assuming four seconds for unsynthesized text.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

if __package__:     # imported by the server
    from . import sound_dept
    from .colab_h3_i2v import ensure_dependencies, previs_dir
else:
    import sound_dept
    from colab_h3_i2v import ensure_dependencies, previs_dir

STATE = Path.home() / ".cache/veil-studio-lipsync/state.json"
BUCKET = os.environ.get("VEIL_STUDIO_R2_BUCKET", "my-studio-models")
VOICES = sound_dept.ELEVENLABS_VOICES
GPUS = ("A100", "G4", "L4")
AUDIO_FORMATS = {".wav": "wav", ".mp3": "mp3", ".flac": "flac", ".ogg": "ogg", ".m4a": "mov"}
UNET = "ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors"
CLIP = "gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors"
AUDIO = "ltx-2.5-audio-vae-bf16.safetensors"
VIDEO = "ltx-2.5-video-vae-bf16.safetensors"
UPSCALE = "ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors"
MODELS = ("models/diffusion_models/" + UNET, "models/text_encoders/" + CLIP,
          "models/vae/" + AUDIO, "models/vae/" + VIDEO, "models/latent_upscale_models/" + UPSCALE)
NEG = ("pc game, console game, video game, cartoon, childish, ugly, blurry, distorted mouth, "
       "extra teeth, still image, subtitles, text")


def ltx(j):
    """lipsync-lab/run_lab.py ltx(), preserving node order and the two zero audio masks."""
    graph = {}

    def node(kind, **inputs):
        key = str(len(graph) + 1)
        graph[key] = {"class_type": kind, "inputs": inputs}
        return [key, 0]

    w, h = j.get("w", 960), j.get("h", 544)
    length = 1 + int(j["dur"] * 24 + 7.999) // 8 * 8
    model = node("UNETLoader", unet_name=UNET, weight_dtype="default")
    clip = node("CLIPLoader", clip_name=CLIP, type="ltxv", device="default")
    audio_vae = node("VAELoader", vae_name=AUDIO)
    video_vae = node("VAELoader", vae_name=VIDEO)
    upscale = node("LatentUpscaleModelLoader", model_name=UPSCALE)
    cond = node("LTXVConditioning", positive=node("CLIPTextEncode", clip=clip, text=j["prompt"]),
                negative=node("CLIPTextEncode", clip=clip, text=NEG), frame_rate=24)
    image = node("ImageScale", image=node("LoadImage", image=j["image"]), upscale_method="lanczos",
                 width=w * 2, height=h * 2, crop="center")
    audio = node("TrimAudioDuration", audio=node("LoadAudio", audio=j["audio"]),
                 start_index=0, duration=length / 24)
    encoded = node("LTXVAudioVAEEncode", audio=audio, audio_vae=audio_vae)
    pre = node("LTXVPreprocess", image=image, img_compression=18)
    latent = node("EmptyLTXVLatentVideo", width=w, height=h, length=length, batch_size=1)
    first = node("LTXVImgToVideoInplace", vae=video_vae, image=pre, latent=latent, strength=0.7, bypass=False)

    def sample(video, sigmas, seed):
        noise = node("RandomNoise", noise_seed=seed)
        guide = node("CFGGuider", model=model, positive=cond, negative=[cond[0], 1], cfg=1)
        sampler = node("KSamplerSelect", sampler_name="euler")
        schedule = node("ManualSigmas", sigmas=sigmas)
        mask = node("SolidMask", value=0, width=1024, height=1024)
        locked = node("SetLatentNoiseMask", samples=encoded, mask=mask)
        av = node("LTXVConcatAVLatent", video_latent=video, audio_latent=locked)
        sampled = node("SamplerCustomAdvanced", noise=noise, guider=guide, sampler=sampler,
                       sigmas=schedule, latent_image=av)
        return node("LTXVSeparateAVLatent", av_latent=sampled)

    low = sample(first, "1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0", j["seed"])
    enlarged = node("LTXVLatentUpsampler", samples=low, upscale_model=upscale, vae=video_vae)
    second = node("LTXVImgToVideoInplace", vae=video_vae, image=image, latent=enlarged, strength=1.0, bypass=False)
    high = sample(second, "0.909375, 0.725, 0.421875, 0.0", j["seed"] + 1)
    decoded = node("VAEDecodeTiled", samples=high, vae=video_vae, tile_size=512, overlap=64,
                   temporal_size=128, temporal_overlap=32)
    video = node("CreateVideo", images=decoded, fps=24, audio=audio)
    node("SaveVideo", video=video, filename_prefix="lab/" + j["name"], format="auto", codec="auto")
    return graph


def voice_id(voice, custom, stability):
    """Validate the same voice options for Studio and the standalone CLI."""
    if type(stability) not in (int, float) or not 0.2 <= stability <= 0.9:
        raise ValueError("Stability must be between 0.2 and 0.9")
    if voice == "custom":
        if not isinstance(custom, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", custom):
            raise ValueError("Enter a valid ElevenLabs custom voice ID")
        return custom
    name = sound_dept.voice_name(voice) if isinstance(voice, str) else None
    if name not in VOICES or custom not in (None, ""):
        raise ValueError("Select a valid voice for the dialogue")
    return VOICES[name]


def synthesize(path, vid, text, stability):
    # The key stays in this process. It is never put in a job spec or on a command line.
    key = sound_dept.studio_settings().get("ELEVENLABS_API_KEY")
    if not key:
        raise RuntimeError("Missing ELEVENLABS_API_KEY. Set it in the environment or in the studio's .env file")
    payload = {"text": text, "model_id": "eleven_v4", "voice_settings": {"stability": stability}}
    req = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{vid}?output_format=mp3_44100_192",
        data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", "User-Agent": "python-client"})
    req.add_unredirected_header("xi-api-key", key)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=120) as response:
                path.write_bytes(response.read())
            return
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code != 429 or attempt == 3:
                raise RuntimeError(f"ElevenLabs synthesis failed (HTTP {exc.code})") from None
            time.sleep(4 * (attempt + 1))
        except OSError:
            raise RuntimeError("Unable to retrieve the ElevenLabs recording") from None


def prepare_audio(source, wav, *, generated):
    """Keep uploaded recordings on their original timeline. Trim only generated lines."""
    fmt = AUDIO_FORMATS[source.suffix.lower()]
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", fmt, "-i", str(source.resolve()), "-vn"]
    if generated:
        trim = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,areverse"
        cmd += ["-af", f"{trim},{trim},loudnorm=I=-18:TP=-2:LRA=11,aresample=48000"]
    try:
        subprocess.run(cmd + ["-map_metadata", "-1", "-ac", "1", "-ar", "48000", str(wav)],
                       check=True, capture_output=True)
        duration = float(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(wav)
        ], stderr=subprocess.PIPE))
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("Unable to decode the line. Check the recording, ffmpeg and ffprobe.") from None
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError("The recording is empty")
    return duration


def build_graph(a, duration, image, audio):
    return ltx(dict(name="lipsync", image=image, audio=audio, dur=duration,
                    w=a.width, h=a.height, prompt=a.prompt, seed=a.seed))


@contextmanager
def stage(transport, a, wav, duration, job):
    """Send only the speaker still, prepared WAV, signed transfers and acting graph."""
    prefix = "tmp-colab-lipsync/" + job + "/"
    result = prefix + "output.mp4"
    image_name = job + a.image.suffix.lower()
    audio_name = job + ".wav"
    inputs = {image_name: a.image, audio_name: wav}
    try:
        client = transport.s3_client()
    except Exception:
        raise RuntimeError("Check local rclone [r2] settings") from None

    def signed(key, method="get_object"):
        return client.generate_presigned_url(method, Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=3600)

    try:
        try:
            downloads = []
            for key in MODELS:
                size = client.head_object(Bucket=BUCKET, Key=key)["ContentLength"]
                downloads.append([key, signed(key), size, None])
            for name, path in inputs.items():
                client.upload_file(str(path), BUCKET, prefix + name)
                downloads.append(["input/" + name, signed(prefix + name), path.stat().st_size, None])
            graph = build_graph(a, duration, image_name, audio_name)
            # previs_remote.adapt_graph expects the dynamic widget spelling and
            # converts it back to codec on older ComfyUI installations.
            save = next(n["inputs"] for n in graph.values() if n["class_type"] == "SaveVideo")
            save["format.codec"] = save.pop("codec")
            spec = {"downloads": downloads, "graph": graph, "put": signed(result, "put_object")}
        except Exception:
            # SDK errors can contain signed URLs.
            raise RuntimeError("Could not stage LTX-2.5 models or inputs in R2") from None
        yield client, result, spec
    finally:
        keys = [prefix + name for name in inputs] + [result]
        try:
            response = client.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": k} for k in keys]})
            if response.get("Errors"):
                raise RuntimeError
        except Exception:
            raise RuntimeError(f"R2 cleanup failed for {prefix}") from None


def warm_session(transport, a):
    """Check reuse before billing for a voice. Caller holds the runtime lock."""
    state = transport.load_state()
    if state and state["runtime"] not in transport.active(cli_only=state.get("transport") == "cli"):
        STATE.unlink(missing_ok=True)
        state = None
    if a.reuse_session:
        if not state:
            raise RuntimeError("--reuse-session requires a live lip-sync runtime")
        if state["gpu"] != a.gpu:
            raise RuntimeError(f"Select {state['gpu']} to reuse the warm lip-sync GPU")
    elif state:
        raise RuntimeError("A lip-sync GPU is warm. Select Reuse warm GPU or stop it first.")
    return state


def release(transport, state):
    try:
        transport.execute(state["session"], "from google.colab import runtime; runtime.unassign()")
    except (RuntimeError, OSError, subprocess.SubprocessError):
        # The connection may disappear before the last cell replies.
        pass
    finally:
        transport.teardown(state)


def render(transport, a, directory):
    job = "lipsync-" + uuid.uuid4().hex
    # Claim a requested warm runtime before synthesis so preparation failures
    # release it too. Delay cold allocation until all local work has succeeded.
    with transport.locked(), ExitStack() as transfers:
        state = warm_session(transport, a)
        try:
            source = a.audio
            if not source:
                source = directory / "speech.mp3"
                print("Generating ElevenLabs v4 dialogue", flush=True)
                synthesize(source, voice_id(a.voice, a.custom_voice_id, a.stability), a.text, a.stability)
            wav = directory / "line.wav"
            duration = prepare_audio(source, wav, generated=not a.audio)
            print(f"LTX-2.5 on {a.gpu}, {duration:.3f} s of dialogue, seed {a.seed}", flush=True)
            client, key, spec = transfers.enter_context(stage(transport, a, wav, duration, job))
            state = state or transport.allocate(a.gpu)
            # The shared worker installs ComfyUI + ComfyUI-LTXVideo, stages
            # the models, queues the graph and returns its MP4 via signed PUT.
            transport.remote_job(state["session"], spec, job)
        finally:
            if state and not a.keep_session:
                release(transport, state)
            elif state:
                print("Lip-sync GPU kept warm. Reuse it or stop it in Pipeline Desk.", file=sys.stderr)
        partial = a.output.with_name("." + job + ".part")
        try:
            client.download_file(BUCKET, key, str(partial))
            if not partial.stat().st_size:
                raise RuntimeError
            partial.replace(a.output)
        except Exception:
            raise RuntimeError("Failed to retrieve lip-sync MP4 from R2") from None
        finally:
            partial.unlink(missing_ok=True)
    print(f"Saved {a.output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--audio", type=Path)
    source.add_argument("--text")
    parser.add_argument("--voice", type=sound_dept.voice_name, choices=[*VOICES, "custom"])
    parser.add_argument("--custom-voice-id")
    parser.add_argument("--stability", type=float, default=0.5)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--gpu", choices=GPUS, default="A100")
    parser.add_argument("--width", type=int, default=960)
    parser.add_argument("--height", type=int, default=544)
    parser.add_argument("--seed", type=int, default=secrets.randbits(32))
    parser.add_argument("--keep-session", action="store_true")
    parser.add_argument("--reuse-session", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Print offline ComfyUI graph JSON and exit")
    parser.add_argument("-o", "--output", type=Path, required=True)
    a = parser.parse_args()
    if not a.image.is_file() or a.image.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        parser.error("Expected an existing PNG, JPEG or WebP still")
    if not a.prompt.strip():
        parser.error("An acting prompt is required")
    if a.audio:
        if not a.audio.is_file() or a.audio.suffix.lower() not in AUDIO_FORMATS:
            parser.error("Expected an existing WAV, MP3, FLAC, OGG or M4A recording")
        if a.voice or a.custom_voice_id or a.stability != 0.5:
            parser.error("Voice options apply only to --text")
    else:
        if not a.text.strip() or not a.voice:
            parser.error("--text requires non-empty dialogue and --voice")
        try:
            voice_id(a.voice, a.custom_voice_id, a.stability)
        except ValueError as exc:
            parser.error(str(exc))
    if any(side <= 0 or side % 32 for side in (a.width, a.height)):
        parser.error("Width and height must be positive multiples of 32")
    if not 0 <= a.seed <= 2**64 - 2:
        parser.error("Seed and seed + 1 must fit unsigned 64-bit integers")
    if a.output.suffix.lower() != ".mp4":
        parser.error("Output must be an MP4 path")

    def interrupted(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        if not a.dry_run:
            ensure_dependencies(__file__)
        with tempfile.TemporaryDirectory(prefix="veil-lipsync-") as tmp:
            directory = Path(tmp)
            if a.dry_run:
                duration = prepare_audio(a.audio, directory / "line.wav", generated=False) if a.audio else 4.0
                print(json.dumps(build_graph(a, duration, a.image.name, "line.wav"), indent=2))
                return 0

            previs = previs_dir()
            from PIL import Image
            with Image.open(a.image) as still:
                still.verify()
            a.output.parent.mkdir(parents=True, exist_ok=True)
            sys.path.insert(0, str(previs))
            import previs_runtime as transport
            transport.STATE = STATE
            render(transport, a, directory)
    except KeyboardInterrupt:
        return 130
    except RuntimeError as exc:
        print(f"Lip-sync: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Lip-sync failed ({type(exc).__name__}). Check the still and local Colab tools.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

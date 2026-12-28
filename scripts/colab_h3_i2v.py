#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["boto3", "numpy", "pillow"]
# ///
"""MiniMax H3 first/last-frame rendering on a dedicated headless Colab runtime.

The graph builders and --dry-run are offline. Live runs use the workstation's
colab-previs transport, with independent H3 state and temporary R2 objects.
"""
from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path

STATE = Path.home() / ".cache/veil-studio-h3/state.json"
BUCKET = os.environ.get("VEIL_STUDIO_R2_BUCKET", "my-studio-models")
FL2VA = "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
REF2VA = "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
CLIP = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
VIDEO = "minimax_h3_video_vae_fp16.safetensors"
AUDIO = "minimax_h3_audio_vae_fp32.safetensors"
TURBO8 = "minimax_h3_fl2v_turbo_8step_v1.2_768p_comfyui_bf16.safetensors"
TURBO4 = "minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors"
DWD = "DWD_Ultraframe.safetensors"
UPSCALE = "h3_upscaler_lms_v0.1.safetensors"


def previs_dir():
    """Folder with the colab-previs modules.

    VEIL_STUDIO_COLAB_PREVIS may name that folder, its colab_previs.py, or a command on PATH.
    """
    setting = os.environ.get("VEIL_STUDIO_COLAB_PREVIS") or "colab-previs"
    path = Path(setting).expanduser()
    if not path.exists() and (command := shutil.which(setting)):
        path = Path(command)
    # A command is often a link into the real folder, so look beside both ends.
    for folder in (path, path.parent, path.resolve(), path.resolve().parent):
        if (folder / "previs_runtime.py").is_file():
            return folder.resolve()
    raise RuntimeError("colab-previs was not found. Set VEIL_STUDIO_COLAB_PREVIS to its folder "
                       "or to its colab_previs.py")


def ensure_dependencies(script):
    """Live runs need boto3, NumPy and Pillow. Restart through uv when this Python lacks them."""
    missing = [name for name in ("boto3", "numpy", "PIL") if importlib.util.find_spec(name) is None]
    if not missing:
        return
    uv = shutil.which("uv")
    if not uv or os.environ.get("VEIL_STUDIO_UV_RESTART"):
        raise RuntimeError("Install uv, or run: python3 -m pip install boto3 numpy pillow")
    command = [uv, "run", "--quiet", "--script", str(Path(script).resolve()), *sys.argv[1:]]
    env = {**os.environ, "VEIL_STUDIO_UV_RESTART": "1"}
    if os.name == "posix":
        sys.stdout.flush()
        os.execve(uv, command, env)     # same process, so the server can still cancel it
    raise SystemExit(subprocess.run(command, env=env).returncode)



def frames(duration):
    n = max(5, round(duration * 24))
    return n + (5 - n % 17) % 17


def node(kind, **inputs):
    return {"class_type": kind, "inputs": inputs}


def scale(source, width, height):
    return node("ImageScale", image=[source, 0], upscale_method="lanczos",
                width=width, height=height, crop="center")


def build_graph_turbo8(a, first, last):
    """TUG's FL2VA branch. Turbo4 changes only the adapter and step count."""
    w, h = 1280, 736
    turbo4 = a.engine == "turbo4"
    g = {
        "127": node("UNETLoader", unet_name=FL2VA, weight_dtype="default"),
        "128": node("CLIPLoader", clip_name=CLIP, type="minimax", device="default"),
        "119": node("VAELoader", vae_name=VIDEO),
        "120": node("VAELoader", vae_name=AUDIO),
        "145": node("LoraLoaderModelOnly", model=["127", 0], lora_name=TURBO4 if turbo4 else TURBO8,
                    strength_model=1.0),
        "150": node("LoadImage", image=first),
        "151": scale("150", w, h),
        "136": node("MiniMaxH3ImageToVideo", clip=["128", 0], vae=["119", 0], prompt=a.prompt,
                    width=w, height=h, length=frames(a.duration), first_frame=["151", 0]),
        "123": node("KSamplerSelect", sampler_name="euler"),
        "124": node("BasicScheduler", model=["145", 0], scheduler="simple", steps=4 if turbo4 else 8,
                    denoise=1.0),
        "129": node("RandomNoise", noise_seed=a.seed),
        "126": node("BasicGuider", model=["145", 0], conditioning=["136", 0]),
        "125": node("SamplerCustomAdvanced", noise=["129", 0], guider=["126", 0], sampler=["123", 0],
                    sigmas=["124", 0], latent_image=["136", 1]),
        "122": node("VAEDecode", samples=["125", 0], vae=["119", 0]),
        "121": node("VAEDecodeAudio", samples=["125", 0], vae=["120", 0]),
        "130": node("CreateVideo", images=["122", 0], audio=["121", 0], fps=24),
        "92": node("SaveVideo", video=["130", 0], filename_prefix="h3_i2v", format="auto", codec="auto"),
    }
    if last:
        g["152"] = node("LoadImage", image=last)
        g["153"] = scale("152", w, h)
        g["136"]["inputs"]["last_frame"] = ["153", 0]
    return g


def build_graph_dwd(a, first, last):
    """TUG dwd-3p1, realism, 1080p, use_vae5b=True. The I2V branch is silent."""
    # UltraFrame uses the Ref2VA base even with first/last-frame conditioning.
    g = {
        "2": node("UNETLoader", unet_name=REF2VA, weight_dtype="default"),
        "3": node("DWDUltraFrameLoader", model=["2", 0], adapter_name=DWD, adapter_strength=1.0,
                  shift_video=12.0, shift_audio=6.0, enable_sparse_attention=True,
                  dense_blocks="0, 1, 2, 3, 44, 45, 46, 47, 48, 49", sparse_tau=0.70,
                  sparse_start_percent=0.25, auto_download_if_missing=True,
                  attention_preset="Realism Dense10 (dense 0..3,44..49 | tau 0.70 | start 0.25 — Slower on Long Clips)"),
        "4": node("CLIPLoader", clip_name=CLIP, type="minimax", device="default"),
        "5": node("VAELoader", vae_name=VIDEO),
        "6": node("VAELoader", vae_name=AUDIO),
        "7": node("LatentUpscaleModelLoader", model_name=UPSCALE),
        "8": node("DWDUltraFrameConfig", mode="3+1 Cinema (4 steps — Max Quality)",
                  resolution_preset="Landscape 1080p (1920x1088 <- 1344x768)",
                  low_res_width=1344, low_res_height=768, high_res_width=1920, high_res_height=1088,
                  frames=frames(a.duration), snap_valid_frames=True, model=["3", 0]),
        "40": node("LoadImage", image=first),
        "12": node("KSamplerSelect", sampler_name="euler"),
        "13": node("RandomNoise", noise_seed=a.seed),
        "14": node("BasicGuider", model=["3", 0], conditioning=["10", 0]),
        "15": node("SamplerCustomAdvanced", noise=["13", 0], guider=["14", 0], sampler=["12", 0],
                   sigmas=["8", 5], latent_image=["10", 1]),
        "16": node("MiniMaxH3LatentUpscaleWithModel", model=["7", 0], samples=["15", 1],
                   width=["8", 2], height=["8", 3]),
        "17": node("RandomNoise", noise_seed=a.seed + 1),
        "18": node("BasicGuider", model=["3", 0], conditioning=["11", 0]),
        "19": node("SamplerCustomAdvanced", noise=["17", 0], guider=["18", 0], sampler=["12", 0],
                   sigmas=["8", 6], latent_image=["16", 0]),
        "20": node("VAEDecode", samples=["19", 0], vae=["5", 0]),
        "22": node("CreateVideo", images=["20", 0], fps=24),
        "92": node("SaveVideo", video=["22", 0], filename_prefix="h3_i2v", format="auto", codec="auto"),
    }
    if last:
        g["43"] = node("LoadImage", image=last)
    for i in (0, 1):
        width, height = ["8", 2 * i], ["8", 2 * i + 1]
        g[str(41 + i)] = scale("40", width, height)
        inputs = dict(clip=["4", 0], vae=["5", 0], prompt=a.prompt, width=width,
                      height=height, length=["8", 4], first_frame=[str(41 + i), 0])
        if last:
            g[str(44 + i)] = scale("43", width, height)
            inputs["last_frame"] = [str(44 + i), 0]
        g[str(10 + i)] = node("MiniMaxH3ImageToVideo", **inputs)
    return g


def build_graph(a, first, last):
    builder = build_graph_dwd if a.engine == "dwd" else build_graph_turbo8
    return builder(a, first, last)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def resolve_turbo8():
    """Resolve a public, signed HTTPS download locally. No HF token is needed."""
    url = "https://huggingface.co/lightx2v/Minimax-h3-Turbo/resolve/main/" + TURBO8
    request = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=20):
            return None
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (301, 302, 303, 307, 308):
            location = exc.headers.get("Location", "")
            try:
                target = urllib.parse.urlsplit(location)
            except ValueError:
                return None
            if (target.scheme == "https" and target.username is None and target.query
                    and (target.hostname or "").endswith((".hf.co", ".huggingface.co"))
                    and not re.search(r"\s", location)):
                return location
    except OSError:
        pass
    return None


@contextmanager
def stage(transport, a, job):
    """Stage only selected models and job-specific inputs. Always remove the temporary objects."""
    prefix = "tmp-colab-h3/" + job + "/"
    result = prefix + "output.mp4"
    keys = [result]
    try:
        client = transport.s3_client()
    except Exception:
        raise RuntimeError("Check local rclone [r2] settings") from None

    def signed(key, method="get_object"):
        return client.generate_presigned_url(method, Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=3600)

    def model(path):
        key = "models/" + path
        size = client.head_object(Bucket=BUCKET, Key=key)["ContentLength"]
        return [key, signed(key), size, None]

    try:
        try:
            dwd = a.engine == "dwd"
            downloads = [model("diffusion_models/" + (REF2VA if dwd else FL2VA)),
                         model("text_encoders/" + CLIP), model("vae/" + VIDEO), model("vae/" + AUDIO)]
            spec = {"downloads": downloads, "put": signed(result, "put_object"),
                    "install_dwd": dwd or a.keep_session}
            if dwd:
                downloads.extend([model("loras/" + DWD), model("latent_upscale_models/" + UPSCALE)])
            else:
                turbo_url = resolve_turbo8() if a.engine == "turbo8" else None
                backup = model("loras/" + TURBO4)
                if turbo_url:
                    spec["turbo8"] = ["models/loras/" + TURBO8, turbo_url, None, None]
                    spec["fallback"] = backup
                else:
                    if a.engine == "turbo8":
                        print("Turbo8 unavailable from Hugging Face. Using Turbo4 from R2.", file=sys.stderr)
                        a.engine = "turbo4"
                    downloads.append(backup)

            def upload(role, path):
                name = job + "-" + role + path.suffix.lower()
                key = prefix + name
                keys.append(key)
                client.upload_file(str(path), BUCKET, key)
                downloads.append(["input/" + name, signed(key), path.stat().st_size, None])
                return name

            first = upload("first", a.first_frame)
            last = upload("last", a.last_frame) if a.last_frame else None
            spec["graph"] = build_graph(a, first, last)
        except Exception:
            # SDK exceptions may include request URLs. Keep them out of Studio's logs.
            raise RuntimeError("Could not stage H3 models or images in R2") from None
        yield client, result, spec
    finally:
        try:
            response = client.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": k} for k in keys]})
            if response.get("Errors"):
                raise RuntimeError
        except Exception:
            raise RuntimeError(f"R2 cleanup failed for {prefix}") from None


@contextmanager
def session(transport, a):
    """Use colab-previs's named MCP allocation, CLI fallback, locking and verified teardown."""
    with transport.locked():
        state = transport.load_state()
        if state and state["runtime"] not in transport.active(cli_only=state.get("transport") == "cli"):
            STATE.unlink(missing_ok=True)
            state = None
        if a.reuse_session:
            if not state:
                raise RuntimeError("--reuse-session requires a live H3 runtime")
            if state["gpu"] != a.gpu:
                raise RuntimeError(f"Select {state['gpu']} to reuse the warm H3 runtime")
        elif state:
            raise RuntimeError("A warm H3 runtime exists. Select Reuse warm GPU or stop it first.")
        else:
            state = transport.allocate(a.gpu)
        try:
            yield state["session"]
        finally:
            if a.keep_session:
                print("H3 GPU kept warm. Reuse it or stop it in Pipeline Desk.", file=sys.stderr)
            else:
                try:
                    transport.execute(state["session"], "from google.colab import runtime; runtime.unassign()")
                except (RuntimeError, OSError, subprocess.SubprocessError):
                    # The connection may disappear before the final cell replies.
                    pass
                finally:
                    transport.teardown(state)


def colab_worker(remote, spec, status):
    """Runs on Colab only. Reuse the proven ComfyUI downloads, boot and MP4 queue."""
    import shutil
    import subprocess
    import sys
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    def report(message):
        tmp = status.with_suffix(".tmp")
        tmp.write_text(message)
        tmp.replace(status)

    def install(repo, dest):
        if not (dest / ".git").is_dir():
            subprocess.run(["git", "clone", "--depth", "1", "https://github.com/" + repo + ".git",
                            str(dest)], check=True)
        requirements = dest / "requirements.txt"
        if requirements.is_file() and not (dest / ".h3-ready").exists():
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(requirements)], check=True)
            (dest / ".h3-ready").touch()

    graph = spec["graph"]
    files = [remote.COMFY / item[0] for item in spec["downloads"] if item[0].startswith("input/")]
    try:
        report("Installing ComfyUI")
        if not shutil.which("aria2c"):
            subprocess.run(["apt-get", "-qq", "update"], check=True)
            subprocess.run(["apt-get", "-qq", "install", "-y", "aria2"], check=True)
        install("Comfy-Org/ComfyUI", remote.COMFY)
        # Install before the first boot of a warm session so it can switch engines.
        if spec["install_dwd"]:
            report("Installing DWD UltraFrame")
            for repo in ("Relic-Studios/ComfyUI-DWD-UltraFrame", "kijai/ComfyUI-SolAttn_triton"):
                install(repo, remote.COMFY / "custom_nodes" / repo.split("/")[-1])
        report("Staging H3 models and frames")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(remote.download, spec["downloads"]))
        if "turbo8" in spec:
            try:
                remote.download(spec["turbo8"])
            except remote.JobError:
                report("Turbo8 download failed. Falling back to Turbo4")
                remote.download(spec["fallback"])
                graph["145"]["inputs"]["lora_name"] = Path(spec["fallback"][0]).name
                graph["124"]["inputs"]["steps"] = 4
        report("Loading ComfyUI")
        remote.boot()
        # Newer SaveVideo schemas nest the codec under the format widget.
        schema = remote.get("/object_info/SaveVideo")["SaveVideo"]["input"]["required"]
        if "DYNAMIC" in str(schema["format"][0]):
            save = graph["92"]["inputs"]
            save["format.codec"] = save.pop("codec")
        steps = graph.get("124", {}).get("inputs", {}).get("steps")
        report(f"Sampling Turbo{steps}" if steps else "Sampling DWD Cinema")
        result = remote.queue(graph)
        files.append(result)
        report("Returning MP4")
        with result.open("rb") as stream:
            request = urllib.request.Request(spec["put"], data=stream, method="PUT",
                                             headers={"Content-Length": str(result.stat().st_size)})
            with urllib.request.urlopen(request, timeout=180):
                pass
        report("DONE")
    except remote.JobError as exc:
        report("ERROR " + str(exc))
    except Exception as exc:
        report("ERROR " + status.read_text() + " (" + type(exc).__name__ + ")")
    finally:
        for path in files:
            path.unlink(missing_ok=True)


def remote_job(transport, handle, spec, job):
    # Send the credential-free worker only. The local transport never travels.
    worker = (previs_dir() / "previs_remote.py").read_text(encoding="utf-8")
    source = f"""import json, sys, types
from pathlib import Path
remote = types.ModuleType('previs_remote')
exec({worker!r}, remote.__dict__)
{inspect.getsource(colab_worker)}
colab_worker(remote, json.load(sys.stdin), Path(sys.argv[1]))
"""
    status = "/content/" + job + ".status"
    # Start a detached worker to avoid the cell time limit. The signed links
    # are in stdin only, never subprocess arguments or captured logs.
    transport.execute(handle, f"""
import subprocess as _sp
def _start_h3():
    p = _sp.Popen(['python3', '-c', {source!r}, {status!r}], stdin=_sp.PIPE,
                  stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True)
    with p.stdin:
        p.stdin.write({json.dumps(spec)!r}.encode())
_start_h3()
del _start_h3
""")
    poll = f"""
from pathlib import Path as _Path
_s = _Path({status!r})
if _s.exists():
    print(_s.read_text())
"""
    last = None
    failures = 0
    deadline = time.monotonic() + 3300
    while time.monotonic() < deadline:
        time.sleep(10)
        try:
            message = transport.execute(handle, poll)
            failures = 0
        except (RuntimeError, OSError, subprocess.SubprocessError):
            failures += 1
            if failures >= 8:
                raise RuntimeError("Lost contact with Colab") from None
            continue
        if message == "DONE":
            return
        if message and message != last:
            if not re.fullmatch(r"[a-zA-Z0-9_., ()/-]{1,250}", message):
                raise RuntimeError("Unexpected Colab worker response")
            if message.startswith("ERROR "):
                raise RuntimeError(message)
            print(message, file=sys.stderr, flush=True)
            last = message
    raise RuntimeError("H3 job timed out")


def run(a):
    previs = previs_dir()
    ensure_dependencies(__file__)
    from PIL import Image

    for path in (a.first_frame, a.last_frame):
        if path:
            with Image.open(path) as image:
                image.verify()
    a.output.parent.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(previs))
    import previs_runtime as transport

    # The standalone CLI has its own process and never borrows a warm LTX GPU.
    transport.STATE = STATE
    job = "h3-" + uuid.uuid4().hex
    print(f"Preparing {a.engine} on {a.gpu}, {frames(a.duration)} frames, seed {a.seed}", flush=True)
    with stage(transport, a, job) as (client, key, spec):
        with session(transport, a) as handle:
            remote_job(transport, handle, spec, job)
        partial = a.output.with_name("." + job + ".part")
        try:
            client.download_file(BUCKET, key, str(partial))
            if not partial.stat().st_size:
                raise RuntimeError
            partial.replace(a.output)
        except Exception:
            raise RuntimeError("Failed to retrieve H3 MP4 from R2") from None
        finally:
            partial.unlink(missing_ok=True)
    print(f"Saved {a.output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first-frame", type=Path, required=True)
    parser.add_argument("--last-frame", type=Path)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--engine", choices=["turbo8", "turbo4", "dwd"], default="turbo8")
    parser.add_argument("--duration", type=float, default=4.5, help="Seconds (2–8), snapped to valid H3 frames")
    parser.add_argument("--seed", type=int, default=secrets.randbits(32))
    parser.add_argument("--gpu", choices=["A100", "G4", "H100"], default="A100")
    parser.add_argument("--keep-session", action="store_true")
    parser.add_argument("--reuse-session", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Print offline ComfyUI graph JSON and exit")
    parser.add_argument("-o", "--output", type=Path, required=True)
    a = parser.parse_args()
    if not a.prompt.strip():
        parser.error("A prompt is required")
    if not 2 <= a.duration <= 8:
        parser.error("Duration must be 2–8 seconds")
    if not 0 <= a.seed <= 2**64 - 1 - (a.engine == "dwd"):
        parser.error("Seed must fit an unsigned 64-bit integer, including DWD's second pass")
    for path in (a.first_frame, a.last_frame):
        if path and (not path.is_file() or path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp")):
            parser.error("Expected an existing PNG, JPEG or WebP frame")
    if a.dry_run:
        print(json.dumps(build_graph(a, a.first_frame.name, a.last_frame.name if a.last_frame else None), indent=2))
        return 0
    if a.output.suffix.lower() != ".mp4":
        parser.error("Output must be an MP4 path")

    def interrupted(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        run(a)
    except KeyboardInterrupt:
        return 130
    except RuntimeError as exc:
        print(f"H3: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"H3 failed ({type(exc).__name__}). Check frames and local Colab tools.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

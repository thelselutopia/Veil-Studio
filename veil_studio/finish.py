"""Project-scoped local finishing. Tool output is private, including on success."""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
from pathlib import Path

from .config import OUTPUTS_DIR, STUDIO_ROOT, runtime_env
from .jobs import release_process, start_process, terminate
from .projects import projects

STILL_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi"}
RULERS = threading.BoundedSemaphore(2)
METRICS = ("d40", "p50", "over", "S50", "C95", "hf50", "flat")
CAM_TIMEOUT = 900
CAP = 128 * 1024


def visible(job):
    return job["kind"] != "cam_finish" or job["meta"].get("project") == projects.active


def check_source(path, project):
    # Default is the parent of projects/, so containment alone is insufficient.
    if projects.active != project:
        raise ValueError
    root = projects.root(project)
    if path.is_relative_to(root):
        parts = path.relative_to(root).parts
        if not parts or parts[0] == "projects":
            raise ValueError
    elif not path.is_relative_to(STUDIO_ROOT / "stage" / "renders"):
        raise ValueError
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError


def source(registry, fid, extensions):
    if not isinstance(fid, str) or not re.fullmatch("[a-f0-9]{16}", fid):
        raise ValueError
    path = registry.current_media(fid)
    if not path or path.suffix.lower() not in extensions:
        raise ValueError
    check_source(path, projects.active)
    return path


def options(body):
    preset = body.get("preset", "bodycam-noir")
    if preset not in {"phone-handheld", "bodycam-noir", "cctv-grain", "calm-only"}:
        raise ValueError
    iso, ev = body.get("iso", 800), body.get("ev", 0)
    for value, low, high in ((iso, 50, 6400), (ev, -3, 3)):
        if type(value) not in (float, int) or not low <= value <= high:
            raise ValueError
    stamp = body.get("stamp", "")
    if not isinstance(stamp, str) or len(stamp) > 80 or any(not c.isprintable() for c in stamp):
        raise ValueError
    stamp = unicodedata.normalize("NFKC", stamp).strip()
    if stamp.startswith("-") or len(stamp) > 80:
        raise ValueError
    calm, ae = body.get("calm", False), body.get("ae", False)
    if not isinstance(calm, bool) or not isinstance(ae, bool):
        raise ValueError
    return dict(preset=preset, iso=iso, ev=ev, stamp=stamp, calm=calm, ae=ae)


def bounded(argv, timeout, staging, cancelled=lambda: False):
    """Drain both pipes independently, including when a child inherits a writer."""
    deadline = time.monotonic() + timeout
    if cancelled():
        raise InterruptedError
    scratch = Path(staging) / "tmp"
    scratch.mkdir(mode=0o700, exist_ok=True)
    if scratch.is_symlink() or scratch.resolve(strict=True) != scratch:
        raise ValueError
    env = runtime_env()
    env.update(dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(scratch)))
    proc = start_process(argv, cwd=STUDIO_ROOT, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    failed = threading.Event()
    output = bytearray()

    def drain(pipe, keep):
        remaining = CAP
        try:
            with pipe:
                while chunk := pipe.read(min(16384, remaining + 1)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        failed.set()
                        return
                    if keep:
                        output.extend(chunk)
        except OSError:
            failed.set()

    readers = [threading.Thread(target=drain, args=(pipe, keep), daemon=True)
               for pipe, keep in ((proc.stdout, True), (proc.stderr, False))]
    try:
        for thread in readers:
            thread.start()
        while proc.poll() is None or any(t.is_alive() for t in readers):
            if failed.wait(.04) or cancelled() or time.monotonic() >= deadline:
                raise TimeoutError
        if failed.is_set() or proc.returncode or cancelled():
            raise ValueError
        return bytes(output)
    finally:
        if proc.poll() is None or any(t.is_alive() for t in readers):
            terminate(proc)
        else:
            release_process(proc, cleanup_group=True)
        for thread in readers:
            if thread.ident:
                thread.join(2)


def audit(binary, path, profile):
    with tempfile.TemporaryDirectory(prefix=".finish-", dir=projects.path(OUTPUTS_DIR)) as folder:
        raw = bounded([binary, "stats", "--profile", profile, "--json", str(path)], 15, folder)
    records = json.loads(raw)
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        raise ValueError
    row = records[0]
    status = row["status"]
    if status not in ("PASS", "WARN", "FLAG") or not isinstance(row.get("flags", []), list):
        raise ValueError
    metrics = {k: row["metrics"][k] for k in METRICS}
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in metrics.values()):
        raise ValueError
    # Keep numeric comparisons only. Free-form diagnostic text can contain paths.
    flags = []
    for flag in row.get("flags", [])[:16]:
        match = re.match(r"([A-Za-z0-9]+)=[-0-9.]+ [<>] [-0-9.]+(?=:|$)", flag)
        if match and match[1] in metrics:
            flags.append(match[0])
    return dict(name=path.name, status=status, metrics=metrics, flags=flags)


def check_output(path, video):
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError
    with path.open("rb") as stream:
        header = stream.read(16)
        if video:
            # Reject truncated containers and files with only a type header.
            total, offset, boxes = path.stat().st_size, 0, set()
            for _ in range(4096):
                if offset == total:
                    break
                stream.seek(offset)
                box = stream.read(16)
                size = int.from_bytes(box[:4], "big")
                extended = size == 1
                if extended:
                    size = int.from_bytes(box[8:16], "big")
                if size < (16 if extended else 8) or offset + size > total:
                    raise ValueError
                if size > (16 if extended else 8):
                    boxes.add(box[4:8])
                offset += size
            if offset != total or not {b"ftyp", b"moov", b"mdat"} <= boxes:
                raise ValueError
        else:
            if not header.startswith(b"\xff\xd8\xff"):
                raise ValueError
            stream.seek(-2, 2)
            if stream.read() != b"\xff\xd9":
                raise ValueError
            try:
                from PIL import Image
            except ImportError:
                return
            stream.seek(0)
            with Image.open(stream, formats=["JPEG"]) as image:
                image.verify()


def run_cam(ctx, binary, path, project, opts, destination):
    check_source(path, project)
    video = path.suffix.lower() in VIDEO_EXTS
    with tempfile.TemporaryDirectory(prefix=".finish-", dir=ctx.output_dir) as folder:
        staged = Path(folder) / destination.name
        argv = [binary, "seq" if video else "still", str(path), str(staged),
                "--preset", opts["preset"], "--iso", str(opts["iso"]), "--ev", f'{opts["ev"]:.2f}']
        if opts["stamp"]:
            argv.append("--stamp=" + opts["stamp"])
        if video:
            argv.extend("--" + key for key in ("calm", "ae") if opts[key])
            probe = shutil.which("ffprobe", path=runtime_env()["PATH"])
            if probe:
                try:
                    audio = bounded([probe, "-v", "error", "-select_streams", "a", "-show_entries",
                                     "stream=index", "-of", "csv=p=0", str(path)], 5, folder, ctx.is_cancelled)
                except (OSError, ValueError):
                    audio = b""
                if audio.strip().partition(b"\n")[0].isdigit():
                    argv.extend(["--audio", str(path)])
        check_source(path, project)
        ctx.log("Processing clip" if video else "Processing still")
        if path.suffix.lower() == ".avi":
            # Older scene-craft releases accept MKV but reject the AVI suffix.
            remux = Path(folder) / "source.mkv"
            bounded(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0",
                     "-c:v", "copy", str(remux)], 60, folder, ctx.is_cancelled)
            argv[2] = str(remux)
            check_source(path, project)
        bounded(argv, CAM_TIMEOUT, folder, ctx.is_cancelled)
        check_output(staged, video)
        ctx.publish_finish(staged, destination, "video" if video else "image")

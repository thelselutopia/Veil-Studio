"""One FIFO worker per resource, with atomic public history snapshots."""
from __future__ import annotations

import json
from copy import deepcopy
import logging
import os
import queue
import re
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from stage.content_paths import checked_path

from . import windows_job
from .config import CACHE_DIR, OUTPUTS_DIR, ALLOWED_MEDIA_EXTS, runtime_env
from .files import FileRegistry
from .projects import ProjectError, projects
from .settings import SecretStore

LANES = ("local_fast", "local_blender", "cloud_colab", "cloud_api")


def lane_for(kind):
    if kind.startswith(("composer_", "stage_", "blender", "bloodshot_")) or kind == "previs_export":
        return "local_blender"
    if kind.startswith(("pipeline_", "colab_")) or kind in ("sound_foley", "rescue_alpha", "previs_render"):
        return "cloud_colab"
    return "local_fast"


def start_process(argv, **kwargs):
    if os.name == "nt":
        proc = subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, **kwargs)
        windows_job.attach(proc)
        return proc
    return subprocess.Popen(argv, start_new_session=True, **kwargs)


def terminate(proc, interrupt=False):
    if os.name == "nt":
        windows_job.close(proc, cancel=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGINT if interrupt else signal.SIGTERM)
            proc.wait(timeout=4)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        # Descendants may still own pipes or scratch files after their parent exits.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait(timeout=2)


def release_process(proc, *, cleanup_group=False):
    if os.name == "nt":
        windows_job.close(proc)
    elif cleanup_group and proc.returncode is not None:
        # A successful command may have left detached pipe-free helpers in its group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


class JobContext:
    def __init__(self, manager, jid, output_dir):
        self._manager = manager
        self.job_id = jid
        self.output_dir = output_dir
        self.cancel_event = threading.Event()
        self._hooks = []

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def log(self, msg: str) -> None:
        self._manager._append_log(self.job_id, msg)

    def publish_finish(self, staged, destination, role):
        """Commit the file and terminal state together with respect to cancellation."""
        manager = self._manager
        with manager._lock:
            if self.is_cancelled():
                raise InterruptedError
            projects.workspace_dir(self.output_dir)
            if destination.parent != self.output_dir or destination.exists() or destination.is_symlink():
                raise ValueError
            os.replace(staged, destination)
            try:
                entry = manager.registry.register(destination, "workspace")
            except Exception:
                destination.unlink(missing_ok=True)
                raise
            manager._jobs[self.job_id].update(status="done", returncode=0, finished_at=time.time(),
                                              outputs=[dict(entry, role=role)])

    def update_meta(self, patch: dict) -> None:
        manager = self._manager
        clean = manager._clean_meta(patch)
        with manager._lock:
            job = manager._jobs[self.job_id]
            job["meta"] = {**job["meta"], **clean}
            manager._persist()

    def register_cancel_hook(self, fn: Callable[[], None]) -> None:
        with self._manager._lock:
            if not self.is_cancelled():
                self._hooks.append(fn)
                return
        self._invoke(fn)

    def _invoke(self, fn):
        try:
            fn()
        except Exception as exc:
            self.log(f"[studio] Cancel hook failed: {exc}")

    def resolve_file(self, file_id: str) -> Path:
        path = self._manager.registry.resolve_id(file_id)
        if path is None:
            raise ValueError("Unknown file")
        return path

    def get_secret(self, key: str) -> str | None:
        store = self._manager.secret_store
        return store.get(key) if store else None

    def run_subprocess(self, argv: list[str], *, cwd: Path | None = None,
                       extra_env: dict[str, str] | None = None) -> int:
        return self._manager._subprocess(self.job_id, argv, cwd, extra_env)


class JobManager:
    def __init__(self, registry: FileRegistry, history_path=None, preflight=None, on_cloud_end=None,
                 secret_store: SecretStore | None = None):
        self.secret_store = secret_store
        self._contexts = {}
        self.registry = registry
        self.preflight = preflight
        self.on_cloud_end = on_cloud_end
        self._lock = threading.Lock()
        self._jobs = {}
        self._order = []
        self._procs = {}
        self._closed = False
        self._history = Path(history_path or CACHE_DIR / "jobs.json")
        projects.workspace_dir(self._history.parent, create=True)
        self._restore()
        self._queues = {lane: queue.Queue() for lane in LANES}
        self._workers = [threading.Thread(target=self._run_loop, args=(q,), name=lane, daemon=True)
                         for lane, q in self._queues.items()]
        for worker in self._workers:
            worker.start()

    def _restore(self):
        try:
            rows = json.loads(self._history.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(rows, dict):
            rows = rows.get("jobs")
        if not isinstance(rows, list):
            return
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue
            job = dict(kind="", title="", created_at=None, started_at=None, finished_at=None,
                       returncode=None, error=None, status="unknown", outputs=[], logs=[], meta={})
            job.update(row)
            job.setdefault("lane", lane_for(job["kind"]))
            if job["status"] in ("running", "queued"):
                job.update(status="interrupted", finished_at=time.time(), error="Server restarted")
            self._jobs[job["id"]] = job
            self._order.append(job["id"])
        self._persist()

    def _persist(self):
        for jid in self._order[60:]:
            if self._jobs[jid]["status"] not in ("queued", "running"):
                self._order.remove(jid)
                del self._jobs[jid]
        tmp = self._history.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            projects.workspace_dir(self._history.parent)
            rows = [self._public_job(self._jobs[jid], True) for jid in self._order]
            tmp.write_text(json.dumps(rows), encoding="utf-8")
            tmp.replace(self._history)
        except (OSError, ProjectError):
            logging.exception("Unable to persist jobs")

    def shutdown(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            active = [jid for jid, job in self._jobs.items() if job["status"] == "running"]
            for job in self._jobs.values():
                if job["status"] in ("queued", "running"):
                    job["cancel_requested"] = True
                    if job["status"] == "queued":
                        job.update(status="cancelled", finished_at=time.time())
            self._persist()
        for jid in active:
            self.cancel(jid)
        for q in self._queues.values():
            q.put(None)
        for worker in self._workers:
            worker.join(timeout=3)

    def submit(
        self,
        kind: str,
        title: str,
        argv: list[str] | None = None,
        cwd: Path | None = None,
        expected_outputs: list[tuple[str, Path]] | None = None,
        meta: dict[str, Any] | None = None,
        then: list[str] | None = None,
        lane: str | None = None,
        step_inputs: dict[int, tuple[Path, Path]] | None = None,
        *,
        runner: Callable[[JobContext], list[tuple[str, Path]] | None] | None = None,
        output_dir: Path | None = None,
    ) -> dict[str, Any]:
        if (argv is None) == (runner is None) or (runner is not None and (then or not callable(runner))):
            raise ValueError("Provide either argv or a runner")
        lane = lane or lane_for(kind)
        if lane not in LANES:
            raise ValueError("Invalid lane")
        if self.preflight and argv is not None:
            self.preflight(kind, argv)
        jid = uuid.uuid4().hex[:12]
        job = {
            "id": jid, "lane": lane,
            "kind": kind,
            "title": self._redact(title),
            "runner": runner,
            "status": "queued",
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "returncode": None,
            "error": None,
            "argv": argv,
            "then": then,
            "step_inputs": dict(step_inputs or {}),
            "cwd": str(cwd) if cwd else None,
            "meta": self._clean_meta(meta or {}),
            "expected_outputs": [(label, str(p)) for label, p in (expected_outputs or [])],
            "outputs": [],
            "logs": [],
            "cancel_requested": False,
        }
        with self._lock:
            if self._closed:
                raise RuntimeError("Server shutting down")
            if runner is not None:
                folder = Path(output_dir) if output_dir else projects.path(OUTPUTS_DIR)
                self._contexts[jid] = JobContext(self, jid, folder)
            self._jobs[jid] = job
            self._order.insert(0, jid)
            self._persist()
            self._queues[lane].put(jid)
            return self._public_job(job)

    def _public_job(self, job: dict[str, Any], include_logs: bool = False) -> dict[str, Any]:
        out = {
            "id": job["id"], "lane": job["lane"],
            "kind": job["kind"],
            "title": job["title"],
            "status": job["status"],
            "created_at": job["created_at"],
            "started_at": job["started_at"],
            "finished_at": job["finished_at"],
            "returncode": job["returncode"],
            "error": job["error"],
            "meta": deepcopy(job["meta"]),
            "outputs": job["outputs"],
            "log_count": len(job["logs"]),
        }
        out["logs"] = job["logs"][-400:] if include_logs else job["logs"][-10:]
        return out

    def snapshot(self, jid: str, include_logs: bool = False) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(jid)
            if not job:
                return None
            return self._public_job(job, include_logs=include_logs)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public_job(self._jobs[jid], include_logs=False) for jid in self._order if jid in self._jobs]

    def counts(self) -> tuple[str | None, int]:
        with self._lock:
            queued = sum(1 for j in self._jobs.values() if j["status"] == "queued")
            return next((j["id"] for j in self._jobs.values() if j["status"] == "running"), None), queued

    def cancel(self, jid: str) -> dict[str, Any] | None:
        proc = None
        with self._lock:
            job = self._jobs.get(jid)
            if not job:
                return None
            job["cancel_requested"] = True
            if job["status"] == "queued":
                job["status"] = "cancelled"
                job["finished_at"] = time.time()
                job["logs"].append("[studio] Cancelled before start.")
                self._persist()
                return self._public_job(job, include_logs=True)
            context = self._contexts.get(jid)
            hooks = []
            if context and job["status"] == "running":
                context.cancel_event.set()
                hooks, context._hooks = context._hooks, []
            proc = self._procs.get(jid)
        for hook in hooks:
            context._invoke(hook)
        if proc is not None:
            terminate(proc, job["kind"] == "pipeline_relight")
        return self.snapshot(jid, include_logs=True)

    def _redact(self, text):
        try:
            return self.secret_store.redact(text) if self.secret_store else text
        except Exception:
            return "[REDACTED]"

    def _clean_meta(self, value):
        if isinstance(value, str):
            return self._redact(value)
        if isinstance(value, dict):
            return {self._redact(str(k)): self._clean_meta(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._clean_meta(v) for v in value]
        json.dumps(value, allow_nan=False)
        return value

    def _message(self, line):
        return re.sub(r"https?://\S+", "[transfer URL]", self._redact(line), flags=re.I)[:300]

    def _append_log(self, jid: str, line: str) -> None:
        with self._lock:
            job = self._jobs.get(jid)
            if job is not None:
                # Keep temporary transfer links out of persisted logs.
                line = self._message(line)
                job["logs"].append(line)
                if len(job["logs"]) > 2000:
                    del job["logs"][:500]

    def _run_loop(self, q) -> None:
        while True:
            jid = q.get()
            if jid is None:
                q.task_done()
                return
            try:
                self._execute(jid)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    job = self._jobs.get(jid)
                    if job:
                        cancelled = job["cancel_requested"]
                        job["status"] = "cancelled" if cancelled else "failed"
                        error = "Cam-Finish failed" if job["kind"] == "cam_finish" else self._message(str(exc))
                        job["error"] = "Cancelled by user" if cancelled else error
                        job["finished_at"] = time.time()
                        job["logs"].append("[studio] Internal error: " + job["error"])
            finally:
                with self._lock:
                    self._persist()
                    self._procs.pop(jid, None)
                    self._contexts.pop(jid, None)
                    if jid in self._jobs:
                        self._jobs[jid].pop("runner", None)
                if self.on_cloud_end and q is self._queues["cloud_colab"]:
                    self.on_cloud_end()
                q.task_done()

    def _execute(self, jid: str) -> None:
        with self._lock:
            job = self._jobs.get(jid)
            if not job or job["status"] == "cancelled" or job["cancel_requested"]:
                return
            job["status"] = "running"
            job["started_at"] = time.time()
            self._persist()
            steps = [job["argv"]]
            if job["then"]:
                steps.append(job["then"])
            cwd = job["cwd"]
            expected = list(job["expected_outputs"])

        rc = None
        if job["runner"] is not None:
            ctx = self._contexts[jid]
            projects.workspace_dir(ctx.output_dir, create=True)
            if not ctx.is_cancelled():
                result = job["runner"](ctx)
                if job["kind"] == "cam_finish":
                    if not job["outputs"]:
                        raise ValueError("Missing Cam-Finish output")
                    return
                expected = list(result)
                rc = 0
            steps = []
        for step, argv in enumerate(steps):
            self._append_log(jid, f"[studio] Starting {job['title']}")
            with self._lock:
                if job["cancel_requested"]:
                    break
                if step in job["step_inputs"]:
                    # Never publish local mount roots in job history or error messages.
                    try:
                        checked_path(*job["step_inputs"][step])
                    except ValueError:
                        raise ValueError("Queued scene is unavailable or outside its approved root") from None
                # A project folder may have been replaced while the job waited.
                for _, output in expected:
                    projects.workspace_dir(Path(output).parent)
                    if Path(output).is_symlink():
                        raise ProjectError("Job outputs cannot be symlinks")
                if job["kind"] == "bloodshot_card":
                    projects.workspace_dir(CACHE_DIR / "bloodshot")
            rc = self._subprocess(jid, argv, cwd)
            if rc != 0:
                break

        outputs: list[dict[str, Any]] = []
        for label, path_str in expected:
            p = Path(path_str)
            if p.is_file() and p.stat().st_size > 0:
                try:
                    entry = self.registry.register(p, "workspace")
                    entry["role"] = label
                    outputs.append(entry)
                except ValueError:
                    pass
            elif p.is_dir():
                for child in sorted(p.iterdir()):
                    if child.is_file() and child.suffix.lower() in ALLOWED_MEDIA_EXTS and child.stat().st_size > 0:
                        try:
                            entry = self.registry.register(child, "workspace")
                            entry["role"] = child.stem
                            outputs.append(entry)
                        except ValueError:
                            pass

        with self._lock:
            job = self._jobs[jid]
            job["returncode"] = rc
            job["finished_at"] = time.time()
            job["outputs"] = outputs
            if job["cancel_requested"]:
                job["status"] = "cancelled"
                job["error"] = "Cancelled by user"
            elif rc == 0 and job["kind"].startswith(("composer_", "pipeline_", "bloodshot_")) and len(outputs) != len(expected):
                job["status"] = "failed"
                job["error"] = "Job did not produce all expected files"
            elif rc == 0:
                job["status"] = "done"
            else:
                job["status"] = "failed"
                job["error"] = f"Process exited with code {rc}"

    def _subprocess(self, jid, argv, cwd, extra_env=None):
        with self._lock:
            if self._jobs[jid]["cancel_requested"]:
                return -1
            proc = start_process(
                argv, cwd=cwd, env={**runtime_env(), **(extra_env or {})}, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", bufsize=1,
            )
            self._procs[jid] = proc
        try:
            with proc.stdout:
                for raw_line in proc.stdout:
                    self._append_log(jid, raw_line.rstrip("\r\n"))
            return proc.wait()
        finally:
            with self._lock:
                self._procs.pop(jid, None)
            if proc.poll() is None:
                terminate(proc)
            else:
                release_process(proc)

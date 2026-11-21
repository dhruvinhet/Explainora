"""Render Lottie frames in a child process.

LottieFiles animations are third-party JSON, and the native rlottie renderer
segfaults on some of them (measured: 1 of 5 files fetched for "How does GPS
work?" kills the process on its first frame, with or without threads). A
crash inside the render worker takes the whole job down, so the app process
never calls rlottie itself: every in-process render goes through ``render``,
which runs the tasks in one short-lived child. If the child dies, the task it
was working on is reported as failed and the rest are retried in a fresh
child. (frame_raster.py, the per-frame video rasterizer, already runs in its
own subprocesses.)

Task kinds (each writes ``out`` as a PNG and returns a result dict):
  preview: {"path", "out"} -> frames, fps, size, used-area box of the loop
           (8 sampled frames) and the middle frame at 224 px wide.
  still:   {"path", "out", "width", "height", "crop"} -> the middle frame
           filling width x height, cut to ``crop`` (fractions of the canvas).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any, Dict, List

TIMEOUT_SECONDS = float(os.environ.get("LOTTIE_RENDER_TIMEOUT", "20"))
PREVIEW_WIDTH = 224


def _preview(anim, task: Dict[str, Any]) -> Dict[str, Any]:
    frames = int(anim.lottie_animation_get_totalframe())
    fps = float(anim.lottie_animation_get_framerate() or 30.0)
    w, h = anim.lottie_animation_get_size()
    if frames < 2 or not w or not h or not 0.4 <= w / h <= 2.5:
        return {"error": "unusable animation"}
    side = PREVIEW_WIDTH
    sh = max(1, int(side * h / w))
    # LottieFiles canvases carry wide empty margins: the picture box is cut to
    # the area the animation actually uses over its whole loop
    box = None
    for k in range(8):
        alpha = anim.render_pillow_frame(frame_num=int(k * (frames - 1) / 7), width=side, height=sh).getchannel("A")
        b = alpha.point(lambda v: 255 if v > 24 else 0).getbbox()
        if b:
            box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
    if box is None:
        return {"error": "empty animation"}
    anim.render_pillow_frame(frame_num=frames // 2, width=side, height=sh).save(task["out"])
    return {"frames": frames, "fps": fps, "width": w, "height": h, "box": list(box), "size": [side, sh]}


def _still(anim, task: Dict[str, Any]) -> Dict[str, Any]:
    frames = max(1, int(anim.lottie_animation_get_totalframe()))
    width, height, crop = int(task["width"]), int(task["height"]), task.get("crop")
    if crop:
        fw = max(1, int(round(width / (crop[2] - crop[0]))))
        fh = max(1, int(round(height / (crop[3] - crop[1]))))
        full = anim.render_pillow_frame(frame_num=frames // 2, width=fw, height=fh)
        x0, y0 = int(round(crop[0] * fw)), int(round(crop[1] * fh))
        frame = full.crop((x0, y0, x0 + width, y0 + height))
    else:
        frame = anim.render_pillow_frame(frame_num=frames // 2, width=width, height=height)
    frame.save(task["out"])
    return {"frames": frames}


def _child() -> None:
    from rlottie_python import LottieAnimation

    for line in sys.stdin:
        if not line.strip():
            continue
        task = json.loads(line)
        print(json.dumps({"start": task["id"]}), flush=True)
        try:
            with LottieAnimation.from_file(task["path"]) as anim:
                result = (_preview if task["kind"] == "preview" else _still)(anim, task)
        except Exception as exc:  # noqa: BLE001 - reported per task
            result = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        result["done"] = task["id"]
        print(json.dumps(result), flush=True)


def _child_command() -> List[str]:
    return [sys.executable, os.path.abspath(__file__)]


def render(tasks: List[Dict[str, Any]], timeout: float = TIMEOUT_SECONDS) -> List[Dict[str, Any]]:
    """Run ``tasks`` in a child process; one result dict per task, in order.

    A failed task's result has an ``error`` key (bad file, renderer crash or
    timeout); the caller simply skips that animation.
    """
    tasks = [dict(task, id=index) for index, task in enumerate(tasks)]
    results: Dict[int, Dict[str, Any]] = {}
    pending = tasks
    while pending:
        proc = subprocess.Popen(
            _child_command(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        try:
            out, _ = proc.communicate("".join(json.dumps(t) + "\n" for t in pending), timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        running = None
        for line in out.splitlines():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if "start" in message:
                running = message["start"]
            elif "done" in message:
                results[message.pop("done")] = message
                running = None
        if running is not None:      # the child died (or hung) on this task
            results[running] = {"error": f"renderer exited with {proc.returncode}"}
        remaining = [t for t in pending if t["id"] not in results]
        if running is None and remaining:   # died before starting any task
            for task in remaining:
                results[task["id"]] = {"error": f"renderer exited with {proc.returncode}"}
            remaining = []
        pending = remaining
    return [results[task["id"]] for task in tasks]


if __name__ == "__main__":
    _child()

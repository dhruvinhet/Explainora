import lottie_isolated


def test_bad_file_is_reported_not_raised(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    results = lottie_isolated.render([
        {"kind": "preview", "path": str(bad), "out": str(tmp_path / "a.png")},
        {"kind": "preview", "path": str(tmp_path / "missing.json"), "out": str(tmp_path / "b.png")},
    ])
    assert len(results) == 2
    assert all(r.get("error") for r in results)


def test_child_crash_costs_only_that_task(tmp_path, monkeypatch):
    """A task that kills the child is failed; the next task runs in a fresh child."""
    marker = tmp_path / "crash-once"
    marker.write_text("1")
    script = tmp_path / "child.py"
    script.write_text(
        "import os, signal, sys, json\n"
        f"marker = {str(marker)!r}\n"
        "line = sys.stdin.readline(); task = json.loads(line)\n"
        "print(json.dumps({'start': task['id']}), flush=True)\n"
        "if os.path.exists(marker):\n"
        "    os.remove(marker); os.kill(os.getpid(), signal.SIGSEGV)\n"
        "print(json.dumps({'error': 'ok-fresh-child', 'done': task['id']}), flush=True)\n"
        "rest = sys.stdin.read().splitlines()\n"
        "for l in rest:\n"
        "    t = json.loads(l); print(json.dumps({'start': t['id']}), flush=True)\n"
        "    print(json.dumps({'error': 'ok-fresh-child', 'done': t['id']}), flush=True)\n",
        encoding="utf-8")
    monkeypatch.setattr(lottie_isolated, "_child_command", lambda: [lottie_isolated.sys.executable, str(script)])
    results = lottie_isolated.render([{"kind": "preview", "path": "a", "out": "a.png"},
                                      {"kind": "preview", "path": "b", "out": "b.png"}])
    assert "exited with" in results[0]["error"]
    assert results[1]["error"] == "ok-fresh-child"

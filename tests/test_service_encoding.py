import json
import os
from pathlib import Path
import subprocess
import sys


def test_stdio_protocol_is_utf8_even_when_windows_pipe_locale_is_legacy():
    profile = json.loads((Path(__file__).parents[1] / "profiles/nba2k-allstar-mini6-controller-layout.json").read_text(encoding="utf-8"))
    profile["name"] = "我的键位 · 右摇杆 🎮"
    requests = [
        {"id": 1, "method": "validate_profile", "params": {"profile": profile}},
        {"id": 2, "method": "shutdown", "params": {}},
    ]
    result = subprocess.run(
        [sys.executable, "-m", "controller_mapper.service"],
        input="".join(json.dumps(item, ensure_ascii=False) + "\n" for item in requests),
        encoding="utf-8", capture_output=True, timeout=10,
        env={**os.environ, "PYTHONIOENCODING": "cp936", "PYTHONUTF8": "0"},
    )
    assert result.returncode == 0, result.stderr
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert responses[0]["result"]["name"] == profile["name"]

"""Read quota windows through Codex's supported local app-server protocol."""

import json
import math
import queue
import subprocess
import threading
import time


def codex_limits(timeout=15):
    """No turns, prompts or raw credentials cross this interface."""
    messages = queue.Queue()
    flags = (
        subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    )
    process = subprocess.Popen(
        ["codex", "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        creationflags=flags,
    )

    def read():
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                    if isinstance(message, dict):
                        messages.put(message)
                except ValueError:
                    continue
        finally:
            messages.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout

    def send(message):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def response(request_id):
        while True:
            try:
                message = messages.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise ValueError("Usage request timed out; refresh to retry.") from None
            if message is None:
                raise ValueError("Codex app-server exited. Update Codex CLI and retry.")
            if message.get("id") != request_id:
                continue
            if "error" in message:
                # Server error text can contain account details; keep it private.
                raise ValueError(
                    "Usage unavailable. Check your Codex login and CLI version."
                )
            result = message.get("result")
            if isinstance(result, dict):
                return result
            raise ValueError("Codex returned an unsupported usage response.")

    try:
        send(
            {
                "id": 1,
                "method": "initialize",
                "params": {
                    "clientInfo": {"name": "switch_it_tray", "version": "1.0.0"},
                },
            }
        )
        response(1)
        send({"method": "initialized", "params": {}})
        send({"id": 2, "method": "account/rateLimits/read", "params": {}})
        return normalize_limits(response(2))
    finally:
        process.stdin.close()
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        reader.join(timeout=2)
        process.stdout.close()


def normalize_limits(result):
    """Whitelist public fields and retain all metered buckets when supplied."""
    buckets = result.get("rateLimitsByLimitId")
    if not isinstance(buckets, dict) or not buckets:
        buckets = {"codex": result.get("rateLimits")}
    normalized = []
    for key, bucket in buckets.items():
        if not isinstance(bucket, dict):
            continue
        windows = []
        for name in ("primary", "secondary"):
            window = bucket.get(name)
            if not isinstance(window, dict):
                continue
            used = window.get("usedPercent")
            if (
                isinstance(used, bool)
                or not isinstance(used, (int, float))
                or not math.isfinite(used)
            ):
                continue
            duration = window.get("windowDurationMins")
            reset = window.get("resetsAt")
            windows.append(
                {
                    "window": name,
                    "remaining_percent": round(max(0, min(100, 100 - used)), 1),
                    "duration_minutes": duration if isinstance(duration, int) else None,
                    "resets_at": reset if isinstance(reset, int) else None,
                }
            )
        credits = bucket.get("credits")
        balance = credits.get("balance") if isinstance(credits, dict) else None
        normalized.append(
            {
                "name": bucket.get("limitName") or str(key),
                "plan": bucket.get("planType"),
                "windows": windows,
                "credits": str(balance)
                if isinstance(balance, (str, int, float))
                else None,
            }
        )
    if not normalized:
        raise ValueError(
            "Usage unavailable for this account (API-key logins have no subscription quota)."
        )
    return normalized

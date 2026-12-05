"""Spoken output through macOS `say`. Single voice at a time; interruptible."""
from __future__ import annotations

import re
import shutil
import subprocess
import threading

_lock = threading.Lock()
_current = None          # the running `say` process, if any
_voices_cache = None


def available_voices() -> set:
    global _voices_cache
    if _voices_cache is None:
        _voices_cache = set()
        if shutil.which("say"):
            try:
                out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=10).stdout
                for line in out.splitlines():
                    match = re.match(r"^(.+?)\s{2,}[a-z]{2}_[A-Z]{2}", line)
                    if match:
                        _voices_cache.add(match.group(1).strip())
            except (OSError, subprocess.SubprocessError):
                pass
    return _voices_cache


def _voice_table() -> dict:
    """{name: locale} for installed voices."""
    table = {}
    if shutil.which("say"):
        try:
            out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return table
        for line in out.splitlines():
            match = re.match(r"^(.+?)\s{2,}([a-z]{2}_[A-Z]{2})", line)
            if match:
                table[match.group(1).strip()] = match.group(2)
    return table


def rank_voice(name: str, locale: str) -> int:
    """Higher is more natural. Premium/Enhanced (neural) voices beat the compact ones."""
    if not locale.startswith("en_"):
        return -1
    score = 0
    if "(Premium)" in name:
        score += 100
    elif "(Enhanced)" in name:
        score += 60
    base = name.split(" (")[0]
    score += {"Ava": 20, "Zoe": 18, "Allison": 15, "Samantha": 12, "Serena": 12, "Nicky": 12, "Evan": 10,
              "Tom": 8, "Daniel": 8, "Karen": 6, "Moira": 6}.get(base, 0)
    if locale in ("en_US", "en_GB"):
        score += 3
    if re.search(r"\((English|Italian|French|German|Spanish)", name):   # novelty "Eddy (English (US))" voices
        score -= 20
    return score


def best_voice(preferred: str = None) -> str:
    """'auto' (or empty) -> the most natural English voice installed. A specific
    installed name is honoured."""
    table = _voice_table()
    if preferred and preferred != "auto" and preferred in table:
        return preferred
    ranked = sorted(table.items(), key=lambda kv: rank_voice(kv[0], kv[1]), reverse=True)
    return ranked[0][0] if ranked and rank_voice(*ranked[0]) >= 0 else None


def speakable(text: str, limit: int = 700) -> str:
    """Turn a model answer into something pleasant to hear: no markdown, no code,
    no raw URLs, bounded length."""
    text = re.sub(r"```.*?```", " (code omitted) ", text or "", flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"[*_#>|]+", " ", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        cut = text[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        text = (cut[:end + 1] if end > limit // 3 else cut) + " The full details are on screen."
    return text


def say(text: str, voice: str = None, rate: int = None, wait: bool = False):
    """Speak `text`. Returns the Popen (already finished if wait=True) or None when
    speech is unavailable. Starting a new utterance cuts off the previous one."""
    global _current
    spoken = speakable(text)
    if not spoken or not shutil.which("say"):
        return None
    argv = ["say"]
    chosen = voice if (voice and voice != "auto" and voice in available_voices()) else best_voice()
    if chosen:
        argv += ["-v", chosen]
    if rate:
        argv += ["-r", str(int(rate))]
    argv += ["--", spoken]
    with _lock:
        stop_speaking()
        _current = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        proc = _current
    if wait:
        proc.wait()
    return proc


def stop_speaking():
    global _current
    proc, _current = _current, None
    if proc and proc.poll() is None:
        proc.terminate()


def is_speaking() -> bool:
    return bool(_current and _current.poll() is None)

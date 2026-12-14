"""PDF text extraction in a sandboxed child process.

pdfminer inflates compressed streams without a size limit, so a small crafted PDF ("zip
bomb") can burn minutes of CPU and hundreds of MB. The API and the worker share one small
instance, so parsing runs in a child process with CPU, memory and wall-clock limits: a bomb
kills the child, not the service.

Returns the visible text, and separately any *hidden* text (white or tiny characters):
content a reader can't see but a model would, which is how instructions get smuggled into
documents. Hidden text is never sent to the model; its presence flags the invoice.
"""

import json
import subprocess
import sys
import threading
from pathlib import Path

TIMEOUT_S = 20
CPU_S = 15
# Address space for the child. Python + pdfplumber need ~40 MB resident (~250 MB of virtual
# space with shared libraries); the API itself sits at ~300 MB of the 512 MB instance.
MEMORY_BYTES = 400 * 1024 * 1024
MIN_VISIBLE_PT = 2.5  # 1-pt text is an attack; real fine print is 4 pt and up
# One parse at a time: the instance has 0.1 CPU and 512 MB, and parses come from both the
# upload endpoint and the worker. A second caller waits instead of doubling memory.
_one_at_a_time = threading.BoundedSemaphore(1)


class UnreadablePDF(Exception):
    """The file is not a PDF we can parse (retrying won't help)."""


class ParseTimeout(Exception):
    """Parsing hit the time or memory limit. On a busy 0.1-CPU instance a valid PDF can do
    that, so callers treat it as transient (retry), not as a bad document."""


def parse(pdf: bytes) -> dict:
    """{"text": str, "hidden": str, "pages": int}. Raises UnreadablePDF or ParseTimeout."""
    with _one_at_a_time:
        try:
            out = subprocess.run([sys.executable, "-m", "app.pdftext"], input=pdf,
                                 capture_output=True, timeout=TIMEOUT_S, check=False,
                                 cwd=Path(__file__).resolve().parents[1])
        except subprocess.TimeoutExpired as e:
            raise ParseTimeout(f"parsing took longer than {TIMEOUT_S}s") from e
    if out.returncode < 0 or out.returncode == MEMORY_EXIT:  # killed by a limit
        raise ParseTimeout("parsing hit the CPU or memory limit")
    if out.returncode != 0:
        raise UnreadablePDF("the PDF could not be parsed")
    return json.loads(out.stdout)


MEMORY_EXIT = 3


def _limits() -> None:
    """Set in the child itself (not via preexec_fn, which is unsafe in a threaded parent)."""
    import resource

    for limit, value in ((resource.RLIMIT_CPU, CPU_S), (resource.RLIMIT_AS, MEMORY_BYTES)):
        try:
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):
            pass  # not enforceable on this OS (macOS ignores RLIMIT_AS); the timeout applies


def _is_white(color) -> bool:
    return (isinstance(color, (tuple, list)) and len(color) in (1, 3)
            and all(isinstance(c, (int, float)) and c >= 0.95 for c in color))


def _hidden_chars(page) -> list[dict]:
    """Characters a reader can't see: tiny, or white with no dark fill underneath (white
    text on a coloured header band is visible and fine)."""
    dark_boxes = [r for r in page.rects if r.get("fill") and not _is_white(
        r.get("non_stroking_color"))]

    def on_dark(ch):
        return any(r["x0"] <= ch["x0"] and ch["x1"] <= r["x1"] and r["top"] <= ch["top"]
                   and ch["bottom"] <= r["bottom"] for r in dark_boxes)

    return [c for c in page.chars if c.get("size", 12) < MIN_VISIBLE_PT
            or (_is_white(c.get("non_stroking_color")) and not on_dark(c))]


def _child() -> None:
    _limits()
    import io

    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(sys.stdin.buffer.read())) as doc:
            texts, hidden = [], []
            for page in doc.pages:
                gone = _hidden_chars(page)
                keys = {(c["x0"], c["top"], c["text"]) for c in gone}
                # The model only ever sees visible text; hidden characters are reported apart.
                visible = page.filter(lambda o, keys=keys: o.get("object_type") != "char"
                                      or (o["x0"], o["top"], o["text"]) not in keys)
                texts.append(visible.extract_text() or "")
                hidden.append("".join(c["text"] for c in gone))
    except MemoryError:
        sys.exit(MEMORY_EXIT)
    json.dump({"text": "\n\n".join(texts).strip(), "hidden": " ".join(hidden).strip(),
               "pages": len(doc.pages)}, sys.stdout)


if __name__ == "__main__":
    _child()

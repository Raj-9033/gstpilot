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
from pathlib import Path

TIMEOUT_S = 20
CPU_S = 15
MEMORY_BYTES = 768 * 1024 * 1024  # address space; Python + pdfminer need ~150 MB resident
MIN_VISIBLE_PT = 3


class UnreadablePDF(Exception):
    pass


def _limits() -> None:  # runs in the child before exec
    import resource

    for limit, value in ((resource.RLIMIT_CPU, CPU_S), (resource.RLIMIT_AS, MEMORY_BYTES)):
        try:
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):
            pass  # not enforceable on this OS (macOS ignores RLIMIT_AS); timeout still applies


def parse(pdf: bytes) -> dict:
    """{"text": str, "hidden": str, "pages": int}. Raises UnreadablePDF."""
    try:
        out = subprocess.run([sys.executable, "-m", "app.pdftext"], input=pdf,
                             capture_output=True, timeout=TIMEOUT_S, preexec_fn=_limits,
                             check=False, cwd=Path(__file__).resolve().parents[1])
    except subprocess.TimeoutExpired as e:
        raise UnreadablePDF(f"parsing took longer than {TIMEOUT_S}s") from e
    if out.returncode != 0:
        raise UnreadablePDF("the PDF could not be parsed safely")
    return json.loads(out.stdout)


def _hidden(ch: dict) -> bool:
    color = ch.get("non_stroking_color")
    white = isinstance(color, (tuple, list)) and color and all(
        isinstance(c, (int, float)) and c >= 0.95 for c in color) and len(color) in (1, 3)
    return ch.get("size", 12) < MIN_VISIBLE_PT or bool(white)


def _child() -> None:
    import io

    import pdfplumber

    with pdfplumber.open(io.BytesIO(sys.stdin.buffer.read())) as doc:
        texts, hidden = [], []
        for page in doc.pages:
            # The model only ever sees visible text; hidden characters are reported apart.
            visible = page.filter(lambda o: o.get("object_type") != "char" or not _hidden(o))
            texts.append(visible.extract_text() or "")
            hidden.append("".join(c["text"] for c in page.chars if _hidden(c)))
        json.dump({"text": "\n\n".join(texts).strip(), "hidden": " ".join(hidden).strip(),
                   "pages": len(doc.pages)}, sys.stdout)


if __name__ == "__main__":
    _child()

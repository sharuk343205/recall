"""Split text on natural boundaries, and compare text loosely."""
import re

_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n+")


def split_text(text: str, max_chars: int) -> list[str]:
    """Pack whole sentences/lines into pieces of at most `max_chars`."""
    pieces: list[str] = []
    current = ""
    for part in _BOUNDARY.split(text):
        part = part.strip()
        while len(part) > max_chars:  # one enormous "sentence": cut it at a space
            if current:
                pieces.append(current)
                current = ""
            cut = part.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            pieces.append(part[:cut].strip())
            part = part[cut:].strip()
        if not part:
            continue
        if current and len(current) + 1 + len(part) > max_chars:
            pieces.append(current)
            current = part
        else:
            current = f"{current}\n{part}" if current else part
    if current:
        pieces.append(current)
    return pieces


def normalise(text: str) -> str:
    """Lowercase, punctuation-free form for 'is this the same text' checks."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())

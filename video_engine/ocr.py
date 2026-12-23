from __future__ import annotations
import re
import hashlib, json
from pathlib import Path
from config import EASYOCR_CACHE, CACHE

def normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

def similarity(a: str, b: str) -> int:
    from difflib import SequenceMatcher
    return round(100 * SequenceMatcher(None, normalize(a), normalize(b)).ratio())

def _tokens(value: str) -> list[str]:
    return [t for t in normalize(value).split() if len(t) >= 3]


def token_coverage(target: str, texts: list[str]) -> float:
    """How much of the required wording appears, tolerating OCR misreads.

    Each word of the target (3+ letters) is matched to its closest OCR word;
    the score is the mean similarity.  "Sweet Coffee Sweet Moments" read as
    "Sweel Swect Coffee Momenls" scores about 0.7: clearly the same phrase in a
    decorative font, which an exact-match check would reject.
    """
    from difflib import SequenceMatcher
    wanted, seen = _tokens(target), [t for text in texts for t in _tokens(text)]
    if not wanted or not seen:
        return 0.0
    return sum(max(SequenceMatcher(None, w, s).ratio() for s in seen) for w in wanted) / len(wanted)


def phrase_similarity(target: str, text: str) -> int:
    """Best match of the target phrase against any same-length run of words in ``text``."""
    words, size = normalize(text).split(), max(1, len(normalize(target).split()))
    best = similarity(target, text)
    for n in range(max(1, size - 1), size + 2):
        for i in range(0, max(1, len(words) - n + 1)):
            best = max(best, similarity(target, " ".join(words[i:i + n])))
    return best


def frame_texts(detections: list[dict]) -> dict[float, str]:
    """All OCR boxes of a frame joined in reading order (top-to-bottom, left-to-right)."""
    by_time: dict[float, list[dict]] = {}
    for d in detections:
        by_time.setdefault(round(d["timestamp"], 3), []).append(d)
    out = {}
    for t, items in by_time.items():
        items.sort(key=lambda d: (min(p[1] for p in d.get("box", [[0, 0]])) // 40, min(p[0] for p in d.get("box", [[0, 0]]))))
        out[t] = " ".join(d["text"] for d in items)
    return out


def read_frames(frames: list[tuple[float, Path]], min_interval: float = .95) -> list[dict]:
    try: import easyocr
    except ImportError as exc: raise RuntimeError("EasyOCR is not installed.") from exc
    # OCR is costly on CPU. One frame/sec is sufficient for this guide's static wall text.
    selected=[]; last=-999
    for timestamp,path in frames:
        if timestamp-last >= min_interval: selected.append((timestamp,path)); last=timestamp
    key=hashlib.sha256("|".join(f"{t:.3f}:{p.stat().st_mtime_ns}" for t,p in selected).encode()).hexdigest()
    target=CACHE / f"ocr_{key}.json"
    if target.exists(): return json.loads(target.read_text())
    reader = easyocr.Reader(["en"], gpu=False, model_storage_directory=str(EASYOCR_CACHE), user_network_directory=str(EASYOCR_CACHE / "user_network")); results=[]
    import cv2
    for timestamp, path in selected:
        image=cv2.imread(str(path)); h,w=image.shape[:2]
        if w>960: image=cv2.resize(image,(960,int(h*960/w)))
        for box, text, confidence in reader.readtext(image):
            results.append({"timestamp": timestamp, "path": str(path), "text": text, "confidence": float(confidence), "box": [[int(v) for v in point] for point in box]})
    target.write_text(json.dumps(results)); return results

def locate_text_interval(frames: list[tuple[float, Path]], target: str) -> tuple[float,float,list[dict]] | None:
    """Dense source search; return only temporally contiguous OCR evidence."""
    detections=read_frames(frames, min_interval=.2)
    matches=[x for x in detections if similarity(target,x["text"])>=85]
    if not matches: return None
    matches.sort(key=lambda x:x["timestamp"]); groups=[[matches[0]]]
    for item in matches[1:]:
        (groups[-1] if item["timestamp"]-groups[-1][-1]["timestamp"]<=1.5 else groups.append([])).append(item)
    best=max(groups,key=len); return best[0]["timestamp"],best[-1]["timestamp"],best

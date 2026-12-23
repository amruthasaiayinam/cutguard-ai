"""Every frame of a short stretch of video, for a closer look at close calls."""
from __future__ import annotations

import hashlib
from pathlib import Path


def frames_between(video: str | Path, start: float, end: float, out_dir: str | Path, max_fps: float = 30.0,
                   height: int = 448) -> list[dict]:
    """Decode the frames between ``start`` and ``end`` (at most ``max_fps`` per second), save them as
    small JPEGs and return ``[{"path", "timestamp", "source_video_path"}]``.  Empty if unreadable."""
    import cv2
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 0
    if not cap.isOpened() or not (1 <= fps <= 240):
        cap.release()
        return []
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{Path(video).resolve()}:{Path(video).stat().st_mtime}".encode()).hexdigest()[:12]
    step = max(1, round(fps / max_fps))
    first, last = max(0, int(start * fps)), int(end * fps)
    cap.set(cv2.CAP_PROP_POS_FRAMES, first)
    frames = []
    for n in range(first, last + 1):
        ok, image = cap.read()
        if not ok:
            break
        if (n - first) % step:
            continue
        h, w = image.shape[:2]
        if h > height:
            image = cv2.resize(image, (max(1, round(w * height / h)), height))
        path = out_dir / f"{key}_{n:06d}.jpg"
        if not path.exists():
            cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 92])
        frames.append({"path": str(path), "timestamp": n / fps, "source_video_path": str(video)})
    cap.release()
    return frames

from __future__ import annotations
from pathlib import Path

def sample_frames(video_path: str, destination: Path, fps: float = 5.0, max_width: int = 768) -> list[tuple[float, Path]]:
    """Downscaled adaptive base sampling; callers may add denser evidence samples."""
    try: import cv2
    except ImportError as exc: raise RuntimeError("OpenCV is not installed.") from exc
    destination.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(video_path); native_fps = cap.get(cv2.CAP_PROP_FPS) or 30
    stride = max(1, round(native_fps / fps)); output=[]; index=0
    while True:
        ok, frame = cap.read()
        if not ok: break
        if index % stride == 0:
            h, w = frame.shape[:2]
            if w > max_width:
                frame = cv2.resize(frame, (max_width, int(h*max_width/w)))
            timestamp = cap.get(cv2.CAP_PROP_POS_MSEC)/1000
            output_path = destination / f"frame_{timestamp:010.3f}.jpg"
            # Keep an existing frame untouched: the directory is keyed to this
            # exact file version, and an unchanged frame keeps the OCR cache
            # (keyed on frame modification times) valid across re-runs.
            if not (output_path.is_file() and output_path.stat().st_size > 0):
                cv2.imwrite(str(output_path), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            output.append((timestamp, output_path))
        index += 1
    cap.release(); return output

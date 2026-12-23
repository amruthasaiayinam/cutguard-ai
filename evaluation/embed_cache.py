"""Sample frames and cache CLIP image embeddings for the evaluation footage."""
import json, os, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, os.getcwd())
from agents.video_analysis_agent import VideoAnalysisAgent
from video_engine.visual_embeddings import ClipRetriever

gt = json.loads(Path("evaluation/cafe_ground_truth.json").read_text())
out = Path(os.path.expanduser("~/evalcache")); out.mkdir(exist_ok=True)
agent, model = VideoAnalysisAgent(), ClipRetriever()
sets = {"reel": [gt["reel"]], **gt["libraries"]}
for name, files in sets.items():
    frames = []
    for i, f in enumerate(files):
        path = Path(os.path.expanduser(f))
        frames += agent.analyze(path, "reel" if name == "reel" else f"raw_{i+1}").frames
    emb = model.embeddings(frames)
    np.save(out / f"{name}.npy", emb)
    (out / f"{name}.json").write_text(json.dumps(frames))
    print(name, len(frames), "frames", emb.shape)

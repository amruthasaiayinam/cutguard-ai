from __future__ import annotations
import cv2
import numpy as np

def phash(image_path: str, size: int=16) -> np.ndarray:
    image=cv2.imread(image_path,cv2.IMREAD_GRAYSCALE)
    image=cv2.resize(image,(size,size)); coeff=cv2.dct(np.float32(image))[:8,:8]
    return coeff>np.median(coeff)

def hash_similarity(a: str,b: str) -> float:
    x,y=phash(a),phash(b); return float(1-np.count_nonzero(x!=y)/x.size)

def orb_similarity(a: str,b: str) -> float:
    image_a=cv2.imread(a,cv2.IMREAD_GRAYSCALE); image_b=cv2.imread(b,cv2.IMREAD_GRAYSCALE)
    orb=cv2.ORB_create(500); ka,da=orb.detectAndCompute(image_a,None); kb,db=orb.detectAndCompute(image_b,None)
    if da is None or db is None: return 0.0
    matches=cv2.BFMatcher(cv2.NORM_HAMMING,crossCheck=True).match(da,db)
    return min(1.0,len([m for m in matches if m.distance<45])/max(1,min(len(ka),len(kb))))

def sequence_correspondence(source: list[dict], revision: list[dict], source_index: int, revision_index: int, radius: int=2) -> float:
    pairs=[]
    for offset in range(-radius,radius+1):
        a,b=source_index+offset,revision_index+offset
        if 0<=a<len(source) and 0<=b<len(revision):
            pairs.append((hash_similarity(source[a]['path'],revision[b]['path'])+orb_similarity(source[a]['path'],revision[b]['path']))/2)
    return float(np.mean(pairs)) if pairs else 0.0

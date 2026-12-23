from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np

from schemas import EvidenceRole, Finding, FrameEvidence, Requirement, RequirementType, Status, VerificationResult, VideoMetadata
from verification_engine.engine import verify
from verification_engine.semantic import (SEMANTIC_TYPES, EvidenceRules, contrast_prompts, distinct_rivals, find_recovery, find_text_recovery,
                                          prompt_for, verify_on_reel)

Progress = Callable[[str, float, str], None]


class VerificationAgent:
    """Turns approved requirements plus measured evidence into results.

    Order of work:
      1. deterministic checks (duration, aspect, format) and OCR text on the reel;
      2. semantic checks on the reel alone (raw clips are never needed to PASS);
      3. for anything not satisfied, a separate recovery search of raw clips;
      4. optionally, continuity notes against an earlier approved edit.
    """

    name = "verification-agent"

    def __init__(self, embedder=None, rules: EvidenceRules | None = None):
        self._embedder = embedder
        self.rules = rules or EvidenceRules()

    def embedder(self):
        if self._embedder is None:
            from video_engine.visual_embeddings import ClipRetriever
            self._embedder = ClipRetriever()
        return self._embedder

    def run(self, requirements: list[Requirement], metadata: VideoMetadata, ocr: list[dict] | None,
            original_frames: list[dict] | None = None, revision_frames: list[dict] | None = None,
            progress: Progress | None = None, allow_external_vision: bool = False,
            ocr_reader: Callable[[list], list[dict]] | None = None,
            baseline_frames: list[dict] | None = None,
            look_at: dict[str, list[tuple[float, float]]] | None = None) -> list[VerificationResult]:
        """``look_at``: for re-checking a fixed reel, where Smart Repair placed footage for which
        checklist item.  With consent, the vision check is also asked about exactly those moments."""
        notify = progress or (lambda *_: None)
        self._look_at = look_at or {}
        self._retrieval = None
        self._scores = None
        raw_frames = original_frames or []
        reel_frames = revision_frames or []
        notify("verification_routing", 0.2, "Running measured delivery checks and text checks on the finished reel")
        results = verify(requirements, metadata, ocr)
        by_id = {r.requirement_id: r for r in results}

        semantic = [q for q in requirements if q.approved and q.type in SEMANTIC_TYPES]
        wants_text = any(q.approved and q.type == RequirementType.TEXT and q.target for q in requirements)
        if (semantic or wants_text) and reel_frames:
            try:
                self._semantic(semantic, requirements, by_id, reel_frames, raw_frames, baseline_frames or [], metadata, notify, allow_external_vision)
            except Exception as exc:  # model missing, corrupt frame, etc.
                from video_engine.visual_embeddings import ModelUnavailable
                label = "Visual model unavailable" if isinstance(exc, ModelUnavailable) else "Visual analysis failed"
                notify("verification_clip", 0.75, f"{label}: {exc}")
                for q in semantic:
                    r = by_id[q.id]
                    r.reason = f"{label}: {str(exc).rstrip('.')}. This requirement needs human review."
                    r.finding = Finding.NOT_CHECKED

        self._text_second_look(requirements, by_id, ocr, ocr_reader, notify)
        self._text_recovery(requirements, by_id, raw_frames, ocr_reader, notify)
        self._refine_text_intervals(requirements, by_id, raw_frames, ocr_reader, notify)
        self._visual_text_recovery(requirements, by_id, raw_frames, notify, ocr_reader)
        if allow_external_vision:
            notify("verification_vision", 0.9, "Double-checking possible matches with the vision model")
            self._validate_with_vision(requirements, by_id, notify, allow_external_vision)
        self._mark_unverified(requirements, by_id)
        notify("verification_evidence", 0.9, f"Produced {len(results)} traceable verification results")
        notify("verification_complete", 1.0, "Verification complete")
        return results

    # -- semantic -----------------------------------------------------------
    def _semantic(self, semantic, requirements, by_id, reel_frames, raw_frames, baseline_frames, metadata, notify, allow_external_vision):
        from verification_engine.retrieval import Pool, RetrievalRules, assign, concept_vectors, reel_result, score, to_evidence
        model = self.embedder()
        notify("verification_embed", 0.35, f"Embedding {len(reel_frames)} finished-reel frames")
        reel_emb = model.embeddings(reel_frames)
        raw_emb = model.embeddings(raw_frames) if raw_frames else np.zeros((0, reel_emb.shape[1]))
        if raw_frames:
            notify("verification_embed", 0.5, f"Embedding {len(raw_frames)} raw-clip frames for recovery search")
        rules = RetrievalRules()
        from repair.placement import exact_cuts, shot_changes
        by_clip: dict[str, list[dict]] = {}
        for f in list(reel_frames) + list(raw_frames):
            by_clip.setdefault(f.get("source_video_path") or "", []).append(f)
        # cuts to the exact frame, so recovered footage starts and ends on a real cut (no flash of the next shot)
        self._cuts = {clip: (exact_cuts(clip, shot_changes(frames)) if clip and Path(clip).is_file() else shot_changes(frames))
                      for clip, frames in by_clip.items()}
        pool = Pool(list(reel_frames) + list(raw_frames), np.vstack([reel_emb, raw_emb]), self._cuts)
        reel_idx = list(range(len(reel_frames)))
        raw_idx = list(range(len(reel_frames), len(reel_frames) + len(raw_frames)))
        vectors = concept_vectors(model, requirements)
        scores = score(pool.embeddings, vectors, rules, requirements)
        from config import CACHE
        from verification_engine.retrieval import closer_look
        from video_engine.dense import frames_between
        def frames_at(clip, start, end):   # every frame of a short stretch, for close calls
            return frames_between(clip, start, end, CACHE / "dense") if clip and Path(clip).is_file() else []
        assigned = assign([q for q in requirements if q.id in vectors], pool, scores, raw_idx, rules) if raw_frames else {}
        self._retrieval = (pool, raw_idx, rules, assigned)
        self._scores = (scores, reel_idx)

        base_emb = model.embeddings(baseline_frames) if baseline_frames else None
        for n, q in enumerate(semantic, 1):
            result = reel_result(q, pool, scores, reel_idx, rules, requirements)
            result = closer_look(q, result, pool, scores, reel_idx, rules, model, vectors, frames_at)
            if result.status != Status.PASS:
                result.evidence += self._possible_moments(q, pool, scores, reel_idx, rules)
            if result.status != Status.PASS and raw_frames:
                result.evidence += to_evidence(assigned.get(q.id, []), pool, raw_idx, rules, cuts=self._cuts, scores=scores, rid=q.id)
            if baseline_frames:
                rivals = contrast_prompts(q, requirements)
                vectors_q = model.texts([prompt_for(q), *rivals])
                rival_vecs, rivals = distinct_rivals(vectors_q[0], vectors_q[1:] if rivals else None, rivals)
                self._continuity(q, result, baseline_frames, base_emb, vectors_q[0], rival_vecs, rivals, reel_frames)
            if result.finding == Finding.AMBIGUOUS and not allow_external_vision:
                self._external_vision(q, result, allow_external_vision)
            if result.status != Status.PASS and raw_frames and not any(e.role == EvidenceRole.RECOVERY_CANDIDATE for e in result.evidence):
                result.recommendation += " No suitable footage was found in your raw clips."
            placeholder = by_id[q.id]
            for field in type(result).model_fields:
                setattr(placeholder, field, getattr(result, field))
            notify("verification_semantic", 0.55 + 0.3 * n / len(semantic), f"Checked {q.id} against the finished reel")

    @staticmethod
    def _mark_unverified(requirements, by_id) -> None:
        """A visual item that only CLIP found is "likely", not confirmed.

        CLIP recognises the *kind* of thing on screen (a dessert, a coffee scene) but
        cannot verify details such as a shape, a colour, a filling or an exact
        action: checked against another campaign's reel, it passed six such items
        that were not there.  So a CLIP-only match is reported as "likely in your reel"
        until the creator confirms it (one click) or the consent-gated vision check
        says a clear "yes" (which marks the reel evidence as validated).  On-screen text
        read by OCR and measured delivery checks are unaffected.
        """
        for q in requirements:
            r = by_id.get(q.id)
            if not (r and q.approved and q.type in SEMANTIC_TYPES and r.status == Status.PASS):
                continue
            if any(e.validated for e in r.evidence if e.role == EvidenceRole.REEL):
                continue
            where = r.actual.replace("Shown in the reel", "Likely in your reel") if r.actual else "Likely in your reel"
            r.status, r.finding = Status.NEEDS_REVIEW, Finding.LIKELY
            r.actual = where
            r.reason = (r.reason + " " if r.reason else "") + ("The visual model can tell what kind of thing is on screen but not its "
                        "details, so this needs a quick look (or the optional AI double-check).")
            r.recommendation = "Watch that moment. If it shows this, confirm it."

    @staticmethod
    def _possible_moments(q, pool, scores, reel_idx, rules, limit: int = 5) -> list[FrameEvidence]:
        """Reel moments that may show a requirement the check could not confirm: consecutive
        reel frames scoring at least the lower floor for it, whichever item "owns" them
        (look-alike items take turns owning frames).  Recorded so Smart Repair never trims
        footage the creator may be relying on; they never make anything pass."""
        if q.id not in scores.ids:
            return []
        k = scores.ids.index(q.id)
        window = float(q.parameters.get("window_seconds", 3)) if q.type == RequirementType.OPENING else None
        groups: list[list[int]] = []
        for i in sorted(reel_idx, key=lambda i: pool.frames[i]["timestamp"]):
            if scores.raw[i, k] < rules.low or (window is not None and pool.frames[i]["timestamp"] > window):
                continue   # an opening requirement only counts inside its opening window
            if groups and pool.frames[i]["timestamp"] - pool.frames[groups[-1][-1]]["timestamp"] <= 0.25:
                groups[-1].append(i)
            else:
                groups.append([i])
        groups = sorted(groups, key=lambda g: -max(scores.raw[i, k] for i in g))[:limit]
        out = []
        for g in groups:
            peak = max(g, key=lambda i: scores.raw[i, k])
            out.append(FrameEvidence(timestamp=pool.frames[peak]["timestamp"], path=pool.frames[peak].get("path"),
                                     score=round(float(scores.raw[peak, k]), 4), role=EvidenceRole.REEL,
                                     interval_start=pool.frames[g[0]]["timestamp"], interval_end=pool.frames[g[-1]]["timestamp"],
                                     note="A reel moment that may show this (not confirmed)"))
        return out

    def _continuity(self, q, result, baseline_frames, base_emb, prompt_vec, rival_vecs, rivals, reel_frames):
        """Optional: was content present in the approved earlier edit?"""
        base = verify_on_reel(q, baseline_frames, base_emb, prompt_vec, rival_vecs, rivals, self.rules)
        if base.status != Status.PASS:
            return
        anchor = base.evidence[0]
        if result.status == Status.PASS:
            result.reason += f" Also present in the approved baseline at {anchor.timestamp:.1f}s."
            return
        result.reason += (f" Continuity: this was shown in the approved baseline at {anchor.timestamp:.1f}s but is not confirmed in this revision,"
                          " so it may have been removed or changed.")
        result.evidence.append(anchor.model_copy(update={"role": EvidenceRole.BASELINE, "note": "Shown in approved baseline"}))

    @staticmethod
    def _external_vision(q, result, allowed: bool):
        if not allowed:
            result.reason += " External vision was not used because creator consent was not provided for this run."
            return
        frames = [e.path for e in result.evidence if e.role == EvidenceRole.REEL and e.path][:2]
        if not frames:
            return
        try:
            from video_engine.vision_reasoner import reason
            # Advisory only: a vision answer is shown to the creator but never flips the status.
            result.reason += " Vision review (advisory): " + reason(prompt_for(q), frames)
        except Exception as exc:
            result.reason += f" Vision review unavailable: {exc}"

    # -- text recovery --------------------------------------------------------
    def _visual_text_recovery(self, requirements, by_id, raw_frames, notify, ocr_reader=None):
        """Decorative lettering OCR could not read in the raw clips.

        Candidates come from the shared retrieval (text-specific prompts that
        compete with every other requirement).  A candidate is marked as checked
        only if OCR on its frames reads enough of the required words; otherwise it
        stays a possible match for the creator to confirm.
        """
        retrieval = getattr(self, "_retrieval", None)
        if not (retrieval and raw_frames):
            return
        from verification_engine.retrieval import frames_in, to_evidence
        from video_engine.ocr import frame_texts, token_coverage
        pool, raw_idx, rules, assigned = retrieval
        for q in requirements:
            if not (q.approved and q.type == RequirementType.TEXT and q.target and by_id[q.id].status != Status.PASS):
                continue
            if any(e.role == EvidenceRole.RECOVERY_CANDIDATE for e in by_id[q.id].evidence):
                continue
            found = to_evidence(assigned.get(q.id, []), pool, raw_idx, rules, cuts=getattr(self, '_cuts', None), scores=getattr(self, '_scores', (None,))[0], rid=q.id)
            for cand in found:
                cand.note = (cand.note or "") + " (matched visually)"
                if ocr_reader is None:
                    continue
                paths = frames_in(pool, raw_idx, cand.source_video_path, cand.interval_start, cand.interval_end, 3)
                try:
                    detections = ocr_reader([(i * 0.5, Path(p)) for i, p in enumerate(paths)])
                except RuntimeError:
                    continue
                coverage = token_coverage(q.target, list(frame_texts(detections).values()))
                if coverage >= 0.6:
                    cand.validated = True
                    cand.validation = f"Part of the wording could be read ({coverage:.0%} of the words matched)."
            by_id[q.id].evidence += found
            if found:
                by_id[q.id].recommendation = by_id[q.id].recommendation.replace(" The text was not found in your raw clips either.", "")

    @staticmethod
    def _confirm_reel_item(result, moments, validate, text: str, notify=lambda *a: None) -> None:
        """With consent, look at the reel moments CLIP proposed for one requirement.

        ``moments``: [(start, end, [still paths])], best first.  The first clear
        "yes" confirms the requirement at that moment (a pass, or a "not sure"
        upgraded to a pass).  If every moment looked at is a clear "no", a pass is
        withdrawn.  "Unsure" changes nothing.
        """
        answers = []
        for start, end, paths in moments:
            if not paths:
                continue
            try:
                verdict, why = validate(text, paths)
            except Exception as exc:
                notify("verification_vision", 0.9, f"Vision check unavailable: {exc}")
                return
            answers.append(verdict)
            if verdict == "yes":
                result.status, result.finding = Status.PASS, Finding.SATISFIED
                result.actual = (f"Shown in the reel at {start:.1f}–{end:.1f}s" if end - start >= 0.05
                                 else f"Shown in the reel at {start:.1f}s")
                result.reason = f"Confirmed on a closer look: {why}"
                result.recommendation = "No action needed."
                result.evidence = [e for e in result.evidence if e.role != EvidenceRole.REEL] + [
                    FrameEvidence(timestamp=start, path=paths[0], role=EvidenceRole.REEL, interval_start=start, interval_end=end,
                                  note="Reel moment confirmed on a closer look", validated=True, validation=why)]
                return
            last_no = why
        if answers and all(a == "no" for a in answers) and result.status == Status.PASS:
            result.status, result.finding = Status.NEEDS_REVIEW, Finding.AMBIGUOUS
            result.actual = "Possible match, not confirmed"
            result.reason = f"The visual match did not hold up on a closer look: {last_no}"
            result.recommendation = "Watch your reel and confirm, or add clearer footage."

    def _confirm_reel_items(self, requirements, by_id, validate, notify) -> None:
        scored = getattr(self, "_scores", None)
        if not (scored and self._retrieval):
            return
        from verification_engine.retrieval import frames_in, lookalike_rivals, reel_moments, sibling_rivals, vision_text
        scores, reel_idx = scored
        pool, _, rules, _ = self._retrieval
        if not reel_idx:
            return
        clip = pool.frames[reel_idx[0]].get("source_video_path") or ""
        for q in requirements:
            r = by_id.get(q.id)
            if not (r and q.approved and q.type in SEMANTIC_TYPES and r.finding != Finding.NOT_CHECKED):
                continue
            runs = reel_moments(q, pool, scores, reel_idx, rules, limit=2)
            moments = [(run.start, run.end, frames_in(pool, reel_idx, clip, run.start, run.end, 3)) for run in runs]
            if r.status != Status.PASS and getattr(self, "_look_at", {}).get(q.id):
                # Re-checking a fixed reel: look first where the repair placed footage for this item.
                placed = [(a, b, frames_in(pool, reel_idx, clip, a, b, 3)) for a, b in self._look_at[q.id]]
                moments = placed + [m for m in moments if m[:2] not in [p[:2] for p in placed]]
            if not moments and r.status != Status.PASS:
                # Look-alike items take turns "owning" frames, so CLIP may form no moment at all.
                # Ask about the reel moments where it possibly appears instead (recorded by the check).
                possible = sorted((e for e in r.evidence if e.role == EvidenceRole.REEL and e.interval_start is not None
                                   and e.note and "may show" in e.note), key=lambda e: -(e.score or 0))[:2]
                moments = [(e.interval_start, e.interval_end, frames_in(pool, reel_idx, clip, e.interval_start - 0.2, e.interval_end + 0.2, 3))
                           for e in possible]
            if q.type == RequirementType.OPENING:   # never confirm an opening requirement outside its window
                window = float(q.parameters.get("window_seconds", 3))
                moments = [m for m in moments if m[0] <= window]
            if moments:
                rivals = sibling_rivals(q, requirements, scores, rules) + lookalike_rivals(q, requirements, scores, reel_idx, rules)
                self._confirm_reel_item(r, moments, validate, vision_text(q, list(dict.fromkeys(rivals))), notify)

    def _validate_with_vision(self, requirements, by_id, notify, allowed: bool):
        """Consent-gated check of recovery candidates: drop clear mismatches."""
        retrieval = getattr(self, "_retrieval", None)
        if not (allowed and retrieval):
            return
        from verification_engine.retrieval import frames_in
        from video_engine.vision_reasoner import validate_sequence
        from verification_engine.retrieval import sibling_rivals, vision_text
        pool, raw_idx, rules, _ = retrieval
        scored = getattr(self, "_scores", None)
        rivals = (lambda q: sibling_rivals(q, requirements, scored[0], rules)) if scored else (lambda q: [])
        self._confirm_reel_items(requirements, by_id, validate_sequence, notify)
        for q in requirements:
            result = by_id.get(q.id)
            if result is None:
                continue
            kept = []
            for e in result.evidence:
                if e.role != EvidenceRole.RECOVERY_CANDIDATE or e.validated:
                    kept.append(e)
                    continue
                paths = frames_in(pool, raw_idx, e.source_video_path, e.interval_start, e.interval_end, 3)
                try:
                    verdict, why = validate_sequence(vision_text(q, rivals(q)), paths)
                except Exception as exc:
                    notify("verification_vision", 0.9, f"Vision check unavailable: {exc}")
                    kept.append(e)
                    continue
                if verdict == "no":
                    continue  # clearly not this requirement: never suggest it
                if verdict == "yes":
                    e.validated, e.validation = True, f"Checked by the vision model: {why}"
                else:
                    e.validation = f"The vision model was unsure: {why}"
                kept.append(e)
            result.evidence = kept

    # -- short on-screen text ---------------------------------------------------
    @staticmethod
    def _ocr(reader, frames, spacing: float):
        """OCR exactly these frames (the default reader thins to ~1 per second)."""
        try:
            return reader(frames, min_interval=spacing)
        except TypeError:
            return reader(frames)

    def _text_second_look(self, requirements, by_id, ocr, ocr_reader, notify, limit: int = 6):
        """Text shown for under a second can fall between OCR samples.

        CLIP ranks the reel frames most likely to show the lettering; OCR then
        reads those frames too.  CLIP only decides where to look: the words
        still have to be read before the text counts as present.
        """
        scored = getattr(self, "_scores", None)
        if not (scored and self._retrieval and ocr_reader is not None and ocr is not None):
            return
        from verification_engine.engine import check_text
        scores, reel_idx = scored
        pool = self._retrieval[0]
        read = {round(x["timestamp"], 3) for x in ocr}
        rank = {Finding.SATISFIED: 3, Finding.AMBIGUOUS: 2}
        for q in requirements:
            r = by_id.get(q.id)
            if not (r and q.approved and q.type == RequirementType.TEXT and q.target and q.id in scores.ids and r.status != Status.PASS):
                continue
            k = scores.ids.index(q.id)
            picks = [i for i in sorted(reel_idx, key=lambda i: -scores.raw[i, k]) if round(pool.frames[i]["timestamp"], 3) not in read][:limit]
            if not picks:
                continue
            notify("verification_text", 0.8, "Taking a closer look for short on-screen text")
            try:
                extra = self._ocr(ocr_reader, sorted((pool.frames[i]["timestamp"], Path(pool.frames[i]["path"])) for i in picks), 0.0)
            except RuntimeError:
                return
            better = check_text(q, ocr + extra)
            if rank.get(better.finding, 1) > rank.get(r.finding, 1):
                for field in ("status", "finding", "actual", "reason", "method", "score", "recommendation", "evidence"):
                    setattr(r, field, getattr(better, field))

    def _refine_text_intervals(self, requirements, by_id, raw_frames, ocr_reader, notify, spacing: float = 0.3):
        """Trim a found text clip to where the words are actually readable.

        The first search reads about one frame per second, so its interval is
        coarse.  Reading the frames around the best match tells where the
        lettering starts and ends, so the inserted footage is the text itself.
        """
        if not (raw_frames and ocr_reader):
            return
        import config
        from video_engine.metadata import inspect_video
        from video_engine.ocr import frame_texts, phrase_similarity, token_coverage
        for q in requirements:
            r = by_id.get(q.id)
            if not (r and q.approved and q.type == RequirementType.TEXT and q.target):
                continue
            cands = [e for e in r.evidence if e.role == EvidenceRole.RECOVERY_CANDIDATE and e.validated and e.interval_start is not None]
            for e in cands[:2]:
                frames = sorted((f["timestamp"], Path(f["path"])) for f in raw_frames
                                if f.get("source_video_path") == e.source_video_path and e.interval_start - 0.6 <= f["timestamp"] <= e.interval_end + 0.6)
                if not frames:
                    continue
                try:
                    found = frame_texts(self._ocr(ocr_reader, frames, spacing))
                except RuntimeError:
                    return
                hits = sorted(t for t, text in found.items()
                              if phrase_similarity(q.target, text) >= config.TEXT_FUZZY_THRESHOLD or token_coverage(q.target, [text]) >= 0.6)
                if not hits:
                    continue
                try:
                    end_of_clip = float(inspect_video(e.source_video_path).duration_seconds or hits[-1] + spacing)
                except Exception:
                    end_of_clip = hits[-1] + spacing
                e.interval_start = round(max(0.0, hits[0] - 0.1), 2)
                e.interval_end = round(min(end_of_clip, hits[-1] + spacing), 2)
                e.timestamp = hits[0]
                e.path = str(next(p for t, p in frames if round(t, 3) == hits[0]))

    # -- OCR text recovery ----------------------------------------------------
    @staticmethod
    def _text_recovery(requirements, by_id, raw_frames, ocr_reader, notify):
        pending = [q for q in requirements if q.approved and q.type == RequirementType.TEXT and by_id[q.id].status != Status.PASS and q.target]
        if not (pending and raw_frames and ocr_reader):
            return
        notify("verification_text_recovery", 0.86, "Searching raw clips for missing campaign text")
        raw_ocr: list[dict] = []
        by_clip: dict[str, list[dict]] = {}
        for frame in raw_frames:
            by_clip.setdefault(frame.get("source_video_path") or "", []).append(frame)
        try:
            for clip, frames in by_clip.items():
                for item in ocr_reader([(f["timestamp"], Path(f["path"])) for f in frames]):
                    raw_ocr.append({**item, "source_video_path": clip})
        except RuntimeError as exc:
            notify("verification_text_recovery", 0.87, f"OCR unavailable for raw clips: {exc}")
            return
        import config
        for q in pending:
            candidates = find_text_recovery(q.target, raw_ocr, config.TEXT_FUZZY_THRESHOLD)
            by_id[q.id].evidence += candidates
            if not candidates:
                by_id[q.id].recommendation += " The text was not found in your raw clips either."

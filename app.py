from __future__ import annotations
import os
import hashlib, shutil, time
from pathlib import Path
import streamlit as st
from config import DATA, STORAGE, CACHE, OUTPUTS, MAX_UPLOAD_MB, DEMO_CAMPAIGN
import config

# A running Streamlit worker can briefly hold an older config module while a
# source reload is in progress.  Keep the UI available in that case; config.py
# still defines the canonical value for normal runs.
OPENAI_ENABLED = getattr(config, "OPENAI_ENABLED", bool(os.getenv("OPENAI_API_KEY")))
from document_engine.pdf_extractor import extract_pdf
from video_engine.ocr import read_frames
from agents.coordinator import CutGuardCoordinator
from reporting.report_generator import save_json, delivery_status, evidence_timeline
from recovery.clip_extractor import extract_clip
from product.restore import latest_state, media_payload
from product.guard import AlreadyRunning, StillBusy, heavy_job_guard
from schemas import EvidenceRole, Finding, RequirementType, Status
from product.store import ProductStore
from product.persistence import persist_media
from product.object_store import ObjectStoreError, R2ObjectStore, configured_object_store
from product.limits import MAX_CREATOR_STORAGE_BYTES, MAX_GLOBAL_STORAGE_BYTES, RETENTION_DAYS, expires_at, human_bytes, validate_upload

st.set_page_config(page_title="CutGuard", page_icon="✦", layout="wide")
# ---------------------------------------------------------------- styling
st.markdown("""<style>
 .stApp {background:#0f0f13;color:#f4f1f8}
 .block-container {max-width:1100px;padding-top:1.6rem}
 h1,h2,h3 {letter-spacing:-.03em}
 .brand {font-size:1.9rem;font-weight:800;letter-spacing:-.04em}
 .brand span {color:#ad8cff}
 .tagline {color:#a7a1b2;margin-top:-.3rem}
 .card {border:1px solid #2b2833;border-radius:14px;padding:14px 16px;background:#17161c;margin-bottom:10px}
 .row {display:flex;gap:12px;align-items:flex-start}
 .icon {width:28px;height:28px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:800;flex:none}
 .ok .icon {background:#1d3b2a;color:#69d69a} .bad .icon {background:#46201f;color:#ff7a7a}
 .warn .icon {background:#433418;color:#f1bc63} .note .icon {background:#2a2836;color:#b8b2c6}
 .title {font-weight:650} .line {color:#b8b2c6;font-size:.92rem;margin-top:2px}
 .summary {border-radius:16px;padding:20px 22px;margin:6px 0 16px 0;font-size:1.25rem;font-weight:750}
 .summary.ok {background:#15271d;color:#7fe0a6;border:1px solid #24543a}
 .summary.warn {background:#2b2313;color:#f3c776;border:1px solid #5a4620}
 .summary small {display:block;font-size:.9rem;font-weight:500;color:#c9c2d4;margin-top:4px}
 [data-testid="stSidebar"] {background:#131218}
 .signin {margin:8vh 0 0 0}
 .signin .brand {font-size:2.3rem} .signin .tagline {margin-bottom:1.4rem}
 .tl {display:flex;gap:2px;height:30px;border-radius:9px;overflow:hidden;margin:4px 0 2px 0}
 .tl-reel {background:#34313d} .tl-clip {background:#ad8cff}
 .tl-axis {display:flex;justify-content:space-between;color:#8d879a;font-size:.78rem}
 .tl-keys {display:flex;flex-wrap:wrap;gap:14px;color:#c9c2d4;font-size:.86rem;margin:6px 0 10px 0}
 .tl-dot {display:inline-block;width:9px;height:9px;border-radius:3px;background:#ad8cff;margin-right:6px}
</style>""", unsafe_allow_html=True)

# Production enables this explicitly.  Keeping it off by default preserves the
# existing local single-user workflow while the private-beta backend is tested.
PRIVATE_BETA = os.getenv("CUTGUARD_PRIVATE_BETA", "0") == "1"
STORE_BACKEND = os.getenv("CUTGUARD_STORE_BACKEND", "local").lower()
ASYNC_JOBS = os.getenv("CUTGUARD_ASYNC_JOBS", "0") == "1"
if STORE_BACKEND == "supabase":
    from product.supabase_store import SupabaseStore
    # Streamlit re-executes this script on every interaction.  The Supabase
    # client holds the creator's signed-in session, so it must survive reruns:
    # keep exactly one per browser session.  (Never st.cache_resource: that
    # would share one creator's session with every visitor.)
    if "supabase_store" not in st.session_state:
        st.session_state.supabase_store = SupabaseStore()
    beta_store = st.session_state.supabase_store
else:
    beta_store = ProductStore(STORAGE / "private_beta.sqlite3")
object_store = configured_object_store(STORAGE / "private_media")

def save_cloud_session() -> None:
    """Keep the creator's short-lived session only in this Streamlit session."""
    if STORE_BACKEND == "supabase":
        tokens = beta_store.session_tokens()
        if tokens:
            st.session_state.supabase_access_token, st.session_state.supabase_refresh_token = tokens

def beta_login() -> dict | None:
    """Sign in to the selected invite-only beta backend."""
    if not PRIVATE_BETA:
        return None
    if st.session_state.get("beta_user"):
        if STORE_BACKEND != "supabase" or getattr(beta_store, "user", None):
            return st.session_state.beta_user
        # The client lost its session (e.g. it was rebuilt): restore it from the
        # tokens kept for this browser session, or ask the creator to sign in.
        st.session_state.pop("beta_user", None)
    if STORE_BACKEND == "supabase" and st.session_state.get("supabase_access_token"):
        restored = beta_store.restore_session(st.session_state.supabase_access_token, st.session_state.supabase_refresh_token)
        if restored:
            st.session_state.beta_user = restored
            return restored
    _, middle, _ = st.columns([1, 1.2, 1])
    with middle:
        st.markdown('<div class="signin"><div class="brand">Cut<span>Guard</span></div><div class="tagline">Every edit. Verified.</div></div>',
                    unsafe_allow_html=True)
        with st.form("beta_login"):
            email=st.text_input("Email")
            password=st.text_input("Password", type="password")
            if st.form_submit_button("Sign in", type="primary", width="stretch"):
                user=beta_store.authenticate(email, password)
                if user:
                    st.session_state.beta_user=user; save_cloud_session(); st.rerun()
                st.error("That email and password don't match.")
        if STORE_BACKEND == "supabase":
            st.caption("CutGuard is invite-only during the beta.")
        else:
            with st.expander("I have an invite code"):
                with st.form("beta_invite"):
                    email=st.text_input("Invited email")
                    code=st.text_input("Invite code", type="password")
                    password=st.text_input("Create password", type="password")
                    if st.form_submit_button("Create my account"):
                        try:
                            user_id=beta_store.accept_invite(email, code, password)
                            st.session_state.beta_user={"id":user_id,"email":email.lower().strip()}; st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
    st.stop()

beta_user=beta_login()

def purge_expired_media() -> None:
    """Remove this creator's expired metadata and private objects on app access.

    R2 lifecycle cleanup supplies the independent seven-day deletion guarantee;
    this removes database records promptly whenever the creator returns.
    """
    if not beta_user:
        return
    try:
        expired = beta_store.expired_assets_for(beta_user["id"])
    except Exception:
        return  # never block the creator's workspace on housekeeping
    for asset in expired:
        try:
            object_store.delete(asset["object_path"])
        except Exception:
            # Lifecycle cleanup may have removed the object first.  The database
            # row must still disappear so expired media is not restorable.
            pass
        try:
            beta_store.delete_asset(beta_user["id"], asset["id"])
        except Exception:
            pass  # retried on the next visit and by the worker's hourly sweep

purge_expired_media()

def materialize_asset(asset: dict) -> Path:
    """Return an owned asset as a local processing path without public access."""
    path = asset["object_path"]
    if not path.startswith("r2://"):
        local = Path(path)
        if not local.is_file():
            raise ObjectStoreError("This local media file is no longer available.")
        return local
    destination = CACHE / "restored" / asset["id"] / Path(asset["original_name"]).name
    return object_store.local_path(path, destination)

def persist_asset(kind: str, path: Path, original_name: str, size: int) -> str | None:
    """Save campaign media once, interruption-safely (see product/persistence.py)."""
    if not beta_user or not st.session_state.get("campaign_id"):
        return None
    asset_hash=file_digest(path)
    key=f"stored_asset_{kind}_{st.session_state.campaign_id}_{asset_hash}"
    if st.session_state.get(key):
        return st.session_state[key]
    try:
        asset_id, _created = persist_media(
            beta_store, object_store, owner_id=beta_user["id"], campaign_id=st.session_state.campaign_id, kind=kind,
            path=path, original_name=original_name, size=size, digest=asset_hash, expires_at=expires_at(),
            remote=isinstance(object_store, R2ObjectStore))
    except ObjectStoreError:
        raise
    except Exception as exc:
        raise ObjectStoreError("Private cloud upload failed; nothing was saved to the campaign.") from exc
    if kind == "EDIT":
        existing = next((r["id"] for r in beta_store.revisions_for(beta_user["id"], st.session_state.campaign_id) if r.get("asset_id") == asset_id), None)
        st.session_state.current_revision_id = existing or beta_store.create_revision(beta_user["id"], st.session_state.campaign_id, asset_id)
    st.session_state[key]=asset_id
    st.session_state.setdefault("asset_id_by_path", {})[str(path)] = asset_id
    return asset_id

def restore_campaign_assets(campaign_id: str) -> None:
    """Restore the signed-in creator's files, last check and last fixed reel after a refresh or reopen."""
    if not beta_user or st.session_state.get("restored_campaign_id") == campaign_id:
        return
    for key in ("requirements", "results", "repair_path", "repair_results", "queued_job_id", "guide_path", "source_paths",
                "original_path", "revision_path", "pages"):
        st.session_state.pop(key, None)
    assets=beta_store.assets_for(beta_user["id"], campaign_id)
    by_kind={kind:[] for kind in ("GUIDE", "RAW", "EDIT", "RECOVERY")}
    path_by_asset = {}
    for asset in assets:
        if asset["kind"] in by_kind:
            try:
                local_path = materialize_asset(asset)
            except ObjectStoreError:
                continue
            if str(local_path) not in map(str, by_kind[asset["kind"]]):
                by_kind[asset["kind"]].append(local_path)
            path_by_asset[asset["id"]] = str(local_path)
            st.session_state.setdefault("asset_id_by_path", {})[str(local_path)] = asset["id"]
    if by_kind["GUIDE"]: st.session_state.guide_path=by_kind["GUIDE"][-1]
    if by_kind["RAW"]:
        st.session_state.source_paths=by_kind["RAW"]
        st.session_state.original_path=by_kind["RAW"][0]
    if by_kind["EDIT"]: st.session_state.revision_path=by_kind["EDIT"][-1]
    try:
        state = latest_state(beta_store.runs_for(beta_user["id"], campaign_id), path_by_asset)
    except Exception:
        state = {}
    if "check" in state:
        st.session_state.requirements = state["check"]["requirements"]
        st.session_state.results = state["check"]["results"]
        st.session_state.results_inputs = inputs_signature()
    if "repair" in state and Path(state["repair"]["path"]).exists():
        st.session_state.repair_path = state["repair"]["path"]
        st.session_state.repair_results = state["repair"]["results"]
    if "pending_job_id" in state:
        st.session_state.queued_job_id = state["pending_job_id"]
    st.session_state.restored_campaign_id=campaign_id


def inputs_signature() -> tuple:
    """What a check depends on: the reel, the raw clips and the approved checklist."""
    reqs = st.session_state.get("requirements") or []
    return (str(st.session_state.get("revision_path") or ""),
            tuple(sorted(str(p) for p in st.session_state.get("source_paths") or [])),
            tuple((r.id, r.approved, r.description, r.target, tuple(sorted((r.parameters or {}).items()))) for r in reqs))


def stale_notice() -> None:
    if st.session_state.get("results") and st.session_state.get("results_inputs") not in (None, inputs_signature()):
        st.info("You've changed your files or checklist since the last check. Press “Check my reel” in ② Checklist to include them.")


def job_owner() -> str:
    """One heavy job per creator (signed in) or per browser session."""
    if beta_user:
        return f"creator:{beta_user['id']}"
    from streamlit.runtime.scriptrunner import get_script_run_ctx
    ctx = get_script_run_ctx()
    return f"session:{ctx.session_id if ctx else 'local'}"


def waiting_message(slot):
    """Shown while another creator's video is being processed."""
    def show(seconds: float) -> None:
        slot.info(f"Another video is being processed right now. Yours starts automatically in a moment. "
                  f"Please keep this page open. (waiting {int(seconds // 60)}:{int(seconds % 60):02d})")
    return show


GUARD_MESSAGES = {
    AlreadyRunning: "You already have a video being processed. It will finish in a moment, then you can start the next one.",
    StillBusy: "CutGuard is very busy right now. Please try again in a few minutes.",
}


def run_payload(paths: list) -> dict:
    """What a saved run needs so it can be shown again later."""
    return {"requirements": [item.model_dump(mode="json") for item in st.session_state.requirements],
            "media": media_payload(st.session_state.get("asset_id_by_path", {}), [str(p) for p in paths]),
            "external_vision_consent": bool(st.session_state.get("external_vision_consent", False))}


def poll_background_job() -> str | None:
    """Pick up a queued check's results once the private worker has finished it."""
    job_id = st.session_state.get("queued_job_id")
    if not (job_id and beta_user):
        return None
    try:
        job = beta_store.job_for(beta_user["id"], job_id)
    except Exception:
        return "waiting"
    if not job:
        st.session_state.pop("queued_job_id", None)
        return None
    if job["status"] == "COMPLETE":
        path_by_asset = {v: k for k, v in st.session_state.get("asset_id_by_path", {}).items()}
        state = latest_state([job], path_by_asset)
        if "check" in state:
            st.session_state.requirements = state["check"]["requirements"]
            st.session_state.results = state["check"]["results"]
            st.session_state.results_inputs = inputs_signature()
            for key in ("repair_path", "repair_results"):
                st.session_state.pop(key, None)
        st.session_state.pop("queued_job_id", None)
        return "done"
    if job["status"] == "FAILED":
        st.session_state.pop("queued_job_id", None)
        st.session_state.job_error = job.get("detail") or "The background check stopped."
        return "failed"
    st.session_state.job_progress = float(job.get("progress") or 0)
    return "waiting"

def digest(data: bytes) -> str: return hashlib.sha256(data).hexdigest()[:16]

def file_digest(path: Path) -> str:
    """Hash persisted media without loading a multi-gigabyte upload into RAM."""
    hasher=hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()

def clear_analysis_state() -> None:
    """Drop derived evidence only; never touch uploads, demo media or model weights.

    The model caches (CLIP under ``huggingface``, OCR under ``easyocr``) live
    inside CACHE in local development; deleting them would silently disable
    visual and text checks on the next offline run.
    """
    protected = {config.HF_CACHE.resolve(), config.EASYOCR_CACHE.resolve()}
    for item in CACHE.iterdir():
        if item.resolve() in protected:
            continue
        if item.is_dir(): shutil.rmtree(item)
        else: item.unlink()
    for key in ("pages", "requirements", "results", "metadata", "ocr", "agent_stages", "requirement_stages", "analysis_seconds", "source_paths", "excluded_sources"):
        st.session_state.pop(key, None)

def load_demo_campaign() -> tuple[bool, str]:
    files = [DEMO_CAMPAIGN["guide"], DEMO_CAMPAIGN["reel"], *DEMO_CAMPAIGN["raw_clips"]]
    missing = [path.name for path in files if not path.is_file()]
    if missing:
        return False, "Demo files were not found in data/: " + ", ".join(missing)
    clear_analysis_state()
    st.session_state.guide_path = DEMO_CAMPAIGN["guide"]
    st.session_state.revision_path = DEMO_CAMPAIGN["reel"]
    # The finished reel is never part of its own raw-clip library.
    st.session_state.source_paths = [p for p in DEMO_CAMPAIGN["raw_clips"] if p != DEMO_CAMPAIGN["reel"]]
    return True, "Demo files loaded: one guide, one finished reel and separate raw clips. Prior derived analysis was cleared."

def invalidate_legacy_demo_session() -> None:
    """Prevent generated-demo uploads/evidence from surviving an application update."""
    paths = (st.session_state.get("guide_path"), st.session_state.get("original_path"), st.session_state.get("revision_path"))
    if any(path and "cutguard_demo_" in Path(path).name for path in paths):
        clear_analysis_state()
        for key in ("guide_path", "original_path", "revision_path"):
            st.session_state.pop(key, None)

invalidate_legacy_demo_session()
def store(upload, prefix: str) -> Path:
    current_total = beta_store.storage_used(beta_user["id"]) if beta_user else 0
    application_total = beta_store.total_storage_used() if beta_user else 0
    validate_upload(upload.size, current_total, application_total)
    suffix=Path(upload.name).suffix.lower(); allowed={"guide":{'.pdf'}, "original":{'.mov','.mp4'}, "revision":{'.mov','.mp4'}}[prefix]
    if suffix not in allowed: raise ValueError(f"{prefix.title()} files must be {', '.join(allowed)}")
    target=STORAGE / f"{prefix}_{digest(upload.getvalue())}{suffix}"
    if not target.exists(): target.write_bytes(upload.getvalue())
    return target
def record_stage(agent: str, state: str, _progress: float, detail: str):
    st.session_state.setdefault("agent_stages", []).append({"agent":agent,"state":state,"detail":detail,"at":time.time()})
    job_id = st.session_state.get("active_job_id")
    if job_id:
        try:
            beta_store.update_job(job_id, "RUNNING", min(0.99, max(0.0, _progress)), detail)
        except Exception:
            # A transient status-write outage must not turn a completed local
            # verification into a false result. The final write is retried.
            pass

def run_analysis(source_paths=None, baseline_path=None, progress=None):
    """Verify the finished reel.  Raw clips are optional and used only for recovery.

    Previously the default argument read ``st.session_state.original_path``
    eagerly, which raised before verification started whenever no raw clips
    had been uploaded.
    """
    if source_paths is None:
        source_paths = list(st.session_state.get("source_paths") or [])
    continuity = baseline_path is not None
    if ASYNC_JOBS and STORE_BACKEND == "supabase" and beta_user and st.session_state.get("campaign_id"):
        asset_ids = st.session_state.get("asset_id_by_path", {})
        source_ids = [asset_ids.get(str(path)) for path in source_paths]
        revision_id = asset_ids.get(str(st.session_state.revision_path))
        baseline_id = asset_ids.get(str(baseline_path)) if continuity else None
        if not all(source_ids) or not revision_id or (continuity and not baseline_id):
            raise RuntimeError("Queued verification requires persisted campaign media. Reload the campaign and try again.")
        payload = {"source_asset_ids": source_ids, "revision_asset_id": revision_id, "baseline_asset_id": baseline_id,
                   **run_payload([*source_paths, st.session_state.revision_path])}
        job_id = beta_store.enqueue_job(beta_user["id"], st.session_state.campaign_id, payload, st.session_state.get("current_revision_id"))
        st.session_state.queued_job_id = job_id
        return None
    job_id = (beta_store.start_job(beta_user["id"], st.session_state.campaign_id, st.session_state.get("current_revision_id"),
                                   mode="CONTINUITY" if continuity else "BRAND_COMPLIANCE",
                                   payload=run_payload([*source_paths, st.session_state.revision_path, *([baseline_path] if continuity else [])]))
              if beta_user and st.session_state.get("campaign_id") else None)
    st.session_state.agent_stages=st.session_state.get("requirement_stages", [])[:]
    st.session_state.active_job_id = job_id
    try:
        wait_slot = st.empty()
        with heavy_job_guard().run(job_owner(), waiting_message(wait_slot)):
            wait_slot.empty()
            run=CutGuardCoordinator().analyze(
                source_paths,
                st.session_state.revision_path,
                st.session_state.requirements,
                read_frames,
                progress or record_stage,
                allow_external_vision=bool(st.session_state.get("external_vision_consent", False)),
                baseline_path=baseline_path,
            )
        st.session_state.metadata=run.revision_analysis.metadata; st.session_state.ocr=run.ocr
        st.session_state.excluded_sources=run.excluded_sources
        st.session_state.results=run.results
        st.session_state.check_job_id = job_id
        st.session_state.results_inputs = inputs_signature()
        st.session_state.analysis_seconds=time.time()
        if job_id:
            beta_store.update_job(job_id, "COMPLETE", 1.0, "Continuity comparison complete" if continuity else "Verification complete", [result.model_dump(mode="json") for result in run.results])
    except Exception as exc:
        if job_id:
            beta_store.update_job(job_id, "FAILED", 1.0, f"Verification stopped safely: {exc}")
        raise
    finally:
        st.session_state.pop("active_job_id", None)

# ============================================================================
# Creator interface.  Plain language only: no requirement IDs, scores, model
# names or agent steps are shown to creators.
# ============================================================================
from repair.assembler import Insertion, add_insertion, assemble, plan as plan_repair
from product.restore import REPAIR_MODE
from repair.audio import render_notes, silent_spans
from repair.fit import fit_to_length, protected_spans
from repair.preview import preview_clip
from repair.placement import exact_cuts, shot_changes, suggest as suggest_placement
from video_engine.metadata import inspect_video

TECHNICAL = (RequirementType.DURATION, RequirementType.ASPECT, RequirementType.FORMAT)
RECOVERABLE = (RequirementType.VISUAL, RequirementType.ACTIVITY, RequirementType.OPENING, RequirementType.TEXT)
FRIENDLY_PROGRESS = [
    ("raw_", "Looking through your raw clips…"),
    ("reel", "Watching your reel…"),
    ("Reading text", "Reading on-screen text…"),
    ("Embedding", "Matching each item on the brand's list…"),
    ("Checked", "Matching each item on the brand's list…"),
    ("Searching raw clips", "Searching your clips for anything missing…"),
    ("complete", "Finishing up…"),
]


def clock(seconds: float | None) -> str:
    seconds = max(0.0, float(seconds or 0))
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def moment(seconds: float | None) -> str:
    """0:02.5 style, for short clips where whole seconds are too coarse."""
    seconds = max(0.0, float(seconds or 0))
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def friendly_title(req) -> str:
    p = req.parameters or {}
    if req.type == RequirementType.DURATION:
        lo, hi = p.get("min_seconds"), p.get("max_seconds")
        if lo is not None and hi is not None:
            return f"Length between {lo:g} and {hi:g} seconds"
        return f"Length at least {lo:g} seconds" if lo is not None else (f"Length up to {hi:g} seconds" if hi is not None else "Video length")
    if req.type == RequirementType.ASPECT:
        return f"Shape {p['aspect']}" if p.get("aspect") else (f"{p['orientation'].title()} video" if p.get("orientation") else "Video shape")
    if req.type == RequirementType.FORMAT:
        return "File type " + " or ".join(x.upper() for x in p.get("extensions", [])) if p.get("extensions") else "File type"
    if req.type == RequirementType.TEXT and req.target:
        return f"Text on screen: “{req.target}”"
    text = (req.description or req.target or "").strip()
    for prefix in ("REQUIRED:", "Required:", "MUST:", "Must:"):
        text = text.removeprefix(prefix).strip()
    return text[:1].upper() + text[1:] if text else "Brand requirement"


def candidates_for(result):
    return [e for e in result.evidence if e.role == EvidenceRole.RECOVERY_CANDIDATE or (e.role is None and e.source_video_path)]


def reel_span(result):
    reel = [e for e in result.evidence if e.role in (None, EvidenceRole.REEL)]
    starts = [e.interval_start if e.interval_start is not None else e.timestamp for e in reel]
    return min(starts) if starts else None


def describe(result, req) -> tuple[str, str, str]:
    """(icon, colour class, one plain sentence) for a result: where it stands and what to do next."""
    found = candidates_for(result)
    if result.status == Status.PASS:
        at = reel_span(result)
        return "✓", "ok", (f"In your reel at {clock(at)}" if at is not None and req.type not in TECHNICAL else "Looks good")
    if result.finding == Finding.LIKELY:
        at = reel_span(result)
        return "≈", "note", (f"Likely in your reel at {clock(at)}. Watch that moment and confirm." if at is not None
                             else "Likely in your reel. Watch it and confirm.")
    if result.status == Status.FAIL:
        return "✗", "bad", result.recommendation
    if req.type == RequirementType.SUBJECTIVE:
        return "✎", "note", "Your call: CutGuard doesn't judge creative style"
    if result.finding == Finding.AMBIGUOUS and req.type not in TECHNICAL:
        at = reel_moment(result)
        return "?", "warn", ("Possibly in your reel" + (f" near {clock(at[0] + 0.5)}" if at else "")
                            + ". Watch it, then say yes, or let CutGuard find footage in your clips.")
    if found:
        where = f"{Path(found[0].source_video_path or '').name} at {moment(found[0].interval_start)}"
        if found[0].validated:
            return "!", "warn", f"Not in your reel yet. Found in your clip {where}. Add it in ④ Fix & export."
        return "!", "warn", f"Not in your reel yet. Possibly in your clip {where}. Check it and add it in ④ Fix & export."
    if result.finding in (Finding.NOT_DETECTED, Finding.AMBIGUOUS):
        if st.session_state.get("source_paths"):
            return "!", "warn", "Not in your reel, and not in your raw clips either. Film it, or upload a clip that shows it."
        return "!", "warn", "Not in your reel. Upload raw clips in ① Files so CutGuard can find it."
    return "?", "note", "CutGuard couldn't check this one. Please watch your reel for it."


def evidence_image(result):
    for e in result.evidence:
        if e.role in (None, EvidenceRole.REEL) and e.path and Path(e.path).exists():
            return e.path
    for e in candidates_for(result):
        if e.path and Path(e.path).exists():
            return e.path
    return None


def edit_requirement(req, index: int) -> None:
    """Let the creator correct what is checked, in plain words."""
    if req.type == RequirementType.DURATION:
        c1, c2 = st.columns(2)
        lo = c1.number_input("Shortest (seconds, 0 = no minimum)", 0.0, 3600.0, float(req.parameters.get("min_seconds") or 0), 0.5, key=f"min_{index}")
        hi = c2.number_input("Longest (seconds, 0 = no maximum)", 0.0, 3600.0, float(req.parameters.get("max_seconds") or 0), 0.5, key=f"max_{index}")
        req.parameters = {k: v for k, v in {"min_seconds": lo or None, "max_seconds": hi or None}.items() if v is not None}
    elif req.type == RequirementType.ASPECT:
        value = st.text_input("Shape (width:height, e.g. 9:16, 1:1, 4:5)", req.parameters.get("aspect", ""), key=f"aspect_{index}").strip()
        req.parameters = {"aspect": value} if value else {k: v for k, v in req.parameters.items() if k == "orientation"}
    elif req.type == RequirementType.FORMAT:
        value = st.text_input("Accepted file types (comma separated)", ", ".join(req.parameters.get("extensions", [])), key=f"formats_{index}")
        req.parameters = {"extensions": [x.strip().lower().lstrip(".") for x in value.replace(" or ", ",").split(",") if x.strip()]}
    elif req.type == RequirementType.TEXT:
        req.target = st.text_input("Exact words that must appear", req.target or "", key=f"text_{index}")
    elif req.type in (RequirementType.VISUAL, RequirementType.ACTIVITY, RequirementType.OPENING):
        req.target = st.text_input("Describe what should be seen (e.g. ‘hands slicing strawberries’)", req.target or req.description, key=f"target_{index}")
        if req.type == RequirementType.OPENING:
            req.parameters = {**req.parameters, "window_seconds": st.number_input("Must appear within the first (seconds)", 0.5, 60.0, float(req.parameters.get("window_seconds", 3)), 0.5, key=f"window_{index}")}
    else:
        st.caption("This one is a creative choice, so you check it yourself.")


class FriendlyProgress:
    """Turns internal progress events into one calm progress bar."""

    def __init__(self, label: str):
        self.bar = st.progress(0.0, text=label)
        self.value = 0.0

    def __call__(self, agent: str, state: str, value: float, detail: str) -> None:
        record_stage(agent, state, value, detail)
        text = next((msg for key, msg in FRIENDLY_PROGRESS if key in detail), None)
        self.value = max(self.value, min(0.98, float(value or 0)))
        if text:
            self.bar.progress(self.value, text=text)

    def done(self, text: str) -> None:
        self.bar.progress(1.0, text=text)


def clip_duration(path: str) -> float:
    cache = st.session_state.setdefault("clip_durations", {})
    if path not in cache:
        cache[path] = float(inspect_video(path).duration_seconds or 0)
    return cache[path]



# ---------------------------------------------------------------- header + sidebar
st.markdown('<div class="brand">Cut<span>Guard</span></div><div class="tagline">Every edit. Verified.</div>', unsafe_allow_html=True)

campaign = "My campaign"
with st.sidebar:
    st.markdown("### Campaign")
    if beta_user:
        st.caption(f"Signed in as {beta_user['email']}")
        campaigns = beta_store.campaigns_for(beta_user["id"])
        if campaigns:
            ids = [item["id"] for item in campaigns]
            current = st.session_state.get("campaign_id")
            # No campaign opens by itself after sign-in: the creator picks one (or creates one).
            selected = st.selectbox("Campaign", ids, index=ids.index(current) if current in ids else None,
                                    placeholder="Choose a campaign…",
                                    format_func=lambda value: next(item["name"] for item in campaigns if item["id"] == value), label_visibility="collapsed")
            if selected:
                st.session_state.campaign_id = selected
                campaign = beta_store.campaign_for(beta_user["id"], selected)["name"]
                restore_campaign_assets(selected)
        with st.popover("New campaign"):
            with st.form("create_campaign"):
                new_campaign = st.text_input("Campaign name")
                if st.form_submit_button("Create campaign"):
                    st.session_state.campaign_id = beta_store.create_campaign(beta_user["id"], new_campaign)
                    st.session_state.restored_campaign_id = None
                    st.rerun()
    else:
        campaign = st.text_input("Campaign name", "My campaign", label_visibility="collapsed")
    st.markdown("### Privacy")
    st.toggle(
        "Ask AI to double-check unclear shots",
        key="external_vision_consent",
        help="Off by default. When on, CutGuard may send a few still images (never whole videos) to OpenAI, only for shots it can't decide on.",
    )
    st.caption("Your videos are checked on this computer. Files are private and deleted automatically after "
               f"{RETENTION_DAYS} days. Up to {MAX_UPLOAD_MB} MB per file, {human_bytes(MAX_CREATOR_STORAGE_BYTES)} in total.")
    if all(p.is_file() for p in [DEMO_CAMPAIGN["guide"], DEMO_CAMPAIGN["reel"], *DEMO_CAMPAIGN["raw_clips"]]):
        if st.button("Try with sample files", width="stretch"):
            loaded, message = load_demo_campaign()
            (st.success if loaded else st.error)("Sample files loaded." if loaded else message)
            if loaded:
                st.rerun()

STEPS = ["① Files", "② Checklist", "③ Results", "④ Fix & export"]

if beta_user and not st.session_state.get("campaign_id"):
    st.info("Choose a campaign in the sidebar, or create a new one.")
    st.stop()


def go(target: str) -> None:
    """Move to another step (applied before the step bar is drawn on the next run)."""
    st.session_state.nav_to = target
    st.rerun()


if "nav_to" in st.session_state:
    st.session_state.step = st.session_state.pop("nav_to")
if st.session_state.get("step") not in STEPS:
    st.session_state.step = (STEPS[2] if st.session_state.get("results") else
                             STEPS[1] if st.session_state.get("requirements") else STEPS[0])
step = st.segmented_control("Step", STEPS, key="step", label_visibility="collapsed") or STEPS[0]
st.write("")

# ---------------------------------------------------------------- 1. upload
if step == STEPS[0]:
    st.subheader("Add your files")
    a, b, c = st.columns(3)
    guide_upload = a.file_uploader("Brand guide", type="pdf", help="The PDF the brand sent you.")
    revision_upload = b.file_uploader("Your finished reel", type=["mov", "mp4"], help="The video you plan to post.")
    original_upload = c.file_uploader("Raw clips (optional)", type=["mov", "mp4"], accept_multiple_files=True,
                                      help="Your original footage. CutGuard searches it for anything missing from the reel.")
    if guide_upload:
        try:
            st.session_state.guide_path = store(guide_upload, "guide")
            persist_asset("GUIDE", st.session_state.guide_path, guide_upload.name, guide_upload.size)
        except (ValueError, ObjectStoreError) as e:
            a.error(str(e))
    if revision_upload:
        try:
            st.session_state.revision_path = store(revision_upload, "revision")
            persist_asset("EDIT", st.session_state.revision_path, revision_upload.name, revision_upload.size)
        except (ValueError, ObjectStoreError) as e:
            b.error(str(e))
    if original_upload:
        try:
            paths = [store(upload, "original") for upload in original_upload]
            st.session_state.source_paths = paths
            st.session_state.original_path = paths[0]
            for upload, path in zip(original_upload, paths):
                persist_asset("RAW", path, upload.name, upload.size)
        except (ValueError, ObjectStoreError) as e:
            c.error(str(e))
    status = []
    if st.session_state.get("guide_path"): status.append("✓ Brand guide")
    if st.session_state.get("revision_path"): status.append("✓ Finished reel")
    if st.session_state.get("source_paths"): status.append(f"✓ {len(st.session_state.source_paths)} raw clip{'s' if len(st.session_state.source_paths) != 1 else ''}")
    if status:
        st.caption("   ·   ".join(status))
    for note in st.session_state.get("excluded_sources", []):
        name = note.split(" (")[0]
        st.info(f"We skipped {name}: " + ("it's the same as your finished reel." if "identical" in note else "it's a duplicate of another clip."))
    if st.session_state.get("revision_path"):
        left, _ = st.columns([1, 2])
        left.video(str(st.session_state.revision_path))
    if st.session_state.get("guide_path"):
        if st.button("Read the brand guide", type="primary"):
            with st.spinner("Reading the brand guide…"):
                try:
                    pages = extract_pdf(st.session_state.guide_path)
                    st.session_state.pages = pages
                    st.session_state.requirements = CutGuardCoordinator().parse_pages(pages, record_stage)
                    for key in ("results", "repair_path", "repair_results"):
                        st.session_state.pop(key, None)
                    go(STEPS[1])
                except Exception as e:
                    st.error(f"We couldn't read that PDF: {e}")
    else:
        st.info("Start by adding the brand guide and your finished reel. Raw clips are optional.")
    if st.session_state.get("requirements") and st.session_state.get("revision_path"):
        if st.button("Continue to the checklist →", type="primary", key="to_checklist"):
            go(STEPS[1])
    if beta_user and st.session_state.get("campaign_id"):
        revisions = beta_store.revisions_for(beta_user["id"], st.session_state.campaign_id)
        if revisions:
            with st.expander("Compare with an earlier approved version (optional)"):
                st.caption("If the brand already approved an earlier cut, CutGuard can tell you if this version dropped anything it had.")
                revision_ids = [item["id"] for item in revisions]
                chosen = st.selectbox("Approved version", revision_ids, format_func=lambda value: next(item["original_name"] for item in revisions if item["id"] == value))
                if st.button("Mark as approved"):
                    beta_store.approve_baseline(beta_user["id"], st.session_state.campaign_id, chosen)
                    st.success("Saved as the approved version.")
                    st.rerun()
                baseline = beta_store.baseline_for(beta_user["id"], st.session_state.campaign_id)
                if baseline and st.session_state.get("revision_path") and st.session_state.get("requirements"):
                    if st.button(f"Compare with {baseline['original_name']}"):
                        try:
                            progress = FriendlyProgress("Comparing versions…")
                            run_analysis(baseline_path=materialize_asset(baseline), progress=progress)
                            progress.done("Done. See ③ Results.")
                        except Exception as exc:
                            st.error(f"The comparison stopped: {exc}")

# ---------------------------------------------------------------- 2. checklist
if step == STEPS[1]:
    st.subheader("What the brand asks for")
    requirements = st.session_state.get("requirements")
    if not requirements:
        st.info("Add the brand guide in ① Files and press “Read the brand guide”.")
    else:
        st.caption("Untick anything that doesn't apply, and fix any wording before checking your reel.")
        if st.button("Select all"):
            for i, req in enumerate(requirements):
                req.approved = True
                st.session_state[f"approve_{i}"] = True
        for index, req in enumerate(requirements):
            with st.container(border=True):
                left, right = st.columns([6, 1])
                req.approved = left.checkbox(friendly_title(req), value=req.approved, key=f"approve_{index}")
                left.caption(f"From the guide, page {req.source_page}" + ("  ·  please double-check this one" if req.parameters.get("quote_unverified") else ""))
                with right.popover("Edit"):
                    edit_requirement(req, index)
        ready = bool(st.session_state.get("revision_path"))
        check_slot = st.empty()
        if check_slot.button("Check my reel", type="primary", disabled=not ready):
            check_slot.empty()   # gone while it runs, so it cannot be pressed twice
            if not any(r.approved for r in requirements):
                st.error("Tick at least one item to check.")
            else:
                progress = FriendlyProgress("Getting started…")
                try:
                    run_analysis(progress=progress)
                    for key in ("repair_path", "repair_results"):
                        st.session_state.pop(key, None)
                    progress.done("Done.")
                    go(STEPS[2])
                except (AlreadyRunning, StillBusy) as e:
                    st.warning(GUARD_MESSAGES[type(e)])
                except Exception as e:
                    st.error(f"The check stopped: {e}")
        if not ready:
            st.caption("Add your finished reel in ① Files first.")

# ---------------------------------------------------------------- 3. results
CONFIRMED_BY_YOU = "Confirmed by you after watching it."
NOT_THERE_BY_YOU = "You checked: it is not in your reel."


def save_decision(job_id, results, message="Verification complete") -> None:
    """Store the creator's decision with the check (or the fixed-reel check) so it survives a refresh."""
    if job_id and beta_user and results is not None:
        try:
            beta_store.update_job(job_id, "COMPLETE", 1.0, message, [x.model_dump(mode="json") for x in results])
        except Exception:
            pass   # still decided for this session


def confirm_in_reel(result, job_id=None, results=None, message="Verification complete") -> None:
    """The creator watched the moment and says it shows the item."""
    result.status, result.finding = Status.PASS, Finding.SATISFIED
    result.actual = (result.actual.replace("Likely in your reel", "Shown in the reel")
                     if result.actual and "reel at" in result.actual else "Shown in the reel (you checked)")
    result.reason, result.recommendation = CONFIRMED_BY_YOU, "No action needed."
    save_decision(job_id, results, message)


def not_in_reel(result, job_id=None, results=None) -> None:
    """The creator watched the moment and says the item is not there: treat it as missing."""
    result.status, result.finding = Status.NEEDS_REVIEW, Finding.NOT_DETECTED
    result.actual = "Not in your reel (you checked)"
    result.reason, result.recommendation = NOT_THERE_BY_YOU, "Add it from your raw clips in ④ Fix & export."
    save_decision(job_id, results)


def reel_moment(result) -> tuple[float, float] | None:
    """The reel moment the evidence points at: a confirmed or possible moment, else the closest frame."""
    reel = [e for e in result.evidence if e.role in (None, EvidenceRole.REEL)]
    spans = [(e.interval_start, e.interval_end) for e in reel if e.interval_start is not None and e.interval_end is not None]
    if spans:
        a, b = spans[0]
    elif reel and reel[0].timestamp is not None:
        a, b = reel[0].timestamp, reel[0].timestamp
    else:
        return None
    return max(0.0, a - 0.5), b + 0.7          # a little context either side


def watch_moment(container, video_path, result) -> None:
    """A short preview of exactly the reel moment the evidence points at."""
    span = reel_moment(result)
    if not (span and video_path and Path(str(video_path)).exists()):
        return
    with container.expander(f"Watch the moment ({clock(span[0])})"):
        try:
            st.video(str(preview_clip(str(video_path), span[0], span[1], CACHE / "previews")), loop=True)
        except Exception:
            st.caption("Preview unavailable for this moment.")


def result_card(result, req, show_image=True):
    icon, tone, line = describe(result, req)
    with st.container(border=True):
        cols = st.columns([5, 1]) if show_image else [st.container()]
        cols[0].markdown(f'<div class="row {tone}"><div class="icon">{icon}</div><div><div class="title">{friendly_title(req)}</div>'
                         f'<div class="line">{line}</div></div></div>', unsafe_allow_html=True)
        if result.finding == Finding.LIKELY and cols[0].button("Yes, it's there", key=f"yes_{req.id}"):
            confirm_in_reel(result, st.session_state.get("check_job_id"), st.session_state.get("results"))
            st.rerun()
        if result.finding == Finding.AMBIGUOUS and result.status != Status.PASS and req.type not in TECHNICAL:
            watch_moment(cols[0], st.session_state.get("revision_path"), result)
            yes, no = cols[0].columns(2)
            if yes.button("Yes, it's there", key=f"yes_{req.id}"):
                confirm_in_reel(result, st.session_state.get("check_job_id"), st.session_state.get("results"))
                st.rerun()
            if no.button("No, find recovery footage", key=f"no_{req.id}"):
                not_in_reel(result, st.session_state.get("check_job_id"), st.session_state.get("results"))
                go(STEPS[3])
        image = evidence_image(result) if show_image else None
        if image:
            cols[1].image(image, width="stretch")


@st.fragment(run_every=5)
def background_status():
    status = poll_background_job()
    if status == "waiting":
        st.progress(min(0.99, st.session_state.get("job_progress", 0.0)), text="Checking your reel in the background. You can close this page and come back.")
    elif status in ("done", "failed"):
        st.rerun()


if step == STEPS[2]:
    if st.session_state.get("queued_job_id"):
        background_status()
    if st.session_state.get("job_error"):
        st.error(f"The background check stopped: {st.session_state.pop('job_error')}")
    stale_notice()
    results = st.session_state.get("results", [])
    req_by_id = {r.id: r for r in st.session_state.get("requirements", [])}
    if not results:
        st.info("Your results will appear here after you press “Check my reel”.")
    else:
        pairs = [(r, req_by_id[r.requirement_id]) for r in results if r.requirement_id in req_by_id and req_by_id[r.requirement_id].approved]
        fix = [(r, q) for r, q in pairs if r.status == Status.FAIL or (r.status != Status.PASS and q.type != RequirementType.SUBJECTIVE
                                                                       and (r.finding == Finding.NOT_DETECTED
                                                                            or (r.finding == Finding.AMBIGUOUS and q.type in TECHNICAL)))]
        look = [(r, q) for r, q in pairs if r.status != Status.PASS and (r, q) not in fix]
        good = [(r, q) for r, q in pairs if r.status == Status.PASS]
        if not fix and not look:
            st.markdown('<div class="summary ok">✓ Ready to post<small>Everything the brand asked for is in your reel.</small></div>', unsafe_allow_html=True)
        else:
            parts = [f"{len(fix)} to fix" if fix else "", f"{len(look)} to look at" if look else "", f"{len(good)} done" if good else ""]
            st.markdown(f'<div class="summary warn">{"  ·  ".join(p for p in parts if p)}'
                        f'<small>{"Press “Fix what’s missing” to add footage from your clips." if any(candidates_for(r) for r, _ in fix + look) else "See what is missing below."}</small></div>',
                        unsafe_allow_html=True)
        if any(candidates_for(r) for r, _ in fix + look) and st.session_state.get("source_paths"):
            if st.button("Fix what's missing →", type="primary", key="to_fix"):
                go(STEPS[3])
        if fix:
            st.markdown("#### Missing from your reel")
            for r, q in fix:
                result_card(r, q)
        if look:
            st.markdown("#### Check these yourself")
            for r, q in look:
                result_card(r, q)
        if good:
            st.markdown("#### Already in your reel")
            for r, q in good:
                result_card(r, q, show_image=q.type not in TECHNICAL)
        report = save_json(OUTPUTS / "cutguard_report.json", st.session_state.requirements, results,
                           {"campaign": campaign, "reel": Path(str(st.session_state.revision_path)).name})
        st.download_button("Download report", report.read_bytes(), "cutguard_report.json", "application/json")
    if beta_user and st.session_state.get("campaign_id"):
        with st.expander("Send feedback"):
            feedback = st.text_area("What was useful, confusing, or wrong?", key="creator_feedback")
            if st.button("Send feedback"):
                try:
                    beta_store.add_feedback(beta_user["id"], st.session_state.campaign_id, feedback)
                    st.success("Thank you! Your feedback was sent.")
                except (ValueError, PermissionError) as exc:
                    st.error(str(exc))

# ---------------------------------------------------------------- 4. fix & export
def timeline_html(reel_len: float, insertions: list, drops: list | None = None) -> str:
    """One bar: your reel in grey, added clips in purple, at their real positions and lengths
    (reel moments trimmed to stay within the brand's length are left out)."""
    def kept(a: float, b: float) -> float:
        return (b - a) - sum(max(0.0, min(b, e) - max(a, s)) for s, e in drops or [])
    total = kept(0.0, reel_len) + sum(i.length for i in insertions)
    blocks, cursor = [], 0.0
    for ins in sorted(insertions, key=lambda i: i.at):
        if ins.at > cursor:
            blocks.append(("reel", kept(cursor, ins.at), ""))
        blocks.append(("clip", ins.length, ins.label))
        cursor = max(cursor, ins.at)
    if reel_len > cursor:
        blocks.append(("reel", kept(cursor, reel_len), ""))
    bar = "".join(f'<div class="tl-{kind}" style="flex:{max(length, 0.05):.3f}" title="{label}"></div>' for kind, length, label in blocks)
    keys = "".join(f'<span><i class="tl-dot"></i>{label} · {moment(at)}</span>'
                   for label, at in [(i.label, i.at) for i in sorted(insertions, key=lambda i: i.at)])
    return (f'<div class="tl">{bar}</div><div class="tl-axis"><span>0:00</span><span>{moment(total)}</span></div>'
            f'<div class="tl-keys">{keys}</div>')


if step == STEPS[3]:
    st.subheader("Fix your reel")
    stale_notice()
    results = st.session_state.get("results", [])
    requirements = st.session_state.get("requirements", [])
    req_by_id = {r.id: r for r in requirements}
    raw_clips = [str(p) for p in st.session_state.get("source_paths") or []]
    reel_path = st.session_state.get("revision_path")
    fixable = [(r, req_by_id[r.requirement_id]) for r in results
               if r.requirement_id in req_by_id and req_by_id[r.requirement_id].approved
               and r.status != Status.PASS and r.finding != Finding.LIKELY and req_by_id[r.requirement_id].type in RECOVERABLE]
    if not results:
        st.info("Check your reel first. Anything missing will show up here.")
    elif not fixable:
        st.success("Nothing is missing. Your reel already has everything the brand asked for.")
    elif not raw_clips:
        st.info("Upload your raw clips in ① Files so CutGuard can find the missing shots.")
    else:
        reel_len = clip_duration(str(reel_path))
        cuts = st.session_state.setdefault("reel_cuts", {})
        if str(reel_path) not in cuts:
            from agents.video_analysis_agent import VideoAnalysisAgent
            cuts[str(reel_path)] = exact_cuts(reel_path, shot_changes(VideoAnalysisAgent().analyze(reel_path, "reel").frames))
        results_by_id = {r.requirement_id: r for r in results}
        insertions, skipped = [], []
        st.caption("Clips CutGuard checked are added for you. Possible matches are added only after you watch them and say yes.")
        for r, q in fixable:
            rid, title = q.id, friendly_title(q)
            found = [e for e in candidates_for(r) if e.source_video_path and e.interval_start is not None and Path(e.source_video_path).exists()]
            options = [(e.source_video_path, float(e.interval_start), float(e.interval_end), bool(e.validated), e.validation) for e in found]
            labels = [f"{Path(o[0]).name} · {moment(o[1])}–{moment(o[2])}" + (" · checked" if o[3] else " · possible match") for o in options]
            manual = "Pick another part of my clips…"
            with st.container(border=True):
                st.markdown(f"**{title}**")
                if options:
                    pick = st.selectbox("Footage", labels + [manual], key=f"clip_{rid}")
                else:
                    st.markdown('<div class="line">We couldn\'t find this in your raw clips, so nothing will be added for it.</div>', unsafe_allow_html=True)
                    if not st.toggle("I filmed it. Let me pick the clip", key=f"manual_{rid}"):
                        skipped.append(title)
                        continue
                    pick = manual
                if pick == manual:
                    source = st.selectbox("Clip", raw_clips, index=None, placeholder="Choose a clip", format_func=lambda p: Path(p).name, key=f"manualclip_{rid}")
                    if not source:
                        skipped.append(title)
                        continue
                    length = clip_duration(source)
                    s0, s1, checked, why = 0.0, min(length, 2.0), False, None
                else:
                    source, s0, s1, checked, why = options[labels.index(pick)]
                    length = clip_duration(source)
                left, right = st.columns([1, 2])
                start, end = right.slider("Part of the clip to use", 0.0, round(length, 2), (min(s0, length), min(s1, length)), 0.1,
                                          key=f"trim_{rid}_{Path(source).name}_{s0:.2f}", format="%.1f s")
                where = suggest_placement(q, requirements, results_by_id, reel_len, cuts.get(str(reel_path)))
                at = right.slider("Place it at", 0.0, round(reel_len, 2), float(where.at), 0.1, key=f"at_{rid}", format="%.1f s")
                right.caption(f"Suggested spot: {where.reason}")
                with left:
                    try:
                        st.video(str(preview_clip(source, start, end, CACHE / "previews")), loop=True)
                    except Exception:
                        st.caption("Preview unavailable for this part. You can still add it.")
                if checked:
                    right.markdown(f'<div class="line">✓ {why or "CutGuard checked this clip."}</div>', unsafe_allow_html=True)
                    include = right.toggle("Add to my reel", value=True, key=f"add_{rid}")
                else:
                    right.markdown('<div class="line">Possible match. Watch the preview before adding it.</div>', unsafe_allow_html=True)
                    include = right.checkbox(f"Yes, this shows: {title}", value=False, key=f"confirm_{rid}_{pick}")
                if not include:
                    skipped.append(title)
                    continue
                if end - start < 0.3:
                    right.caption("Choose at least a third of a second.")
                    skipped.append(title)
                    continue
                how = add_insertion(insertions, Insertion(source, start, end, at, title, (rid,)))
                if how == "merged":
                    right.caption("This comes straight after another added clip from the same take, so they play as one piece.")
                elif how == "skipped":
                    right.caption("This is the same footage as another added clip, so it's added only once.")
                elif how == "trimmed":
                    right.caption("Part of this was already added, so only the new part is used.")
                if right.button("Download just this clip", key=f"clip_dl_{rid}"):
                    target = OUTPUTS / f"clip_{Path(source).stem}_{start:.1f}-{end:.1f}.mp4"
                    try:
                        extract_clip(source, start, end, target)
                        st.session_state[f"clip_file_{rid}"] = str(target)
                    except Exception as e:
                        st.error(f"That clip couldn't be cut: {e}")
                if st.session_state.get(f"clip_file_{rid}") and Path(st.session_state[f"clip_file_{rid}"]).exists():
                    clip_file = Path(st.session_state[f"clip_file_{rid}"])
                    right.download_button("Save clip", clip_file.read_bytes(), clip_file.name, "video/mp4", key=f"clip_save_{rid}")

        st.markdown("### Your fixed reel")
        if not insertions:
            st.info("Nothing is selected to add yet. Confirm a clip above to build your fixed reel.")
        else:
            limit = next((q.parameters for q in requirements if q.approved and q.type == RequirementType.DURATION), {})
            lo, hi = limit.get("min_seconds"), limit.get("max_seconds")
            # Stay within the brand's maximum: trim reel shots that show no brand item, then the added clips (repair/fit.py).
            fit = fit_to_length(reel_len, insertions, cuts.get(str(reel_path)), hi, protected_spans(results, requirements))
            new_length = fit.total
            st.markdown(timeline_html(reel_len, fit.insertions, fit.drops), unsafe_allow_html=True)
            st.markdown(f"**{new_length:.1f} s** (was {reel_len:.1f} s) · {len(insertions)} clip{'s' if len(insertions) != 1 else ''} added"
                        + (f" · {len(skipped)} item{'s' if len(skipped) != 1 else ''} not added" if skipped else ""))
            reel_meta = st.session_state.setdefault("reel_meta", {})
            if str(reel_path) not in reel_meta:
                meta = inspect_video(reel_path)
                reel_meta[str(reel_path)] = (meta.has_audio, silent_spans(reel_path, reel_len) if meta.has_audio else [])
            has_audio, silent = reel_meta[str(reel_path)]
            notes = render_notes(fit.insertions, reel_len, has_audio, silent, lo, hi, fit)
            with st.container(border=True):
                st.markdown("**Before you create it**")
                for note in notes:
                    mark = {"info": "♪", "warn": "!", "confirm": "!"}[note.level]
                    st.markdown(f'<div class="line">{mark}&nbsp; {note.text}</div>', unsafe_allow_html=True)
                needs_ok = [n for n in notes if n.level == "confirm"]
                agreed = st.checkbox("Create it anyway. I'll fix the length in my editor.", key="length_ok") if needs_ok else True
            create_slot = st.empty()
            if create_slot.button("Create my fixed reel", type="primary", disabled=not agreed):
                create_slot.empty()   # gone while it runs, so it cannot be pressed twice
                try:
                    wait_slot = st.empty()
                    with heavy_job_guard().run(job_owner(), waiting_message(wait_slot)):
                        wait_slot.empty()
                        bar = st.progress(0.05, text="Putting your reel together…")
                        out = OUTPUTS / f"{Path(str(reel_path)).stem}_fixed.mp4"
                        layout = plan_repair(reel_path, fit.insertions, reel_len, fit.drops)
                        assemble(layout, out)
                        made = inspect_video(out)
                        if not made.duration_seconds or not made.width:
                            raise RuntimeError("the new video could not be read back")
                        bar.progress(0.35, text="Double-checking the fixed reel against every brand item…")
                        recheck = CutGuardCoordinator().analyze([], out, requirements, read_frames,
                                                                lambda a, s_, v, d: bar.progress(0.35 + 0.6 * min(1.0, float(v or 0)), text="Double-checking the fixed reel against every brand item…"),
                                                                allow_external_vision=bool(st.session_state.get("external_vision_consent", False)),
                                                                look_at=layout.inserted_moments())
                    # The creator's decisions carry over.  Footage they confirmed in the reel is never trimmed
                    # or changed by Smart Repair, and a clip they added was one they confirmed (or the vision
                    # check verified), so both still count in the fixed reel.
                    confirmed = {r.requirement_id for r in results if r.status == Status.PASS and r.reason == CONFIRMED_BY_YOU}
                    added = {rid for ins in fit.insertions for rid in ins.requirement_ids}
                    for r in recheck.results:
                        if r.status == Status.PASS or not req_by_id.get(r.requirement_id) or req_by_id[r.requirement_id].type in TECHNICAL:
                            continue
                        if r.requirement_id in confirmed:
                            confirm_in_reel(r)
                            r.reason = "Confirmed by you in your reel; Smart Repair kept that footage unchanged."
                        elif r.requirement_id in added:
                            spans = layout.inserted_moments().get(r.requirement_id, [])
                            confirm_in_reel(r)
                            r.actual = f"Added at {clock(spans[0][0])}" if spans else "Added by Smart Repair"
                            r.reason = "You added this clip after confirming it shows this item."
                    st.session_state.repair_path = str(out)
                    st.session_state.repair_results = recheck.results
                    st.session_state.repair_facts = {"length": made.duration_seconds, "sound": bool(made.has_audio),
                                                     "size": f"{made.width}×{made.height}", "skipped": skipped}
                    try:
                        asset_id = persist_asset("RECOVERY", out, out.name, out.stat().st_size)
                        if asset_id and beta_user:
                            job = beta_store.start_job(beta_user["id"], st.session_state.campaign_id, st.session_state.get("current_revision_id"),
                                                       mode=REPAIR_MODE, payload={**run_payload([out]), "repair_asset_id": asset_id})
                            beta_store.update_job(job, "COMPLETE", 1.0, "Fixed reel checked", [x.model_dump(mode="json") for x in recheck.results])
                            st.session_state.repair_job_id = job
                    except Exception:
                        pass  # the local file is still available to download
                    bar.progress(1.0, text="Your fixed reel is ready.")
                except (AlreadyRunning, StillBusy) as e:
                    st.warning(GUARD_MESSAGES[type(e)])
                except Exception as e:
                    st.error(f"We couldn't create the fixed reel: {e}")

    if st.session_state.get("repair_path") and Path(st.session_state.repair_path).exists():
        st.markdown("### Final check before you post")
        fixed = Path(st.session_state.repair_path)
        left, right = st.columns([1, 1])
        left.video(str(fixed))
        facts = st.session_state.get("repair_facts")
        if facts:
            left.caption(f"{facts['length']:.1f} s · {facts['size']} · {'with sound' if facts['sound'] else 'no sound'}")
        again = st.session_state.get("repair_results", [])
        req_by_id = {r.id: r for r in st.session_state.get("requirements", [])}
        pairs = [(r, req_by_id[r.requirement_id]) for r in again if r.requirement_id in req_by_id and req_by_id[r.requirement_id].approved]
        done = [p for p in pairs if p[0].status == Status.PASS]
        remaining = [p for p in pairs if p[0].status != Status.PASS]
        with right:
            if pairs and not remaining:
                st.markdown('<div class="summary ok">✓ Ready to post<small>Every brand item was confirmed in your fixed reel.</small></div>', unsafe_allow_html=True)
            else:
                st.markdown(f'<div class="summary warn">{len(done)} of {len(pairs)} confirmed<small>'
                            f'{len(remaining)} still need{"s" if len(remaining) == 1 else ""} your attention before posting.</small></div>', unsafe_allow_html=True)
            for r, q in remaining:
                icon, tone, line = describe(r, q)
                if r.finding == Finding.NOT_DETECTED and not candidates_for(r):
                    line = "Still not found in your fixed reel"
                st.markdown(f'<div class="card"><div class="row {tone}"><div class="icon">{icon}</div><div><div class="title">{friendly_title(q)}</div>'
                            f'<div class="line">{line}</div></div></div></div>', unsafe_allow_html=True)
                if r.finding == Finding.LIKELY and st.button("Yes, it's there", key=f"yes_fixed_{q.id}"):
                    confirm_in_reel(r, st.session_state.get("repair_job_id"), again, "Fixed reel checked")
                    st.rerun()
                if r.finding == Finding.AMBIGUOUS and q.type not in TECHNICAL:
                    watch_moment(st, fixed, r)
                    yes, no = st.columns(2)
                    if yes.button("Yes, it's there", key=f"yes_fixed_{q.id}"):
                        confirm_in_reel(r, st.session_state.get("repair_job_id"), again, "Fixed reel checked")
                        st.rerun()
                    if no.button("No, find recovery footage", key=f"no_fixed_{q.id}"):
                        original = next((x for x in st.session_state.get("results", []) if x.requirement_id == q.id), None)
                        if original is not None:
                            not_in_reel(original, st.session_state.get("check_job_id"), st.session_state.get("results"))
                        go(STEPS[3])
            st.download_button("Download fixed reel", fixed.read_bytes(), fixed.name, "video/mp4", type="primary")
            st.caption("Your original reel and raw clips are not changed.")

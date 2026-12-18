from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Annotated

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, ImageFilter
from rembg import new_session, remove
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.staticfiles import StaticFiles

BASE_DIR = Path(__file__).resolve().parent
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_VIDEO_SECONDS = 45
ALLOWED_MODELS = {"u2net", "birefnet-general"}
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
VIDEO_TYPES = {"video/mp4", "video/quicktime", "video/webm", "video/x-matroska"}

app = FastAPI(title="CYBER BG AI", version="2.0.0")


@lru_cache(maxsize=2)
def get_session(model_name: str):
    if model_name not in ALLOWED_MODELS:
        raise ValueError("Unsupported model")
    return new_session(model_name)


async def read_upload(upload: UploadFile, allowed_types: set[str]) -> bytes:
    if upload.content_type not in allowed_types:
        raise HTTPException(415, "Unsupported file type.")
    data = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File exceeds the 100 MB upload limit.")
    if not data:
        raise HTTPException(400, "The uploaded file is empty.")
    return data


def refine_alpha(result: bytes, brush_data: bytes | None, feather: float, edge_contrast: float) -> bytes:
    """Apply user foreground/background strokes and non-destructive alpha edge controls."""
    from io import BytesIO

    image = Image.open(BytesIO(result)).convert("RGBA")
    rgba = np.array(image)
    alpha = rgba[:, :, 3].astype(np.uint8)

    if brush_data:
        brush = Image.open(BytesIO(brush_data)).convert("RGB").resize(image.size, Image.Resampling.NEAREST)
        marks = np.array(brush)
        # Green brush = keep foreground; red brush = remove background.
        foreground = (marks[:, :, 1] > 100) & (marks[:, :, 1] > marks[:, :, 0] * 1.25) & (marks[:, :, 1] > marks[:, :, 2] * 1.15)
        background = (marks[:, :, 0] > 100) & (marks[:, :, 0] > marks[:, :, 1] * 1.25) & (marks[:, :, 0] > marks[:, :, 2] * 1.15)
        alpha[foreground] = 255
        alpha[background] = 0

    # Feather softens the matte. Edge contrast increases separation around semi-transparent pixels.
    feather = float(np.clip(feather, 0, 8))
    edge_contrast = float(np.clip(edge_contrast, 0.5, 2.5))
    alpha_img = Image.fromarray(alpha, mode="L")
    if feather > 0:
        alpha_img = alpha_img.filter(ImageFilter.GaussianBlur(radius=feather))
    alpha = np.asarray(alpha_img).astype(np.float32)
    alpha = np.clip((alpha - 127.5) * edge_contrast + 127.5, 0, 255).astype(np.uint8)

    # Reapply hard brush labels after feather/contrast so user corrections remain authoritative.
    if brush_data:
        alpha[foreground] = 255
        alpha[background] = 0
    rgba[:, :, 3] = alpha
    output = BytesIO()
    Image.fromarray(rgba, mode="RGBA").save(output, format="PNG", optimize=True)
    return output.getvalue()


def remove_image_bytes(data: bytes, model_name: str, brush_data: bytes | None,
                       feather: float, edge_contrast: float) -> bytes:
    session = get_session(model_name)
    result = remove(data, session=session, alpha_matting=True,
                    alpha_matting_foreground_threshold=240,
                    alpha_matting_background_threshold=10,
                    alpha_matting_erode_size=10)
    return refine_alpha(result, brush_data, feather, edge_contrast)


@app.get("/api/health")
async def health():
    return {"status": "ok", "service": "CYBER BG AI", "version": "2.0.0",
            "features": ["brush-hints", "alpha-refinement", "optical-flow-temporal-stabilization"]}


@app.post("/api/remove-image")
async def remove_image(
    file: Annotated[UploadFile, File(...)],
    model: Annotated[str, Form()] = "u2net",
    brush_mask: Annotated[UploadFile | None, File()] = None,
    feather: Annotated[float, Form()] = 0.8,
    edge_contrast: Annotated[float, Form()] = 1.15,
):
    data = await read_upload(file, IMAGE_TYPES)
    brush_data = await brush_mask.read(MAX_UPLOAD_BYTES) if brush_mask else None
    if model not in ALLOWED_MODELS:
        raise HTTPException(400, "Unknown AI model.")
    try:
        result = await run_in_threadpool(remove_image_bytes, data, model, brush_data, feather, edge_contrast)
    except Exception as exc:
        raise HTTPException(500, f"Image processing failed: {str(exc)[:300]}") from exc

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
    tmp.write(result)
    tmp.close()
    return FileResponse(tmp.name, media_type="image/png", filename="cyber-bg-ai-cutout.png",
                        background=BackgroundTask(Path(tmp.name).unlink, missing_ok=True))


def run_checked(command: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, check=True, capture_output=True, text=True, timeout=300)
    except FileNotFoundError as exc:
        raise RuntimeError("FFmpeg and FFprobe must be installed and available on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Video processing timed out.") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError((exc.stderr or "FFmpeg failed")[-1200:]) from exc


def probe_video(path: Path) -> tuple[float, float]:
    result = run_checked(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration:stream=avg_frame_rate", "-select_streams", "v:0",
                          "-of", "json", str(path)])
    info = json.loads(result.stdout)
    duration = float(info.get("format", {}).get("duration", 0))
    streams = info.get("streams", [])
    fps_text = streams[0].get("avg_frame_rate", "30/1") if streams else "30/1"
    try:
        fps = float(Fraction(fps_text))
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    if duration <= 0 or duration > MAX_VIDEO_SECONDS:
        raise ValueError(f"Video must be between 1 second and {MAX_VIDEO_SECONDS} seconds.")
    return duration, min(max(fps, 1.0), 60.0)


def temporal_stabilize(current_alpha: np.ndarray, previous_alpha: np.ndarray | None,
                       previous_gray: np.ndarray | None, current_gray: np.ndarray,
                       strength: float) -> np.ndarray:
    """Warp prior alpha with dense optical flow, then blend to reduce frame-to-frame flicker."""
    if previous_gray is None or previous_alpha is None or strength <= 0:
        return current_alpha
    h, w = current_gray.shape
    flow = cv2.calcOpticalFlowFarneback(previous_gray, current_gray, None,
                                        pyr_scale=0.5, levels=3, winsize=19,
                                        iterations=3, poly_n=5, poly_sigma=1.1, flags=0)
    grid_x, grid_y = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    map_x = grid_x - flow[:, :, 0]
    map_y = grid_y - flow[:, :, 1]
    # Previous alpha is carried between frames using estimated pixel motion.
    warped = cv2.remap(previous_alpha, map_x, map_y, cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    amount = float(np.clip(strength, 0, 0.85))
    return cv2.addWeighted(current_alpha, 1.0 - amount, warped, amount, 0)


def process_video(input_bytes: bytes, model_name: str, feather: float,
                  edge_contrast: float, temporal_strength: float) -> Path:
    session = get_session(model_name)
    work = Path(tempfile.mkdtemp(prefix="cyber_bg_"))
    input_path = work / "input_video"
    frames_in, frames_out = work / "input_frames", work / "output_frames"
    frames_in.mkdir()
    frames_out.mkdir()
    input_path.write_bytes(input_bytes)
    try:
        _, fps = probe_video(input_path)
        run_checked(["ffmpeg", "-y", "-i", str(input_path), "-map", "0:v:0",
                     "-fps_mode", "passthrough", str(frames_in / "%08d.png")])
        frame_paths = sorted(frames_in.glob("*.png"))
        if not frame_paths:
            raise RuntimeError("No video frames could be decoded.")

        previous_gray = None
        previous_alpha = None
        for index, frame_path in enumerate(frame_paths, start=1):
            with Image.open(frame_path) as frame:
                rgb = frame.convert("RGB")
                rgb_array = np.asarray(rgb)
                gray = cv2.cvtColor(rgb_array, cv2.COLOR_RGB2GRAY)
                raw_result = remove(rgb, session=session)
                rgba = np.array(raw_result.convert("RGBA"))
            alpha = rgba[:, :, 3]
            alpha = temporal_stabilize(alpha, previous_alpha, previous_gray, gray, temporal_strength)
            alpha_img = Image.fromarray(alpha.astype(np.uint8), mode="L")
            if feather > 0:
                alpha_img = alpha_img.filter(ImageFilter.GaussianBlur(radius=float(np.clip(feather, 0, 8))))
            alpha_arr = np.asarray(alpha_img).astype(np.float32)
            alpha_arr = np.clip((alpha_arr - 127.5) * float(np.clip(edge_contrast, .5, 2.5)) + 127.5, 0, 255)
            rgba[:, :, 3] = alpha_arr.astype(np.uint8)
            Image.fromarray(rgba, mode="RGBA").save(frames_out / f"{index:08d}.png")
            previous_gray = gray
            previous_alpha = alpha

        output_path = work / "background-removed.webm"
        run_checked(["ffmpeg", "-y", "-framerate", f"{fps:.6f}",
                     "-i", str(frames_out / "%08d.png"), "-i", str(input_path),
                     "-map", "0:v:0", "-map", "1:a?", "-c:v", "libvpx-vp9",
                     "-pix_fmt", "yuva420p", "-auto-alt-ref", "0", "-crf", "30",
                     "-b:v", "0", "-c:a", "libopus", "-shortest", str(output_path)])
        return output_path
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


@app.post("/api/remove-video")
async def remove_video(
    file: Annotated[UploadFile, File(...)],
    model: Annotated[str, Form()] = "u2net",
    feather: Annotated[float, Form()] = 0.8,
    edge_contrast: Annotated[float, Form()] = 1.15,
    temporal_strength: Annotated[float, Form()] = 0.35,
):
    data = await read_upload(file, VIDEO_TYPES)
    if model not in ALLOWED_MODELS:
        raise HTTPException(400, "Unknown AI model.")
    try:
        output_path = await run_in_threadpool(process_video, data, model, feather,
                                              edge_contrast, temporal_strength)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, f"Video processing failed: {str(exc)[:500]}") from exc
    return FileResponse(output_path, media_type="video/webm",
                        filename="cyber-bg-ai-transparent.webm",
                        background=BackgroundTask(shutil.rmtree, output_path.parent, ignore_errors=True))


# Mount the frontend after API routes so /api/* endpoints are not shadowed by the static mount.
app.mount("/", StaticFiles(directory=BASE_DIR / "static", html=True), name="static")

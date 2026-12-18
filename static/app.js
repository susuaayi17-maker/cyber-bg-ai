const $ = (id) => document.getElementById(id);
const state = { tab: "image", file: null, resultUrl: null, busy: false, brush: "foreground", drawing: false, sourceImage: null };
const input = $("file-input"), dropzone = $("dropzone");
const sourceCanvas = $("source-canvas"), paintCanvas = $("paint-canvas");
const sourceCtx = sourceCanvas.getContext("2d"), paintCtx = paintCanvas.getContext("2d");

function setTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".nav-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  const video = tab === "video";
  $("mode-kicker").textContent = video ? "VIDEO WORKFLOW" : "IMAGE WORKFLOW";
  $("mode-title").textContent = video ? "Video background remover" : "Image background remover";
  $("mode-description").textContent = video ? "Create a transparent WebM with optical-flow alpha stabilization." : "Upload a photo, guide the AI with brush strokes and refine the alpha edges.";
  input.accept = video ? "video/mp4,video/quicktime,video/webm,video/x-matroska" : "image/png,image/jpeg,image/webp";
  $("file-rules").innerHTML = video ? "MP4, MOV or WEBM <span>•</span> Max 100 MB · 45 seconds" : "PNG, JPG or WEBP <span>•</span> Max 100 MB";
  $("output-note").textContent = video ? "Transparent WebM · VP9 alpha" : "Transparent PNG · full resolution";
  $("output-tag").textContent = video ? "WEBM / ALPHA" : "PNG / ALPHA";
  $("brush-editor").classList.toggle("hidden", video || !state.file);
  document.querySelectorAll(".video-only").forEach(el => el.classList.toggle("hidden", !video));
  clearFile();
}
document.querySelectorAll(".nav-btn").forEach(b => b.addEventListener("click", () => setTab(b.dataset.tab)));
$("browse").addEventListener("click", e => { e.stopPropagation(); input.click(); });
dropzone.addEventListener("click", () => input.click());
dropzone.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") input.click(); });
input.addEventListener("change", () => { if (input.files[0]) selectFile(input.files[0]); });
["dragenter","dragover"].forEach(name => dropzone.addEventListener(name, e => { e.preventDefault(); dropzone.classList.add("dragover"); }));
["dragleave","drop"].forEach(name => dropzone.addEventListener(name, e => { e.preventDefault(); dropzone.classList.remove("dragover"); }));
dropzone.addEventListener("drop", e => { const f = e.dataTransfer.files[0]; if (f) selectFile(f); });
$("clear-file").addEventListener("click", clearFile);
$("process").addEventListener("click", processFile);

function selectFile(file) {
  const valid = state.tab === "image" ? file.type.startsWith("image/") : file.type.startsWith("video/");
  if (!valid) return showError("That file does not match the selected workflow.");
  if (file.size > 100 * 1024 * 1024) return showError("File is larger than 100 MB.");
  state.file = file;
  $("file-row").classList.remove("hidden");
  $("file-name").textContent = file.name;
  $("file-size").textContent = (file.size / 1048576).toFixed(2) + " MB";
  $("file-icon").textContent = state.tab === "image" ? "IMG" : "VID";
  dropzone.classList.add("hidden");
  $("process").disabled = false;
  $("brush-editor").classList.toggle("hidden", state.tab !== "image");
  hideResult(); hideError();
  if (state.tab === "image") loadImageToCanvas(file);
}
function clearFile() {
  state.file = null; input.value = "";
  $("file-row").classList.add("hidden"); dropzone.classList.remove("hidden");
  $("process").disabled = true; $("brush-editor").classList.add("hidden");
  hideResult(); hideError(); hideProgress();
  paintCtx.clearRect(0, 0, paintCanvas.width, paintCanvas.height);
  state.sourceImage = null;
}
function loadImageToCanvas(file) {
  const url = URL.createObjectURL(file), img = new Image();
  img.onload = () => {
    state.sourceImage = img;
    const maxSide = 1800, scale = Math.min(1, maxSide / Math.max(img.naturalWidth, img.naturalHeight));
    const w = Math.round(img.naturalWidth * scale), h = Math.round(img.naturalHeight * scale);
    sourceCanvas.width = paintCanvas.width = w; sourceCanvas.height = paintCanvas.height = h;
    sourceCtx.clearRect(0,0,w,h); sourceCtx.drawImage(img,0,0,w,h);
    paintCtx.clearRect(0,0,w,h);
    URL.revokeObjectURL(url);
  };
  img.onerror = () => { URL.revokeObjectURL(url); showError("Could not read this image."); };
  img.src = url;
}
function showError(message) { $("error-box").textContent = message; $("error-box").classList.remove("hidden"); }
function hideError() { $("error-box").classList.add("hidden"); }
function hideResult() {
  $("result").classList.add("hidden");
  if (state.resultUrl) URL.revokeObjectURL(state.resultUrl);
  state.resultUrl = null;
}
function hideProgress() { $("progress-wrap").classList.add("hidden"); }
function setProgress(title, hint, percent) {
  $("progress-wrap").classList.remove("hidden");
  $("progress-title").textContent = title; $("progress-hint").textContent = hint;
  $("progress-percent").textContent = percent ? percent + "%" : "Working";
  $("progress-bar").style.width = (percent || 12) + "%";
}

// Brush canvas: green strokes are foreground hints, red strokes are background hints.
function canvasPoint(e) {
  const rect = paintCanvas.getBoundingClientRect();
  return { x: (e.clientX - rect.left) * paintCanvas.width / rect.width,
           y: (e.clientY - rect.top) * paintCanvas.height / rect.height };
}
function paintAt(e) {
  const p = canvasPoint(e), size = Number($("brush-size").value) * paintCanvas.width / Math.max(1, paintCanvas.clientWidth);
  paintCtx.lineCap = "round"; paintCtx.lineJoin = "round"; paintCtx.lineWidth = size;
  paintCtx.strokeStyle = state.brush === "foreground" ? "rgb(0,255,0)" : "rgb(255,0,0)";
  if (!state.lastPoint) { paintCtx.beginPath(); paintCtx.arc(p.x,p.y,size/2,0,Math.PI*2); paintCtx.fillStyle = paintCtx.strokeStyle; paintCtx.fill(); }
  else { paintCtx.beginPath(); paintCtx.moveTo(state.lastPoint.x,state.lastPoint.y); paintCtx.lineTo(p.x,p.y); paintCtx.stroke(); }
  state.lastPoint = p;
}
paintCanvas.addEventListener("pointerdown", e => { if (!state.file || state.tab !== "image") return; state.drawing = true; state.lastPoint = null; paintCanvas.setPointerCapture(e.pointerId); paintAt(e); });
paintCanvas.addEventListener("pointermove", e => { if (state.drawing) paintAt(e); });
["pointerup","pointercancel","lostpointercapture"].forEach(ev => paintCanvas.addEventListener(ev, () => { state.drawing = false; state.lastPoint = null; }));
document.querySelectorAll(".brush-mode").forEach(btn => btn.addEventListener("click", () => {
  if (btn.dataset.brush) { state.brush = btn.dataset.brush; document.querySelectorAll(".brush-mode").forEach(b => b.classList.toggle("selected", b === btn)); }
}));
$("clear-brush").addEventListener("click", () => paintCtx.clearRect(0,0,paintCanvas.width,paintCanvas.height));
$("brush-size").addEventListener("input", e => $("brush-size-value").textContent = e.target.value + " px");
$("feather").addEventListener("input", e => $("feather-value").textContent = Number(e.target.value).toFixed(1) + " px");
$("edge-contrast").addEventListener("input", e => $("contrast-value").textContent = Number(e.target.value).toFixed(2) + "×");
$("temporal").addEventListener("input", e => $("temporal-value").textContent = e.target.value + "%");

async function processFile() {
  if (!state.file || state.busy) return;
  state.busy = true; $("process").disabled = true; hideError(); hideResult();
  const isVideo = state.tab === "video", form = new FormData();
  form.append("file", state.file); form.append("model", $("model").value);
  form.append("feather", $("feather").value); form.append("edge_contrast", $("edge-contrast").value);
  if (isVideo) form.append("temporal_strength", String(Number($("temporal").value) / 100));
  else if (paintCanvas.width && paintCanvas.height) {
    const maskBlob = await new Promise(resolve => paintCanvas.toBlob(resolve, "image/png"));
    if (maskBlob) form.append("brush_mask", maskBlob, "brush-hints.png");
  }
  setProgress("Loading AI model…", "The first run may download model weights. Processing time depends on your device.", 12);
  $("process").textContent = "Processing…";
  try {
    setProgress("Removing background…", isVideo ? "Segmenting frames and stabilizing alpha with optical flow." : "AI segmentation plus your brush corrections and edge refinement.", 35);
    const response = await fetch(isVideo ? "/api/remove-video" : "/api/remove-image", { method: "POST", body: form });
    if (!response.ok) { let message = "Processing failed."; try { const data = await response.json(); message = data.detail || message; } catch {} throw new Error(message); }
    setProgress("Preparing download…", "Your result is ready.", 92);
    const blob = await response.blob(); state.resultUrl = URL.createObjectURL(blob);
    const preview = $("preview"); preview.replaceChildren();
    const media = document.createElement(isVideo ? "video" : "img"); media.src = state.resultUrl;
    if (isVideo) { media.controls = true; media.loop = true; media.muted = true; }
    else media.alt = "Background removed transparent image";
    preview.appendChild(media);
    $("download").href = state.resultUrl;
    $("download").download = isVideo ? "cyber-bg-ai-transparent.webm" : "cyber-bg-ai-cutout.png";
    $("result-note").textContent = isVideo ? "VP9 WebM alpha. Optical-flow stabilization reduces flicker but is not a dedicated neural video-matting model; check transparency in a compatible editor." : "Transparent pixels are shown over a checkerboard.";
    $("result").classList.remove("hidden"); setProgress("Complete", "Processing finished successfully.", 100);
  } catch (err) { showError(err.message || "Unexpected error."); hideProgress(); }
  finally { state.busy = false; $("process").disabled = !state.file; $("process").innerHTML = '<span>✧</span> Remove background'; }
}

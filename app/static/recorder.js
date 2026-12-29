// Browser recorder: MediaRecorder -> 10-second chunks -> uploaded in order, retried until they land.
(() => {
  const $ = (id) => document.getElementById(id);
  const btnStart = $("btnStart"), btnPause = $("btnPause"), btnStop = $("btnStop");
  const timerEl = $("timer"), statusEl = $("recStatus"), canvas = $("meter");
  let rec, stream, meetingId, startedAt, elapsedBefore = 0, tick, wakeLock;
  let seq = 0, queue = [], uploading = false, stopping = false;

  const participants = () => [...document.querySelectorAll('input[name="p"]')]
    .filter((el) => el.type === "hidden" || el.checked).map((el) => el.value);
  const guests = () => ($("guests") ? $("guests").value.trim() : "");
  const pickMime = () => ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"]
    .find((t) => window.MediaRecorder && MediaRecorder.isTypeSupported(t)) || "";
  const fmt = (ms) => { const s = Math.floor(ms / 1000), h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
    return (h ? h + ":" : "") + String(m).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0"); };
  const elapsed = () => elapsedBefore + (startedAt ? Date.now() - startedAt : 0);
  const setStatus = (t) => { statusEl.textContent = t; };

  async function pump() {
    if (uploading) return;
    uploading = true;
    while (queue.length) {
      const { n, blob } = queue[0];
      try {
        const r = await fetch(`/api/meetings/${meetingId}/chunk?seq=${n}`, { method: "POST", body: blob });
        if (r.status === 409) {
          const j = await r.json().catch(() => ({}));
          if (j.expected !== undefined && j.expected > n) { queue.shift(); continue; }
          throw new Error("order");
        }
        if (!r.ok) throw new Error(r.status);
        queue.shift();
        if (!stopping) setStatus(queue.length ? `업로드 대기 ${queue.length}개` : "● 녹음 중 · 서버에 저장되고 있어요");
      } catch (e) {
        setStatus(`⚠️ 네트워크 끊김 · 업로드 대기 ${queue.length}개 (녹음은 계속돼요, 자동 재시도)`);
        await new Promise((res) => setTimeout(res, 3000));
      }
    }
    uploading = false;
  }

  function drawMeter(analyser) {
    const ctx = canvas.getContext("2d"), data = new Uint8Array(analyser.fftSize);
    const bars = 60, w = canvas.width / bars, hist = new Array(bars).fill(0);
    const color = getComputedStyle(document.documentElement).getPropertyValue("--accent") || "#e5484d";
    (function frame() {
      if (!stream) return;
      analyser.getByteTimeDomainData(data);
      let peak = 0; for (const v of data) peak = Math.max(peak, Math.abs(v - 128) / 128);
      hist.push(rec && rec.state === "recording" ? peak : 0); hist.shift();
      ctx.clearRect(0, 0, canvas.width, canvas.height); ctx.fillStyle = color;
      hist.forEach((p, i) => { const h = Math.max(2, Math.min(1, p * 2.2) * canvas.height);
        ctx.fillRect(i * w + 2, (canvas.height - h) / 2, w - 4, h); });
      requestAnimationFrame(frame);
    })();
  }

  btnStart.onclick = async () => {
    const ps = participants();
    if (!ps.length && !guests()) { alert("참석자를 한 명 이상 고르거나 입력해 주세요."); return; }
    if (!window.MediaRecorder) { alert("이 브라우저는 녹음을 지원하지 않아요. 최신 Chrome/Safari를 써 주세요."); return; }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (e) { setStatus("마이크를 쓸 수 없어요: " + e.message); return; }
    const mime = pickMime();
    const fd = new FormData();
    fd.append("participants", ps.join(",")); fd.append("guests", guests()); fd.append("memo", $("memo").value); fd.append("mime", mime || "audio/webm");
    const r = await fetch("/api/meetings", { method: "POST", body: fd });
    if (!r.ok) { setStatus("미팅을 만들지 못했어요: " + (await r.text())); stream.getTracks().forEach((t) => t.stop()); stream = null; return; }
    meetingId = (await r.json()).id;

    rec = new MediaRecorder(stream, { ...(mime ? { mimeType: mime } : {}), audioBitsPerSecond: 32000 });
    rec.ondataavailable = (e) => { if (e.data && e.data.size) { queue.push({ n: seq++, blob: e.data }); pump(); } };
    rec.start(10000);
    const ac = new (window.AudioContext || window.webkitAudioContext)();
    const an = ac.createAnalyser(); an.fftSize = 1024; ac.createMediaStreamSource(stream).connect(an); drawMeter(an);

    startedAt = Date.now(); tick = setInterval(() => { timerEl.textContent = fmt(elapsed()); }, 500);
    try { wakeLock = await navigator.wakeLock?.request("screen"); } catch (_) {}
    document.getElementById("setup").classList.add("locked");
    document.querySelectorAll("#setup input").forEach((el) => (el.disabled = true));
    document.querySelector(".upload").hidden = true;
    btnStart.hidden = true; btnPause.hidden = false; btnStop.hidden = false;
    document.body.classList.add("is-recording");
    setStatus("● 녹음 중 · 서버에 저장되고 있어요");
  };

  btnPause.onclick = () => {
    if (rec.state === "recording") { rec.pause(); elapsedBefore = elapsed(); startedAt = null; btnPause.textContent = "이어서 녹음"; setStatus("일시정지됨"); document.body.classList.remove("is-recording"); }
    else { rec.resume(); startedAt = Date.now(); btnPause.textContent = "일시정지"; setStatus("● 녹음 중"); document.body.classList.add("is-recording"); }
  };

  btnStop.onclick = async () => {
    if (!confirm("녹음을 끝내고 정리를 시작할까요?")) return;
    stopping = true; btnStop.disabled = btnPause.disabled = true;
    await new Promise((res) => { rec.addEventListener("stop", res, { once: true }); rec.stop(); });
    clearInterval(tick); stream.getTracks().forEach((t) => t.stop()); stream = null;
    try { await wakeLock?.release(); } catch (_) {}
    document.body.classList.remove("is-recording");
    setStatus("남은 녹음 올리는 중…");
    await pump();
    while (queue.length) { await new Promise((res) => setTimeout(res, 1000)); await pump(); }
    const r = await fetch(`/api/meetings/${meetingId}/finish`, { method: "POST" });
    location.href = (await r.json()).url;
  };

  window.addEventListener("beforeunload", (e) => {
    if (rec && rec.state !== "inactive" || queue.length) { e.preventDefault(); e.returnValue = ""; }
  });

  $("uploadForm").onsubmit = async (e) => {
    e.preventDefault();
    const ps = participants(), f = $("file").files[0];
    if (!ps.length && !guests()) { alert("참석자를 한 명 이상 고르거나 입력해 주세요."); return; }
    const fd = new FormData();
    fd.append("file", f); fd.append("participants", ps.join(",")); fd.append("guests", guests()); fd.append("memo", $("memo").value);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/meetings/upload");
    xhr.upload.onprogress = (ev) => { $("upStatus").textContent = `업로드 ${Math.round((ev.loaded / ev.total) * 100)}%`; };
    xhr.onload = () => { if (xhr.status === 200) location.href = JSON.parse(xhr.responseText).url; else $("upStatus").textContent = "실패: " + xhr.responseText; };
    xhr.send(fd);
  };
})();

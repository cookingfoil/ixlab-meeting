// To-do checkboxes
async function toggleTodo(id, box) {
  const li = box.closest(".todo");
  li.classList.toggle("done", box.checked);
  const r = await fetch(`/todos/${id}/toggle`, { method: "POST" });
  if (!r.ok) { box.checked = !box.checked; li.classList.toggle("done", box.checked); alert("저장하지 못했어요."); }
}

// Meeting page: poll processing status, click transcript timestamps to seek, find in transcript
(() => {
  const prog = document.getElementById("progress");
  if (prog && !["error", "recording", "done"].includes(prog.dataset.status)) {
    const id = prog.dataset.id;
    const poll = async () => {
      const r = await fetch(`/api/meetings/${id}/status`);
      if (!r.ok) return setTimeout(poll, 8000);
      const j = await r.json();
      if (j.status === "done" || j.status === "error") return location.reload();
      document.getElementById("progLabel").textContent = j.label + "…";
      if (j.ahead > 0) document.getElementById("progSub").textContent = `앞에 ${j.ahead}개 미팅을 처리하고 있어요. 이 페이지를 닫아도 계속 처리돼요.`;
      setTimeout(poll, 5000);
    };
    setTimeout(poll, 3000);
  }

  const player = document.getElementById("player"), body = document.getElementById("txBody");
  if (body) {
    body.addEventListener("click", (e) => {
      const p = e.target.closest("p[data-t]");
      if (!p || !player) return;
      player.currentTime = +p.dataset.t; player.play();
    });
    if (player) {
      const lines = [...body.querySelectorAll("p[data-t]")];
      player.addEventListener("timeupdate", () => {
        const t = player.currentTime; let cur = null;
        for (const l of lines) { if (+l.dataset.t <= t) cur = l; else break; }
        lines.forEach((l) => l.classList.toggle("now", l === cur));
      });
    }
    const find = document.getElementById("txFind");
    find?.addEventListener("input", () => {
      const q = find.value.trim();
      let first = null;
      body.querySelectorAll("p").forEach((p) => {
        const hit = q && p.textContent.includes(q);
        p.classList.toggle("hit", hit); p.classList.toggle("dim", !!q && !hit);
        if (hit && !first) first = p;
      });
      first?.scrollIntoView({ block: "center" });
    });
  }

  // close ⋯ menu on outside click
  document.addEventListener("click", (e) => {
    document.querySelectorAll("details.menu[open]").forEach((d) => { if (!d.contains(e.target)) d.open = false; });
  });
})();

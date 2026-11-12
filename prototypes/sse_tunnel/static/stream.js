// fetch-stream SSE client (contracts/M0.md section 10). Token comes from the URL fragment only. Logic lives in state.js.
const { newState, applyEvent, readStream } = window.SseState;
const token = new URLSearchParams(location.hash.slice(1)).get("t") || "";
history.replaceState(null, "", location.pathname); // keep the token out of the address bar / history
const st = newState();
const STALL_MS = 30000; // 2x the server's 15 s heartbeat
const $ = (id) => document.getElementById(id);
const client = () => (/iPhone|iPad/.test(navigator.userAgent) ? "ios" : /Android/.test(navigator.userAgent) ? "android" : "desktop");

function show(msg) {
  $("stats").textContent = `received=${st.received} gaps=${st.gaps} max_gap_s=${st.maxGap.toFixed(1)} reconnects=${st.reconnects} ` +
    `resets=${st.resets} report_fail=${st.reportFail} ${msg || ""}`;
}

async function run() {
  let backoff = 1;
  for (;;) {
    const ac = new AbortController();
    try {
      const headers = { Authorization: "Bearer " + token };
      if (st.lastId) headers["Last-Event-ID"] = st.lastId;
      const r = await fetch("/stream", { headers, signal: ac.signal });
      if (r.status === 401) { show("unauthorized"); return; } // terminal: retrying cannot fix a wrong token
      if (!r.ok) throw new Error("HTTP " + r.status);
      backoff = 1;
      const rd = r.body.pipeThrough(new TextDecoderStream()).getReader();
      await readStream(rd, st, (ev) => { applyEvent(st, ev, Date.now()); show(); }, STALL_MS, () => ac.abort());
      show("stream ended");
    } catch (e) { show("error: " + e.message); }
    st.reconnects++;
    show("reconnecting");
    await new Promise((res) => setTimeout(res, backoff * 1000));
    backoff = Math.min(backoff * 2, 8);
  }
}

function post() {
  fetch("/report", {
    method: "POST", keepalive: true,
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: JSON.stringify({ client: client(), duration_s: (Date.now() - st.t0) / 1000, received: st.received, gaps: st.gaps,
      max_gap_s: st.maxGap, reconnects: st.reconnects, visibility_changes: st.vis }),
  }).then((r) => { if (!r.ok) throw new Error("HTTP " + r.status); })
    .catch((e) => { st.reportFail++; show("report failed: " + e.message); });
}

document.addEventListener("visibilitychange", () => { st.vis++; post(); });
setInterval(post, 60000);
run();

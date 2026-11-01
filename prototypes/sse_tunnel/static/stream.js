// fetch-stream SSE client (contracts/M0.md section 10). Token comes from the URL fragment only.
const token = new URLSearchParams(location.hash.slice(1)).get("t") || "";
history.replaceState(null, "", location.pathname); // keep the token out of the address bar / history
const st = { received: 0, gaps: 0, maxGap: 0, reconnects: 0, vis: 0, lastId: "", lastAt: 0, t0: Date.now() };
const $ = (id) => document.getElementById(id);
const client = () => (/iPhone|iPad/.test(navigator.userAgent) ? "ios" : /Android/.test(navigator.userAgent) ? "android" : "desktop");

function show(msg) {
  $("stats").textContent = `received=${st.received} gaps=${st.gaps} max_gap_s=${st.maxGap.toFixed(1)} reconnects=${st.reconnects} ${msg || ""}`;
}

function onEvent(ev) {
  if (ev.event === "reset") { st.lastId = ""; return; }
  if (ev.event !== "tick") return;
  const n = JSON.parse(ev.data).n, now = Date.now();
  if (st.lastId && n !== Number(st.lastId) + 1) st.gaps++;
  if (st.lastAt) st.maxGap = Math.max(st.maxGap, (now - st.lastAt) / 1000);
  st.lastId = String(n); st.lastAt = now; st.received++;
  show();
}

async function run() {
  let backoff = 1;
  for (;;) {
    try {
      const headers = { Authorization: "Bearer " + token };
      if (st.lastId) headers["Last-Event-ID"] = st.lastId;
      const r = await fetch("/stream", { headers });
      if (!r.ok) throw new Error("HTTP " + r.status);
      backoff = 1;
      const rd = r.body.pipeThrough(new TextDecoderStream()).getReader();
      let buf = "";
      for (;;) {
        const { value, done } = await rd.read();
        if (done) break;
        buf += value;
        let i;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          const ev = { event: "message", data: "" };
          for (const l of buf.slice(0, i).split("\n")) {
            if (l.startsWith("event: ")) ev.event = l.slice(7);
            else if (l.startsWith("data: ")) ev.data += l.slice(6);
          }
          buf = buf.slice(i + 2);
          onEvent(ev);
        }
      }
    } catch (e) { show("error: " + e.message); }
    st.reconnects++;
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
  }).catch(() => {});
}

document.addEventListener("visibilitychange", () => { st.vis++; post(); });
setInterval(post, 60000);
run();

// Pure client logic (no DOM) so node can test it: counters, SSE block parsing, stall watchdog.
(function (g) {
  const newState = () => ({ received: 0, gaps: 0, maxGap: 0, reconnects: 0, vis: 0, resets: 0, reportFail: 0,
                            lastId: "", lastAt: 0, t0: Date.now() });

  function applyEvent(st, ev, now) {
    if (ev.event === "reset") { // ticks were lost across a server restart or an outage beyond the replay window
      st.gaps++; st.resets++; st.lastId = ""; return;
    }
    if (ev.event !== "tick") return;
    const n = JSON.parse(ev.data).n;
    if (st.lastId && n !== Number(st.lastId) + 1) st.gaps++;
    if (st.lastAt) st.maxGap = Math.max(st.maxGap, (now - st.lastAt) / 1000);
    st.lastId = String(n); st.lastAt = now; st.received++;
  }

  // Parse complete "\n\n"-terminated blocks out of buf; returns [events, rest]. Comment blocks (": hb") yield event "comment".
  function parseBlocks(buf) {
    const evs = [];
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const ev = { event: "message", data: "" };
      for (const l of buf.slice(0, i).split("\n")) {
        if (l.startsWith(":")) ev.event = "comment";
        else if (l.startsWith("event: ")) ev.event = l.slice(7);
        else if (l.startsWith("data: ")) ev.data += l.slice(6);
      }
      buf = buf.slice(i + 2);
      evs.push(ev);
    }
    return [evs, buf];
  }

  // Read until the stream ends. Any chunk (heartbeats included) resets the inactivity timer; on expiry call abort()
  // and throw "stalled" so the caller counts a reconnect.
  async function readStream(rd, st, onEv, stallMs, abort) {
    let buf = "";
    for (;;) {
      let timer;
      const stall = new Promise((_, rej) => { timer = setTimeout(() => { abort(); rej(new Error("stalled")); }, stallMs); });
      let r;
      try { r = await Promise.race([rd.read(), stall]); } finally { clearTimeout(timer); }
      if (r.done) return;
      let evs;
      [evs, buf] = parseBlocks(buf + r.value);
      for (const ev of evs) onEv(ev);
    }
  }

  g.SseState = { newState, applyEvent, parseBlocks, readStream };
  if (typeof module !== "undefined") module.exports = g.SseState;
})(typeof window !== "undefined" ? window : globalThis);

// The connection to the server: WebSocket, with polling when it fails three
// times in a row (and, while polling, a new WebSocket try every 15 s and as
// soon as the server answers again). Tracks the per-channel sequence (cseq)
// and asks for a channel's snapshot again when a message is missing. A new
// server process (another epoch) starts every sequence again.
const RETRY_MS = [500, 1000, 2000, 4000, 8000];
const WS_PROBE_MS = 15000;

export class Net {
  constructor(onMessage, onStatus) {
    this.onMessage = onMessage;
    this.onStatus = onStatus;
    this.channels = new Set(["state"]);
    this.cseq = {};
    this.ws = null;
    this.failures = 0;
    this.forcedPoll = new URLSearchParams(location.search).get("transport") === "poll";
    this.mode = this.forcedPoll ? "poll" : "ws";
    this.since = 0;
    this.epoch = null;
    this.pollGen = 0;
    this.probeTimer = null;
    this.cid = Math.random().toString(36).slice(2);
    this.lastHeard = Date.now();
    this.token = null;
    try { this.token = sessionStorage.getItem("cec-token"); } catch (e) { this.token = null; }
    document.addEventListener("visibilitychange", () => this.visibilityChanged());
    setInterval(() => this.heartbeat(), 10000);
    setInterval(() => this.watchdog(), 1000);
  }

  start() {
    if (this.mode === "poll") this.startPolling();
    else this.connect();
  }

  status(text) {
    if (this.onStatus) this.onStatus(text);
  }

  connect() {
    let socket;
    try {
      socket = new WebSocket(`ws://${location.host}/ws`);
    } catch (e) {
      this.failed();
      return;
    }
    this.ws = socket;
    let opened = false;
    socket.onopen = () => {
      opened = true;
      if (this.mode === "poll") {
        // Back from polling: the poll loop stops.
        this.pollGen += 1;
        this.mode = "ws";
      }
      clearTimeout(this.probeTimer);
      this.failures = 0;
      this.lastHeard = Date.now();
      this.status("ws");
      this.cseq = {};
      this.send({ type: "visible", visible: document.visibilityState === "visible" });
      this.send({ type: "sub", channels: [...this.channels], token: this.token });
    };
    socket.onmessage = (event) => {
      this.lastHeard = Date.now();
      let msg;
      try { msg = JSON.parse(event.data); } catch (e) { return; }
      this.receive(msg);
    };
    socket.onclose = () => {
      if (this.ws !== socket) return;
      this.ws = null;
      if (!opened) this.failed();
      else this.retry();
    };
    socket.onerror = () => {};
  }

  failed() {
    this.failures += 1;
    if (this.mode === "poll") { this.probeLater(WS_PROBE_MS); return; }
    if (this.failures >= 3) {
      this.mode = "poll";
      this.startPolling();
      this.probeLater(WS_PROBE_MS);
      return;
    }
    this.retry();
  }

  probeLater(ms) {
    // While polling: try the WebSocket again (not with ?transport=poll).
    if (this.forcedPoll) return;
    clearTimeout(this.probeTimer);
    this.probeTimer = setTimeout(() => {
      if (this.mode === "poll" && !this.ws) this.connect();
    }, ms);
  }

  retry() {
    this.status("down");
    const delay = RETRY_MS[Math.min(this.failures, RETRY_MS.length - 1)];
    setTimeout(() => this.connect(), delay);
  }

  reconnect() {
    if (this.ws) {
      const old = this.ws;
      this.ws = null;
      try { old.close(); } catch (e) { /* ignore */ }
    }
    this.connect();
  }

  receive(msg) {
    if (msg.type === "pong") { this.pongAt = Date.now(); return; }
    if (msg.type === "resync") { this.resubscribe([...this.channels]); return; }
    if (msg.type === "hello" && msg.epoch) this.epoch = msg.epoch;
    if (msg.ch) {
      const last = this.cseq[msg.ch];
      if (msg.snapshot) {
        if (msg.cseq !== undefined) this.cseq[msg.ch] = msg.cseq;
        else delete this.cseq[msg.ch];
      } else if (last !== undefined) {
        if (msg.cseq <= last) return;
        if (msg.cseq > last + 1) {
          delete this.cseq[msg.ch];
          this.resubscribe([msg.ch]);
          return;
        }
        this.cseq[msg.ch] = msg.cseq;
      } else if (this.mode === "poll") {
        this.cseq[msg.ch] = msg.cseq;
      } else {
        return;
      }
      if (msg.seq) this.since = Math.max(this.since, msg.seq);
    }
    this.onMessage(msg);
  }

  send(obj) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(obj));
      return true;
    }
    return false;
  }

  subscribe(channels) {
    const fresh = channels.filter((c) => !this.channels.has(c));
    fresh.forEach((c) => this.channels.add(c));
    if (fresh.length === 0) return;
    if (this.mode === "poll") this.pollSnapshots(fresh);
    else this.send({ type: "sub", channels: fresh, token: this.token });
  }

  unsubscribe(channels) {
    const gone = channels.filter((c) => c !== "state" && this.channels.has(c));
    gone.forEach((c) => { this.channels.delete(c); delete this.cseq[c]; });
    if (gone.length && this.mode !== "poll") this.send({ type: "unsub", channels: gone });
  }

  resubscribe(channels) {
    if (this.mode === "poll") { this.pollSnapshots(channels); return; }
    channels.forEach((c) => delete this.cseq[c]);
    this.send({ type: "sub", channels, token: this.token });
  }

  visibilityChanged() {
    const visible = document.visibilityState === "visible";
    this.send({ type: "visible", visible });
    if (visible && this.mode === "ws") {
      this.pingAt = Date.now();
      this.pongAt = 0;
      this.send({ type: "ping" });
    }
  }

  heartbeat() {
    if (document.visibilityState === "visible") this.send({ type: "visible", visible: true });
  }

  watchdog() {
    if (this.mode !== "ws" || !this.ws) return;
    if (Date.now() - this.lastHeard > 15000) this.reconnect();
    if (this.pingAt && !this.pongAt && Date.now() - this.pingAt > 3000) {
      this.pingAt = 0;
      this.reconnect();
    }
  }

  // -- control and login (WebSocket, or POST when polling) --

  async control(action, value) {
    const body = { type: "control", action, value, token: this.token };
    if (this.mode === "ws" && this.send(body)) return { ok: true };
    return this.post("/api/control", body);
  }

  async login(password) {
    const out = await this.post("/api/login", { password });
    if (out && out.token) {
      this.token = out.token;
      try { sessionStorage.setItem("cec-token", out.token); } catch (e) { /* ignore */ }
    }
    return out;
  }

  async post(path, body) {
    try {
      const response = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      return await response.json();
    } catch (e) {
      return { type: "error", code: "network" };
    }
  }

  // -- polling --

  startPolling() {
    const gen = ++this.pollGen;
    this.status("poll");
    this.pollSnapshots([...this.channels]);
    let down = false;
    const loop = async () => {
      if (gen !== this.pollGen) return;
      const visible = document.visibilityState === "visible" ? 1 : 0;
      const channels = [...this.channels].join(",");
      try {
        const url = `/api/poll?since=${this.since}&channels=${encodeURIComponent(channels)}` +
          `&visible=${visible}&cid=${this.cid}`;
        const response = await fetch(url, { cache: "no-store" });
        const data = await response.json();
        if (gen !== this.pollGen) return;
        this.lastHeard = Date.now();
        if (data.epoch && this.epoch && data.epoch !== this.epoch) {
          // Another server process: its sequences start again.
          this.epoch = data.epoch;
          this.cseq = {};
          this.since = data.seq;
          this.pollSnapshots([...this.channels]);
        } else if (data.resync) {
          this.since = data.seq;
          this.pollSnapshots([...this.channels]);
        } else {
          for (const msg of data.messages) this.receive(msg);
          this.since = Math.max(this.since, data.seq);
        }
        if (data.epoch) this.epoch = data.epoch;
        if (down) { down = false; this.probeLater(500); }
        this.status("poll");
      } catch (e) {
        down = true;
        this.status("down");
      }
      setTimeout(loop, 500);
    };
    setTimeout(loop, 100);
  }

  async pollSnapshots(channels) {
    // The same snapshot messages a WebSocket screen gets (with the
    // channel's cseq), one request per channel.
    for (const channel of channels) {
      let data = null;
      try {
        const response = await fetch(`/api/snapshot?ch=${encodeURIComponent(channel)}&token=${encodeURIComponent(this.token || "")}`,
          { cache: "no-store" });
        if (response.ok) data = await response.json();
      } catch (e) {
        data = null;
      }
      if (!data || !this.channels.has(channel)) continue;
      if (data.epoch && this.epoch && data.epoch !== this.epoch) continue;  // the poll loop starts again
      if (data.epoch && !this.epoch) this.epoch = data.epoch;
      for (const msg of data.messages || []) this.receive(msg);
    }
  }
}

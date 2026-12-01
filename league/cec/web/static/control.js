// The control screen: state, computing progress and the buttons. Only the
// server PC (or a screen with the password) gets the buttons; the server
// checks again.
import { KO, esc } from "./ko.js";

export class ControlScreen {
  constructor(root, net, shared) {
    this.root = root;
    this.net = net;
    this.shared = shared;
    this.info = null;
    this.control = null;
    this.root.innerHTML = `<section class="panel" data-testid="control-screen"><h2>${KO.control.title}</h2>
      <div id="ctl-state"></div><div id="ctl-body" style="margin-top:12px"></div>
      <p class="muted" style="margin-top:12px">${KO.control.viewerRule}</p></section>`;
    this.load();
  }

  async load() {
    try {
      this.info = await (await fetch(`/api/state?token=${this.net.token || ""}`)).json();
    } catch (e) { this.info = null; }
    if (this.gone) return;
    if (this.info && this.info.control) this.net.subscribe(["control"]);
    this.render();
  }

  leave() { this.net.unsubscribe(["control"]); }

  onMessage(msg) {
    if (msg.type === "control") this.control = msg;
    if (msg.type === "state" || msg.type === "control" || msg.type === "focus") this.render();
  }

  render() {
    const state = this.shared.state;
    const box = this.root.querySelector("#ctl-state");
    if (state) {
      const round = state.round || {};
      box.innerHTML = `<div class="row"><span class="pill" data-testid="ctl-clock">${KO.clock[state.clock]}</span>
        <span class="pill subtle">${KO.mode[state.mode]}</span>
        <span>${round.label ? `${round.label} / ${round.count} · ${KO.roundPhase[round.phase] || ""}` : ""}</span>
        <span class="muted">${KO.control.viewers(state.viewers)}</span></div>
        ${state.clock === "no_viewers" ? `<p class="warn">${KO.control.noViewersNote}</p>` : ""}
        ${this.shared.focus && this.shared.focus.reason && state.mode === "watch"
          ? `<p class="muted" data-testid="ctl-focus">${esc(KO.control.focus(this.shared.focus.reason))}</p>` : ""}`;
    }
    const body = this.root.querySelector("#ctl-body");
    if (!this.info) { body.innerHTML = ""; return; }
    if (!this.info.control) {
      body.innerHTML = `<p data-testid="view-only">${KO.control.viewOnly}</p>` + (this.info.password
        ? `<div class="row"><input type="password" id="pw" placeholder="${KO.control.password}" autocomplete="current-password">
           <button id="login">${KO.control.login}</button></div><p id="login-msg" class="warn"></p>` : "");
      const login = body.querySelector("#login");
      if (login) {
        login.onclick = async () => {
          const out = await this.net.login(body.querySelector("#pw").value);
          if (this.gone) return;
          if (out && out.token) { this.info.control = true; this.net.reconnect(); this.load(); }
          else body.querySelector("#login-msg").textContent = KO.control.loginFailed;
        };
      }
      return;
    }
    if (!this.control) {
      // No buttons before the first control message: a running league
      // must never show "시범 리그 시작" for a moment.
      body.innerHTML = `<p class="muted" data-testid="ctl-loading">${KO.control.loading}</p>`;
      return;
    }
    const c = this.control;
    const lines = [];
    if (c.compute && c.compute.needed) lines.push(KO.control.compute(c.compute.ready, c.compute.needed));
    if (c.jobs) lines.push(KO.control.jobs(c.jobs));
    const errors = c.errors || {};
    const warnings = (c.warnings || []).map((w) => `<li>${esc(w)}</li>`).join("");
    const started = c.started;
    const paused = c.paused;
    const mode = c.mode;
    const finished = c.finished || (state && state.clock === "finished");
    const running = started && !finished;
    body.innerHTML = `<p data-testid="ctl-compute">${lines.join(" · ")}</p>
      ${errors.failed ? `<p class="warn">${KO.control.failed(errors.failed)}</p>` : ""}
      ${errors.stopped ? `<p class="warn" data-testid="ctl-stopped">${esc(errors.stop_text || KO.control.stopped)}</p>` : ""}
      ${warnings ? `<ul class="warn">${warnings}</ul>` : ""}
      ${finished ? `<p data-testid="ctl-finished">${KO.control.finished}</p>` : ""}
      <div class="row">
        ${started || finished ? "" : `<button class="primary" data-act="start" data-testid="ctl-start">${KO.control.start}</button>`}
        ${running && !paused ? `<button data-act="pause" data-testid="ctl-pause">${KO.control.pause}</button>` : ""}
        ${running && paused ? `<button data-act="resume" data-testid="ctl-resume">${KO.control.resume}</button>` : ""}
        ${running ? `<button data-act="skip_round" data-testid="ctl-skip-round">${KO.control.skipRound}</button>` : ""}
        ${running ? `<button data-act="skip_competition" data-testid="ctl-skip-competition">${KO.control.skipCompetition}</button>` : ""}
        ${finished ? "" : `<button data-act="mode" data-value="${mode === "fast" ? "watch" : "fast"}" data-testid="ctl-mode">${mode === "fast" ? KO.control.toWatch : KO.control.toFast}</button>`}
        ${errors.retryable || errors.failed ? `<button data-act="retry" data-testid="ctl-retry">${KO.control.retry}</button>` : ""}
        ${this.info.loopback ? `<button data-act="shutdown" data-testid="ctl-shutdown">${KO.control.shutdown}</button>` : ""}
      </div>`;
    body.querySelectorAll("button[data-act]").forEach((button) => {
      button.onclick = () => {
        const act = button.dataset.act;
        const ask = { skip_round: KO.control.confirmSkipRound, skip_competition: KO.control.confirmSkipCompetition,
          shutdown: KO.control.confirmShutdown }[act];
        if (ask && !window.confirm(ask)) return;
        this.net.control(act, button.dataset.value || null);
        if (act === "shutdown") body.innerHTML = `<p>${KO.control.shuttingDown}</p>`;
      };
    });
  }
}

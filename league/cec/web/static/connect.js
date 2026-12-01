// The access notice: phone addresses with QR codes, phone and viewer
// counts, Windows notes, and what to try when a phone cannot get in.
import { KO } from "./ko.js";

export class ConnectScreen {
  constructor(root, net, shared) {
    this.root = root;
    this.root.innerHTML = `<section class="panel" data-testid="connect-screen"><h2>${KO.connect.title}</h2>
      <p>${KO.connect.howto}</p><div id="cn-body"></div>
      <h2 style="margin-top:16px">${KO.connect.trouble}</h2>
      <ul>${KO.connect.tips.map((t) => `<li>${t}</li>`).join("")}</ul>
      <p class="muted">${KO.connect.controlNote}</p>
      <p class="muted" id="cn-tm"></p></section>`;
    this.timer = setInterval(() => this.load(), 5000);
    this.load();
  }

  leave() { clearInterval(this.timer); }

  async load() {
    let info;
    try { info = await (await fetch("/api/connect")).json(); } catch (e) { return; }
    if (this.gone) return;
    const body = this.root.querySelector("#cn-body");
    const phones = `<p class="${info.phones ? "" : "big warn"}" data-testid="phones">${KO.connect.phones(info.phones)}</p>`;
    const addresses = info.addresses.map((a, i) =>
      `<div class="qr" style="margin:10px 0"><div class="big" data-testid="address">${a}</div>` +
      `<img alt="QR" src="/api/qr.svg?addr=${i}" data-testid="qr"></div>`).join("");
    const notes = (info.notes || []).map((n) => `<li class="${n.level === "warn" ? "warn" : ""}">${n.text}</li>`).join("");
    body.innerHTML = phones + `<p class="muted">${KO.connect.viewers(info.viewers)}</p>` + addresses +
      (notes ? `<ul>${notes}</ul>` : "");
    this.root.querySelector("#cn-tm").textContent = info.trademark;
  }
}

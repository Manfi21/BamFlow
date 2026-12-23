// Dashboard card with the complete BamFlow page. HA serves app pages only with an ingress session, which the
// built-in webpage card does not create.
const REFRESH_MS = 60000;
const INSTALLED_APP = new URL(import.meta.url).searchParams.get("app");  // set by the install button

class BamflowCard extends HTMLElement {
  setConfig(config) {
    this.config = config;
    this.frame = null;
    this.session = "";
    this.replaceChildren();
    if (this.isConnected) this.refresh();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    this.applyTheme();
    if (first && this.isConnected) this.refresh();
  }

  connectedCallback() {
    this.timer = setInterval(this.refresh, REFRESH_MS);
    document.addEventListener("visibilitychange", this.refresh);
    this.refresh();
  }

  disconnectedCallback() {
    clearInterval(this.timer);
    document.removeEventListener("visibilitychange", this.refresh);
  }

  get app() {
    return this.config.app || INSTALLED_APP || Object.keys(this._hass.panels || {}).find(p => p.endsWith("_bamflow")) || "local_bamflow";
  }

  refresh = async () => {
    if (!this._hass || !this.config || document.hidden || this.busy) return;
    this.busy = true;
    try {
      await this.renewSession();
      if (!this.frame) await this.open();
    } catch (err) {
      if (!this.frame) this.show(`BamFlow (${this.app}): ${err.message || err}`);
    } finally {
      this.busy = false;
    }
  };

  async renewSession() {
    const type = "supervisor/ingress/";
    if (this.session) {
      await this._hass.callWS({ type: type + "validate_session", session: this.session }).catch(() => { this.session = ""; });
    }
    if (!this.session) this.session = (await this._hass.callWS({ type: type + "session", slug: this.app })).session;
    // Set every time: the page of another app replaces the cookie.
    document.cookie = `ingress_session=${this.session};path=/api/hassio_ingress/;SameSite=Strict`
      + (location.protocol === "https:" ? ";Secure" : "");
  }

  async open() {
    const info = await this._hass.callWS({ type: "supervisor/ingress/info", slug: this.app });
    if (info.state !== "started" || !info.ingress_url) throw new Error("app is not running");
    this.frame = document.createElement("iframe");
    this.frame.title = "BamFlow";
    this.frame.src = info.ingress_url;
    this.frame.style.cssText = "display:block;width:100%;border:0";
    this.frame.style.height = this.config.height || "85vh";
    this.applyTheme();
    this.show(this.frame);
  }

  applyTheme() {  // prefers-color-scheme inside the frame follows this
    if (this.frame) this.frame.style.colorScheme = this._hass.themes?.darkMode ? "dark" : "light";
  }

  show(content) {
    const card = document.createElement("ha-card");
    card.style.cssText = "display:block;overflow:hidden";
    if (typeof content === "string") card.style.padding = "16px";
    card.append(content);
    this.replaceChildren(card);
  }

  getCardSize() { return 12; }
  getGridOptions() { return { columns: "full" }; }
  static getStubConfig() { return {}; }
}

customElements.define("bamflow-card", BamflowCard);
(window.customCards ??= []).push({ type: "bamflow-card", name: "BamFlow", description: "Slicing and print queue" });

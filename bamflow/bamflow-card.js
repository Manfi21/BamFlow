// Dashboard card with the complete BamFlow page. HA serves app pages only with an ingress session, which the
// built-in webpage card does not create.
const REFRESH_MS = 60000;
const NOT_RUNNING = "app is not running";
const INSTALLED_APP = new URL(import.meta.url).searchParams.get("app");  // set by the installation
const KNOWN_APPS = ["local_bamflow", "b3bcd4cd_bamflow"];  // local folder, GitHub repository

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

  get apps() {
    if (this.config.app) return [this.config.app];
    const panels = Object.keys(this._hass.panels || {}).filter(p => p.endsWith("_bamflow"));
    return [...new Set([INSTALLED_APP, ...panels, ...KNOWN_APPS].filter(Boolean))];
  }

  refresh = async () => {
    if (!this._hass || !this.config || document.hidden || this.busy) return;
    this.busy = true;
    try {
      if (this.frame) await this.renewSession();
      else await this.openFirst();
    } catch (err) {
      if (!this.frame) this.show(err.message || String(err));
    } finally {
      this.busy = false;
    }
  };

  // The installed app can have been replaced by the one of another source.
  async openFirst() {
    const errors = [];
    for (this.app of this.apps) {
      try {
        this.session = "";
        await this.renewSession();
        return await this.open();
      } catch (err) {
        errors.push(`BamFlow (${this.app}): ${err.message || err}`);
      }
    }
    throw new Error(errors.find(e => e.endsWith(NOT_RUNNING)) || errors[0]);
  }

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
    if (info.state !== "started" || !info.ingress_url) throw new Error(NOT_RUNNING);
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

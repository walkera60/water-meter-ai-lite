const archiveAutoSelect = window.__waterMeterArchiveAutoSelect instanceof Map
  ? window.__waterMeterArchiveAutoSelect
  : (window.__waterMeterArchiveAutoSelect = new Map());

class WaterMeterArchiveCard extends HTMLElement {
  setConfig(config) {
    this.config = { camera: "camera.water_meter_ai_lite_seneste_billede_i_sd_arkivet",
      date: "select.water_meter_ai_lite_dato_i_sd_billedarkiv",
      previous: "button.water_meter_ai_lite_forrige_billede_i_sd_arkiv",
      next: "button.water_meter_ai_lite_naeste_billede_i_sd_arkiv",
      oldest: "button.water_meter_ai_lite_aeldste_billede_i_sd_arkiv",
      newest: "button.water_meter_ai_lite_nyeste_billede_i_sd_arkiv", ...config };
    this._archiveInitKey = `${this.config.camera}|${this.config.date}`;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this._build();
  }

  set hass(hass) {
    this._hass = hass;
    this._sync();
    const initKey = this._archiveInitKey;
    const openState = hass.states[this.config.open];
    const openToken = openState?.last_changed || "initial";
    const wasOpened = archiveAutoSelect.get(initKey) !== openToken;
    if (!this._pendingActions && this._hasImages() &&
        (!openState || openState.state === "on") && wasOpened) {
      archiveAutoSelect.set(initKey, openToken);
      const state = hass.states[this.config.date];
      const options = state?.attributes?.options || [];
      const selected = options.at(-1);
      const currentPath = hass.states[this.config.camera]?.attributes?.archive_image_id;
      const newestPath = hass.states[this.config.archive_status_entity || "sensor.water_meter_ai_lite_microsd_status"]?.attributes?.sd_card?.newest_image;
      if (selected && !(state.state === selected && currentPath && currentPath === newestPath)) {
        if (state?.state === selected) this._invokeButton(this.config.newest);
        else this._invokeDate(selected);
      }
    }
  }

  connectedCallback() {
    clearTimeout(this._archiveResetTimer);
  }

  getCardSize() {
    // The image panel keeps a stable 4:3 aspect ratio; this estimate avoids
    // asking Lovelace to rebuild the whole view after each decoded JPEG.
    return 8;
  }

  _hasImages() {
    const state = this._hass?.states?.[this.config.camera];
    const count = Number(this._hass?.states?.[this.config.image_count_entity || "sensor.water_meter_ai_lite_gemte_microsd_billeder"]?.state);
    return !!state && (Number.isFinite(count) ? count > 0 : !!state.attributes?.archive_path);
  }

  _build() {
    this.shadowRoot.innerHTML = `
      <style>
        :host{display:block;min-width:0;max-width:100%;color:var(--primary-text-color)}
        ha-card{box-sizing:border-box;min-width:0;overflow:hidden;padding:12px;background:var(--ha-card-background,var(--card-background-color));border-radius:var(--ha-card-border-radius,16px)}
        .controls{display:grid;grid-template-columns:40px 40px minmax(0,1fr) 40px 40px;gap:6px;align-items:center;width:100%;min-width:0}
        button,input{box-sizing:border-box;height:44px;min-width:0;border:1px solid var(--divider-color);border-radius:12px;background:var(--secondary-background-color,var(--card-background-color));color:var(--primary-text-color);font:inherit}
        button{display:grid;place-items:center;padding:0;cursor:pointer;touch-action:manipulation;font-size:21px}
        button:disabled,input:disabled{opacity:.42;cursor:default}
        input{width:100%;padding:0 8px;color-scheme:light dark;font-size:14px;text-align:center;accent-color:var(--primary-color)}
        .summary{min-height:23px;margin:9px 2px 3px;text-align:center;font-size:14px;line-height:20px;overflow-wrap:anywhere}
        .index{min-height:19px;margin:0 2px 8px;text-align:center;font-size:12px;line-height:18px;color:var(--secondary-text-color);overflow-wrap:anywhere}
        .reading{min-height:21px;margin:0 2px 7px;text-align:center;font-size:13px;line-height:19px;color:var(--secondary-text-color);overflow-wrap:anywhere}
        .reading.accepted{color:var(--success-color,var(--green-color,#2e7d32));font-weight:600}
        .reading.rejected{color:var(--warning-color,#ef6c00);font-weight:600}
        a{display:block;min-width:0;width:100%;text-decoration:none}
        .image-frame{display:grid;place-items:center;width:100%;aspect-ratio:4/3;min-height:120px;max-height:68vh;overflow:hidden;background:var(--secondary-background-color);border-radius:10px}
        img{display:block;width:100%;height:100%;object-fit:contain;object-position:center}
        img[hidden]{display:none}
        .empty{color:var(--secondary-text-color);font-size:13px;text-align:center;padding:12px}
        .status{min-height:22px;padding:7px 2px 0;text-align:center;color:var(--secondary-text-color);font-size:13px;overflow-wrap:anywhere}
        .status.error{color:var(--error-color)}
        @media(max-width:360px){ha-card{padding:9px}.controls{grid-template-columns:36px 36px minmax(0,1fr) 36px 36px;gap:4px}button,input{height:42px;border-radius:10px}input{padding:0 4px;font-size:12px}.summary{font-size:13px}}
      </style>
      <ha-card>
        <div class="controls">
          <button data-action="oldest" aria-label="Ældste billede" title="Ældste">⇤</button>
          <button data-action="previous" aria-label="Forrige billede" title="Forrige">←</button>
          <input type="date" aria-label="Vælg billeddato">
          <button data-action="next" aria-label="Næste billede" title="Næste">→</button>
          <button data-action="newest" aria-label="Nyeste billede" title="Nyeste">⇥</button>
        </div>
        <div class="summary" aria-live="polite"></div>
        <div class="index"></div>
        <div class="reading" aria-live="polite"></div>
        <a target="_blank" rel="noopener" aria-label="Åbn billedet i stor visning"><div class="image-frame"><img alt="Originalt billede fra ESP32-CAM SD-arkivet" hidden><div class="empty">Åbn billedarkivet for at hente et billede.</div></div></a>
        <div class="status" role="status" aria-live="polite">Venter på SD-arkivet …</div>
      </ha-card>`;
    this._dateInput = this.shadowRoot.querySelector("input");
    this._image = this.shadowRoot.querySelector("img");
    this._empty = this.shadowRoot.querySelector(".empty");
    this._link = this.shadowRoot.querySelector("a");
    this._summary = this.shadowRoot.querySelector(".summary");
    this._index = this.shadowRoot.querySelector(".index");
    this._reading = this.shadowRoot.querySelector(".reading");
    this._status = this.shadowRoot.querySelector(".status");
    this._actionQueue = Promise.resolve();
    this._pendingActions = 0;
    this._loadGeneration = 0;
    this._blobUrl = null;
    this._displayedPath = null;
    this._dateInput.addEventListener("change", () => this._invokeDate(this._dateInput.value));
    this.shadowRoot.querySelectorAll("button").forEach(button => button.addEventListener("click", () => {
      const service = { oldest: this.config.oldest, previous: this.config.previous,
        next: this.config.next, newest: this.config.newest }[button.dataset.action];
      this._invokeButton(service);
    }));
  }

  disconnectedCallback() {
    clearTimeout(this._archiveResetTimer);
    this._archiveResetTimer = setTimeout(() => {
      if (!this.isConnected) {
        this._request?.controller.abort();
        this._loadGeneration++;
        if (this._blobUrl) URL.revokeObjectURL(this._blobUrl);
        this._blobUrl = null;
      }
    }, 500);
  }

  _enqueueAction(action) {
    if (!action || !this._hass) return;
    this._pendingActions++;
    this._actionQueue = this._actionQueue.catch(() => {}).then(async () => {
      this._status.textContent = "Henter valgt billede fra SD-kortet …";
      this._status.classList.remove("error");
      try {
        await action();
        await new Promise(resolve => setTimeout(resolve, 180));
        this._sync();
      } catch (error) {
        this._status.textContent = `Arkivhandlingen mislykkedes: ${error?.message || error}`;
        this._status.classList.add("error");
      } finally {
        this._pendingActions = Math.max(0, this._pendingActions - 1);
        this._sync();
      }
    });
  }

  _invokeDate(option) {
    if (!option) return;
    this._enqueueAction(() => this._hass.callService("select", "select_option",
      { entity_id: this.config.date, option }));
  }

  _invokeButton(entity_id) {
    if (!entity_id) return;
    this._enqueueAction(() => this._hass.callService("button", "press", { entity_id }));
  }

  _formatCapture(epoch) {
    if (epoch == null || !Number.isFinite(Number(epoch))) return "Optagelsestidspunkt ukendt";
    const zone = this._hass?.config?.time_zone || "Europe/Copenhagen";
    const parts = Object.fromEntries(new Intl.DateTimeFormat("da-DK", {
      timeZone: zone, day: "2-digit", month: "2-digit", year: "numeric",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    }).formatToParts(new Date(Number(epoch) * 1000)).map(part => [part.type, part.value]));
    return `${parts.day}-${parts.month}-${parts.year} kl. ${parts.hour}:${parts.minute}:${parts.second}`;
  }

  _formatCaptureFromPath(path) {
    const parts = String(path).split("/");
    const match = (parts.at(-1) || "").match(/^(\d{2})(\d{2})(\d{2})\d{2}\.JPG$/i);
    if (parts.length < 5 || !match) return "Optagelsestidspunkt ukendt";
    const epoch = Date.UTC(Number(parts.at(-4)), Number(parts.at(-3)) - 1,
      Number(parts.at(-2)), Number(match[1]), Number(match[2]), Number(match[3])) / 1000;
    return this._formatCapture(epoch);
  }

  _commitDisplayedMetadata(path, attrs) {
    const count = Number(attrs.archive_total_count ?? this._hass.states[this.config.image_count_entity || "sensor.water_meter_ai_lite_microsd_image_count"]?.state);
    const position = Number(attrs.archive_position);
    const dateCount = Number(attrs.archive_count);
    const timestamp = attrs.archive_timestamp;
    const summary = timestamp != null
      ? this._formatCapture(timestamp) : this._formatCaptureFromPath(path);
    if (this._summary.textContent !== summary) this._summary.textContent = summary;
    const indexText = Number.isFinite(position) && position > 0 && Number.isFinite(dateCount)
      ? `Billede ${position} af ${dateCount} på denne dato · ${Number.isFinite(count) ? count : "?"} billeder i alt`
      : Number.isFinite(count) ? `${count} billeder i alt` : "";
    if (this._index.textContent !== indexText) this._index.textContent = indexText;
    const reading = attrs.archive_reading;
    let readingText = "Ingen AI-aflæsning", readingClass = "";
    if (reading && reading.path === path && ["accepted", "rejected", "diagnostic"].includes(reading.decision)) {
      const value = Number(reading.value_m3);
      const digits = Number.isFinite(value) ? value.toLocaleString("da-DK", {
        minimumFractionDigits: 3, maximumFractionDigits: 3,
      }) : null;
      if (reading.decision === "accepted" && digits !== null) {
        readingText = `AI: ${digits} m³ · Godkendt`; readingClass = "accepted";
      } else if (reading.decision === "rejected") {
        readingText = `${digits === null ? "AI-aflæsning afvist" : `AI: ${digits} m³ · Afvist`}${reading.reason ? `: ${reading.reason}` : ""}`;
        readingClass = "rejected";
      } else if (reading.decision === "diagnostic" && digits !== null) {
        readingText = `AI: ${digits} m³ · Diagnostisk, ikke registreret`;
      } else if (reading.decision === "diagnostic" && reading.reason) {
        readingText = `AI-aflæsning ugyldig: ${reading.reason}`;
      }
    }
    if (this._reading.textContent !== readingText) this._reading.textContent = readingText;
    for (const name of ["accepted", "rejected"])
      if (this._reading.classList.contains(name) !== (readingClass === name))
        this._reading.classList.toggle(name, readingClass === name);
    this._displayedPath = path;
  }

  async _decodeBlob(blob) {
    if (typeof createImageBitmap === "function") {
      const bitmap = await createImageBitmap(blob);
      bitmap.close?.();
      return;
    }
    const url = URL.createObjectURL(blob);
    try {
      const probe = new Image();
      probe.src = url;
      if (probe.decode) await probe.decode();
      else await new Promise((resolve, reject) => {
        probe.onload = resolve;
        probe.onerror = () => reject(new Error("JPEG kunne ikke afkodes"));
      });
    } finally { URL.revokeObjectURL(url); }
  }

  async _loadImage(path, picture, attrs) {
    if (this._request?.path === path) return;
    this._request?.controller.abort();
    const generation = ++this._loadGeneration;
    const controller = new AbortController();
    this._request = { path, controller, generation };
    if (!this._displayedPath) this._empty.textContent = "Indlæser billede fra ESP32-CAM …";
    this._status.textContent = "Henter billede fra SD-kortet …";
    this._status.classList.remove("error");
    const url = new URL(picture, window.location.href);
    url.searchParams.set("archive_image", path);
    let lastError;
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const response = await fetch(url.href, { credentials: "same-origin", cache: "no-store",
          signal: controller.signal, headers: { Accept: "image/jpeg" } });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const type = (response.headers.get("content-type") || "").toLowerCase();
        if (!type.includes("image/jpeg")) throw new Error("Serveren returnerede ikke et JPEG-billede");
        const bytes = new Uint8Array(await response.arrayBuffer());
        if (bytes.length > 4_000_000) throw new Error("Billedet overskrider størrelsesgrænsen på 4 MB");
        if (bytes.length < 4 || bytes[0] !== 0xff || bytes[1] !== 0xd8 ||
            bytes.at(-2) !== 0xff || bytes.at(-1) !== 0xd9)
          throw new Error("Billedets JPEG-markører er ugyldige");
        const blob = new Blob([bytes], { type: "image/jpeg" });
        await this._decodeBlob(blob);
        if (generation !== this._loadGeneration || !this.isConnected) return;
        const nextUrl = URL.createObjectURL(blob);
        this._image.src = nextUrl;
        this._image.hidden = false;
        this._empty.hidden = true;
        this._link.href = nextUrl;
        this._commitDisplayedMetadata(path, attrs);
        this._status.textContent = "Tryk på billedet for at åbne det i større visning.";
        this._status.classList.remove("error");
        const previousUrl = this._blobUrl;
        this._blobUrl = nextUrl;
        if (previousUrl) URL.revokeObjectURL(previousUrl);
        return;
      } catch (error) {
        if (controller.signal.aborted || generation !== this._loadGeneration) return;
        lastError = error;
        if (attempt < 2) await new Promise(resolve => setTimeout(resolve, 250 * (attempt + 1)));
      }
    }
    if (generation !== this._loadGeneration) return;
    this._status.textContent = `Nyt billede kunne ikke indlæses; det viste billede er bevaret. ${lastError?.message || ""}`;
    this._status.classList.add("error");
    this._request = null;
  }

  _sync() {
    if (!this._hass || !this._dateInput) return;
    const dateState = this._hass.states[this.config.date];
    const camera = this._hass.states[this.config.camera];
    const attrs = camera?.attributes || {};
    const options = dateState?.attributes?.options || [];
    this._dateInput.min = options[0] || "";
    this._dateInput.max = options.at(-1) || "";
    if (!this._dateInput.matches(":focus") && dateState?.state && dateState.state !== "unknown")
      this._dateInput.value = dateState.state;
    this._dateInput.disabled = !options.length;

    const path = attrs.archive_image_id || attrs.archive_path || "";
    const buttons = Object.fromEntries([...this.shadowRoot.querySelectorAll("button")].map(button => [button.dataset.action, button]));
    buttons.previous.disabled = !attrs.archive_can_previous;
    buttons.oldest.disabled = !attrs.archive_can_previous;
    buttons.next.disabled = !attrs.archive_can_next;
    buttons.newest.disabled = !attrs.archive_can_next;

    const picture = attrs.entity_picture;
    if (path && picture && path !== this._displayedPath && path !== this._request?.path)
      this._loadImage(path, picture, { ...attrs });
    else if (path && path === this._displayedPath)
      this._commitDisplayedMetadata(path, { ...attrs });
    else if (!path && !this._displayedPath && !this._request && !this._pendingActions) {
      const count = Number(this._hass.states[this.config.image_count_entity || "sensor.water_meter_ai_lite_microsd_image_count"]?.state);
      this._empty.textContent = Number.isFinite(count) && count === 0
        ? "SD-arkivet indeholder ingen billeder." : attrs.archive_error || "Vælg en dato for at åbne billedarkivet.";
      this._status.textContent = attrs.archive_error || "Venter på SD-arkivet …";
      this._status.classList.toggle("error", !!attrs.archive_error);
    }

    const sd = this._hass.states["sensor.water_meter_ai_lite_microsd_error"]?.attributes?.sd_card || {};
    const newestPath = sd.newest_image;
    if (this._displayedPath && newestPath && this._displayedPath === this._lastNewestPath &&
        newestPath !== this._lastNewestPath && !this._pendingActions) {
      const selected = options.at(-1);
      if (selected) this._invokeDate(selected);
    }
    this._lastNewestPath = newestPath || this._lastNewestPath;
  }
}

if (!customElements.get("water-meter-archive-card"))
  customElements.define("water-meter-archive-card", WaterMeterArchiveCard);
window.customCards.push({ type: "water-meter-archive-card", name: "Water Meter SD Archive",
  description: "Authenticated, responsive SD image archive with chronological navigation" });

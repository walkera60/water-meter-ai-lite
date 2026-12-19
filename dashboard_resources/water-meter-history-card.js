/* Native Lovelace water/cost history card. Data flows through HA's authenticated
 * WebSocket service; no iframe, Ingress token, or browser-side API credential. */
const WATER_PERIODS = new Set(["last24h", "last30d", "last12w", "last12m", "calendar_year", "year_to_year"]);
const WATER_NS = "http://www.w3.org/2000/svg";
const WATER_COLORS = { weekday: "#38a5f5", weekend: "#1766b3", cost: "#f59e0b", costWeekend: "#c2410c", fallback: "#A78BFA" };

class WaterMeterHistoryCard extends HTMLElement {
  static displayFactorForLiters(totalLiters) { return Number(totalLiters) > 1000 ? 1 : 1000; }

  setConfig(config) {
    if (!config || !WATER_PERIODS.has(config.period) || !["water", "cost"].includes(config.metric)) {
      throw new Error("Ugyldig vanddiagramkonfiguration");
    }
    this.config = config;
    this._loaded = false;
    this._data = null;
    this._loading = false;
    this._error = null;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._loaded) this._load();
    if (!this._refreshTimer) this._refreshTimer = setInterval(() => this._load(), 300000);
  }

  connectedCallback() {
    if (this._hass && !this._loaded) this._load();
    if (!this._resizeObserver && typeof ResizeObserver !== "undefined") {
      this._resizeObserver = new ResizeObserver(() => { if (this._data) this._draw(); });
      this._resizeObserver.observe(this);
    }
  }

  disconnectedCallback() {
    if (this._refreshTimer) clearInterval(this._refreshTimer);
    this._refreshTimer = null;
    this._resizeObserver?.disconnect();
    this._resizeObserver = null;
  }

  // HA's sections grid reserves (rows * 64px) minus its 8px grid gap.
  // Report the rendered card's real content height so the next card cannot
  // be placed over the chart/axis on narrow WebViews.
  getCardSize() {
    const height = this.shadowRoot?.querySelector("ha-card")?.getBoundingClientRect().height;
    const contentHeight = Number.isFinite(height) && height > 0 ? height : 368;
    return Math.max(1, Math.ceil((contentHeight + 8) / 64));
  }

  _defaultSelection() {
    const zone = this._hass?.config?.time_zone || "Europe/Copenhagen";
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
      timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
    }).formatToParts(new Date()).map(part => [part.type, part.value]));
    if (this.config.period === "last12m") return `${parts.year}-${parts.month}`;
    if (this.config.period === "calendar_year" || this.config.period === "year_to_year") {
      const state = Number(this._hass?.states?.["input_number.vanddiagram_valgt_kalenderar"]?.state);
      return String(Number.isFinite(state) && state >= 2000 ? Math.trunc(state) : Number(parts.year));
    }
    return `${parts.year}-${parts.month}-${parts.day}`;
  }

  async _load() {
    if (!this._hass || this._loading) return;
    this._loading = true;
    this._error = null;
    this._showStatus("Henter historiske data \u2026");
    try {
      const selected = this._defaultSelection();
      const result = await this._hass.callWS({
        type: "call_service", domain: "water_meter_ai_lite", service: "chart_data",
        service_data: { period: this.config.period, selected }, return_response: true,
      });
      this._data = result?.response || result?.service_response || result;
      this._normaliseData(this._data);
      if (!Array.isArray(this._data?.labels) || !Array.isArray(this._data?.water_m3) || !Array.isArray(this._data?.cost_dkk)) {
        throw new Error("Diagramdata mangler forventede v\u00e6rdier");
      }
      this._loaded = true;
      this._render();
    } catch (error) {
      this._error = error?.message || String(error);
      this._loaded = false;
      this._showStatus(`Diagramdata kunne ikke hentes: ${this._error}`);
    } finally { this._loading = false; }
  }

  _normaliseData(data) {
    // Older installed add-on versions return combined totals and `estimated`.
    // These are corrected, measured totals with estimated time placement;
    // explicit fallback series are separate and remain empty.
    const count = data.labels?.length || 0;
    data.water_measured_m3 ??= data.water_m3 || Array(count).fill(null);
    data.water_fallback_m3 ??= Array(count).fill(null);
    data.cost_measured_dkk ??= data.cost_dkk || Array(count).fill(null);
    data.cost_fallback_dkk ??= Array(count).fill(null);
    data.estimated_distribution ??= data.estimated || Array(count).fill(false);
    data.fallback ??= Array(count).fill(false);
    data.has_data ??= (data.water_m3 || []).map((value, i) => value != null || data.cost_dkk?.[i] != null);
    data.timezone ??= this._hass?.config?.time_zone || "Europe/Copenhagen";
    if (!Array.isArray(data.weekend)) {
      const daily = ["last30d"].includes(this.config.period);
      const hourly = this.config.period === "last24h";
      const zone = data.timezone;
      data.weekend = (data.timestamps || []).map(timestamp => {
        if (!daily && !hourly) return false;
        const parts = new Intl.DateTimeFormat("en-US", { timeZone: zone, weekday: "short" }).format(new Date(timestamp));
        return parts === "Sat" || parts === "Sun";
      });
    }
  }

  _render() {
    if (!this.shadowRoot || !this.config) return;
    const chartHeight = Number(this.config.chart_height) || 220;
    const mobileChartHeight = Number(this.config.mobile_chart_height) || 210;
    this.shadowRoot.innerHTML = `
      <style>
        :host{display:block;min-width:0;color:var(--primary-text-color)}
        ha-card{box-sizing:border-box;padding:12px 14px 10px;background:linear-gradient(135deg,#414c5e,#242c3a);border-radius:16px;overflow:hidden}
        .top{box-sizing:border-box;height:20px;display:flex;align-items:center;justify-content:flex-start;gap:8px;flex-wrap:nowrap}
        h2{font-size:16px;line-height:20px;height:20px;font-weight:500;margin:0;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
        .totals{box-sizing:border-box;height:20px;display:flex;align-items:center;gap:12px;flex-wrap:nowrap;overflow:hidden;margin:6px 0 0;font-size:12px;color:var(--secondary-text-color);white-space:nowrap}
        .totals b{font-weight:600;color:var(--primary-text-color)}
        .legend{box-sizing:border-box;height:48px;display:flex;gap:2px 12px;align-content:flex-start;align-items:flex-start;flex-wrap:wrap;overflow:hidden;margin-top:3px;font-size:11px;line-height:14px;color:var(--secondary-text-color)}
        .legend[hidden]{display:flex;visibility:hidden}.key{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px;vertical-align:-1px;flex:0 0 auto}
        .chart{position:relative;box-sizing:border-box;width:100%;height:${chartHeight}px;margin-top:4px;overflow:hidden;touch-action:pan-y}
        svg{display:block;width:100%;height:100%;overflow:visible}
        .gridline{stroke:var(--divider-color);stroke-width:1}.axis{fill:var(--secondary-text-color);font-size:10px}
        .bar{stroke-width:1}.adjusted{stroke:#d6deeb;stroke-dasharray:2 2}
        .xlabel{fill:var(--secondary-text-color);font-size:10px;text-anchor:middle}
        .status{box-sizing:border-box;height:32px;overflow:hidden;font-size:12px;line-height:15px;color:var(--secondary-text-color);padding:7px 2px 0;white-space:normal}
        .tooltip{position:absolute;display:none;z-index:2;max-width:90%;padding:8px 10px;border-radius:9px;background:var(--primary-background-color);box-shadow:0 2px 8px #0008;font-size:12px;pointer-events:none;white-space:pre-line}
        @media(max-width:600px){ha-card{padding:10px}.top{height:20px;flex-direction:row;align-items:center;justify-content:flex-start;gap:0}h2{height:20px;line-height:20px;font-size:15px;flex:1 1 auto}.legend{height:48px;max-height:48px}.chart{height:${mobileChartHeight}px}.xlabel{font-size:9px}}
      </style>
      <ha-card>
        <div class="top"><h2></h2></div>
        <div class="totals"></div><div class="legend" hidden></div>
        <div class="chart"><svg role="img" aria-label="${this.config.metric === "cost" ? "Vandomkostninger" : "Vandforbrug"}"></svg><div class="tooltip"></div></div>
        <div class="status" aria-live="polite"></div>
      </ha-card>`;
    this.shadowRoot.querySelector("h2").textContent = this.config.title || "Vandforbrug";
    if (this._data) this._draw();
    else if (!this._loading) this._showStatus(this._error ? `Diagramdata kunne ikke hentes: ${this._error}` : "Venter p\u00e5 data \u2026");
  }

  _showStatus(text) {
    const node = this.shadowRoot?.querySelector(".status");
    if (node) node.textContent = text;
  }

  _draw() {
    const data = this._data, metric = this.config.metric;
    const svg = this.shadowRoot.querySelector("svg");
    const width = Math.max(300, Math.round(svg.getBoundingClientRect().width || this.clientWidth || 600));
    const height = Number(this.config.chart_height) || 220, labels = data.labels || [];
    const water = metric === "water";
    const knownTotal = data.total_m3 == null || data.total_m3 === "" ? Number.NaN : Number(data.total_m3);
    const autoTotal = Number.isFinite(knownTotal) ? knownTotal : (data.water_m3 || []).reduce((sum, value) => sum + (value == null ? 0 : (Number(value) || 0)), 0);
    // Display in whole liters through and including 1,000 L, then m³.
    // This one period-wide unit is shared by the axis, bars, total and tooltip.
    const factor = water ? WaterMeterHistoryCard.displayFactorForLiters(autoTotal * 1000) : 1;
    const unit = water ? (factor === 1000 ? "L" : "m\u00b3") : "kr.";
    const measured = (water ? data.water_measured_m3 : data.cost_measured_dkk) || (water ? data.water_m3 : data.cost_dkk) || [];
    const fallback = (water ? data.water_fallback_m3 : data.cost_fallback_dkk) || labels.map(() => null);
    const scale = v => v == null ? null : Number(v) * factor;
    const actualValues = measured.map(scale), fallbackValues = fallback.map(scale);
    const totalValues = labels.map((_, i) => (actualValues[i] || 0) + (fallbackValues[i] || 0));
    const hasData = Array.isArray(data.has_data) ? data.has_data.some(Boolean) : totalValues.some((_,i)=>measured[i]!=null||fallback[i]!=null);
    const weekend = data.weekend || labels.map(() => false);
    const adjusted = data.estimated_distribution || labels.map(() => false);
    const estimated = data.estimated || labels.map(() => false);
    const vmax = Math.max(water ? (factor === 1000 ? 1 : .001) : .01, ...totalValues.filter((_,i)=>measured[i]!=null||fallback[i]!=null));
    const left=42,right=12,top=14,bottom=34,plotW=width-left-right,plotH=height-top-bottom;
    const fmt=(v,d=water?(factor===1000?0:3):2)=>Number(v).toLocaleString("da-DK",{maximumFractionDigits:d});
    svg.setAttribute("viewBox",`0 0 ${width} ${height}`);svg.replaceChildren();
    const node=(tag,attrs={},text=null)=>{const e=document.createElementNS(WATER_NS,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,String(v));if(text!==null)e.textContent=text;svg.append(e);return e;};
    // Axis ticks divide the plotted maximum into four equal intervals. The
    // bars are already scaled against vmax; omitting /4 here made the labels
    // four times too high while leaving bar geometry and totals unchanged.
    for(let n=0;n<=4;n++){const y=top+plotH*n/4;node("line",{x1:left,y1:y,x2:width-right,y2:y,class:"gridline"});node("text",{x:left-5,y:y+3,"text-anchor":"end",class:"axis"},fmt(vmax*(4-n)/4,water?(factor===1000?0:3):2));}
    const band=plotW/Math.max(1,labels.length),barW=Math.min(28,Math.max(3,band*.78));
    labels.forEach((label,i)=>{
      const actual=actualValues[i]==null?0:Number(actualValues[i]);
      const estimate=fallbackValues[i]==null?0:Number(fallbackValues[i]);
      const known=measured[i]!=null||fallback[i]!=null;
      const center=left+band*(i+.5), x=center-barW/2;
      let yBase=top+plotH;
      const actualH=known?Math.max(0,actual/vmax*plotH):0;
      const estimateH=known?Math.max(0,estimate/vmax*plotH):0;
      const actualColor=water?(weekend[i]?WATER_COLORS.weekend:WATER_COLORS.weekday):(weekend[i]?WATER_COLORS.costWeekend:WATER_COLORS.cost);
      const at=(array,legacy)=>Array.isArray(array)&&i<array.length?array[i]:legacy;
      const waterMeasured=at(data.water_measured_m3,data.water_m3?.[i]);
      const waterFallback=at(data.water_fallback_m3,null);
      const costMeasured=at(data.cost_measured_dkk,data.cost_dkk?.[i]);
      const costFallback=at(data.cost_fallback_dkk,null);
      const waterFactor=water&&factor===1000?1000:1,waterUnit=waterFactor===1000?"L":"m\u00b3";
      const waterText=v=>v==null?"\u2014":`${fmt(Number(v)*waterFactor)} ${waterUnit}`;
      const costText=v=>v==null?"\u2014":`${fmt(v,2)} kr.`;
      const bucketDetail=data.bucket_details?.[i]||label;
      const tip=[`${bucketDetail}`,`M\u00e5lt forbrug: ${waterText(waterMeasured)}`,`Estimeret forbrug: ${waterText(waterFallback)}`,`Samlet forbrug: ${waterText(data.water_m3?.[i])}`,`Faktiske omkostninger: ${costText(costMeasured)}`,`Estimerede omkostninger: ${costText(costFallback)}`,`Samlede omkostninger: ${costText(data.cost_dkk?.[i])}`,`Tidsfordeling estimeret: ${adjusted[i]?"ja":"nej"}`].join("\n");
      if(actualH>0){yBase-=actualH;const rect=node("rect",{x,y:yBase,width:barW,height:actualH,rx:2,class:`bar actual${adjusted[i]?" adjusted":""}`,fill:actualColor,tabindex:0,"aria-label":tip});this._bindBar(rect,center,yBase,tip);}
      if(estimateH>0){yBase-=estimateH;const rect=node("rect",{x,y:yBase,width:barW,height:estimateH,rx:2,class:"bar fallback",fill:WATER_COLORS.fallback,tabindex:0,"aria-label":tip});this._bindBar(rect,center,yBase,tip);}
      const stride=Math.ceil(labels.length/(this.config.period === "last24h" ? 6 : 8));
      const axisLabel=this.config.period === "last24h" ? String(label).slice(0,2) : String(label);
      if(i%stride===0||i===labels.length-1)node("text",{x:center,y:height-10,class:"xlabel"},axisLabel);
    });
    const totals=this.shadowRoot.querySelector(".totals");totals.replaceChildren();
    const add=(name,value)=>{const span=document.createElement("span");span.textContent=`${name}: `;const b=document.createElement("b");b.textContent=value;span.append(b);totals.append(span);};
    const metricTotal=water?data.total_m3:data.total_cost_dkk;
    const measureTotal=water?data.total_measured_m3:data.total_measured_cost_dkk;
    const estimateTotal=water?data.total_fallback_m3:data.total_fallback_cost_dkk;
    const totalText=metricTotal==null||!hasData?(water?"Ingen data":"Omkostninger mangler delvist"):`${fmt(metricTotal*factor,water&&factor===1000?0:water?3:2)} ${unit}`;
    add("I alt",totalText);
    if((estimateTotal||0)>0){add("M\u00e5lt",`${fmt((measureTotal||0)*factor)} ${unit}`);add("Estimeret fallback",`${fmt(estimateTotal*factor)} ${unit}`);}
    const legend=this.shadowRoot.querySelector(".legend");
    const showFallback=(estimateTotal||0)>0, showAdjusted=adjusted.some(Boolean);
    legend.hidden=!showFallback&&!showAdjusted;legend.replaceChildren();
    const leg=(color,text,outline=false)=>{const s=document.createElement("span"),i=document.createElement("i");i.className="key";i.style.background=color;if(outline){i.style.background="transparent";i.style.border="1px dashed #d6deeb";}s.append(i,document.createTextNode(text));legend.append(s);};
    leg(water?WATER_COLORS.weekday:WATER_COLORS.cost,water?"M\u00e5lt forbrug":"Faktisk omkostning");
    if(weekend.some(Boolean))leg(water?WATER_COLORS.weekend:WATER_COLORS.costWeekend,"Weekend");
    if(showFallback)leg(WATER_COLORS.fallback,"Estimeret fallback");
    if(showAdjusted)leg("transparent","Korrigeret total; estimeret tidsfordeling",true);
    this._showStatus(!hasData?"Ingen registrerede m\u00e5linger i den valgte periode.":showAdjusted?"Korrigeret m\u00e5lerdifference vises med estimeret tidsfordeling.":"Tryk eller ber\u00f8r en s\u00f8jle for pr\u00e6cise v\u00e6rdier.");
  }

  _bindBar(bar,x,y,text){
    const show=()=>{const tip=this.shadowRoot.querySelector(".tooltip");tip.textContent=text;tip.style.display="block";const box=this.shadowRoot.querySelector(".chart").getBoundingClientRect();tip.style.left=`${Math.max(4,Math.min(box.width-250,x-110))}px`;tip.style.top=`${Math.max(4,Math.min(box.height-125,y-115))}px`;};
    bar.addEventListener("click",show);bar.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();show(e);}});bar.addEventListener("pointerenter",show);bar.addEventListener("pointerleave",()=>{this.shadowRoot.querySelector(".tooltip").style.display="none";});
  }
}

if(!customElements.get("water-meter-history-card"))customElements.define("water-meter-history-card",WaterMeterHistoryCard);
window.customCards=window.customCards||[];window.customCards.push({type:"water-meter-history-card",name:"Water Meter History",description:"Authenticated, separate water and locked cost history"});

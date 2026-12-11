const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function renderChart(trend, nowIdx) {
  const svg = $("chart");
  if (!trend.length) { svg.innerHTML = ""; return; }
  const W = 600, H = 200, padX = 30, padY = 24;
  const temps = trend.map(p => p.temperature);
  const min = Math.min(...temps) - 1, max = Math.max(...temps) + 1;
  const x = i => padX + (i * (W - padX * 2)) / Math.max(trend.length - 1, 1);
  const y = t => H - padY - ((t - min) / (max - min)) * (H - padY * 2);
  const pts = trend.map((p, i) => `${x(i)},${y(p.temperature)}`).join(" ");
  const area = `${x(0)},${H - padY} ${pts} ${x(trend.length - 1)},${H - padY}`;
  let labels = "";
  trend.forEach((p, i) => {
    if (i % 2 === 0) labels += `<text x="${x(i)}" y="${H - 6}" text-anchor="middle">${esc(p.time)}</text>`;
  });
  svg.innerHTML = `
    <defs><linearGradient id="g" x1="0" x2="0" y1="0" y2="1">
      <stop offset="0%" stop-color="#6F9BC4" stop-opacity="0.35"/><stop offset="100%" stop-color="#6F9BC4" stop-opacity="0"/>
    </linearGradient></defs>
    <polygon points="${area}" fill="url(#g)"/>
    <polyline points="${pts}" fill="none" stroke="#6F9BC4" stroke-width="2.5" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
    <line x1="${x(nowIdx)}" x2="${x(nowIdx)}" y1="${padY - 10}" y2="${H - padY}" stroke="#D98E5F" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/>
    <text x="${x(nowIdx)}" y="${padY - 12}" text-anchor="middle" style="fill:#D98E5F;font-weight:700">NOW</text>
    <text x="4" y="${y(max - 1) + 4}">${(max - 1).toFixed(0)}°</text>
    <text x="4" y="${y(min + 1) + 4}">${(min + 1).toFixed(0)}°</text>
    ${labels}`;
}

function renderForecast(list) {
  $("forecast").innerHTML = list.length
    ? list.map(f => `
        <div class="slot">
          <div class="ft">${esc(f.time)}</div>
          <div class="fi">${esc(f.icon)}</div>
          <div class="fv">${f.temperature.toFixed(0)}°</div>
          <div class="fc">${esc(f.condition)}</div>
        </div>`).join("")
    : `<div class="empty">기상청 예보를 받지 못했습니다</div>`;
}

function renderWeather(w) {
  const icon = $("s-icon");
  if (icon.textContent !== w.icon) {
    icon.textContent = w.icon;
    icon.classList.remove("pop"); void icon.offsetWidth; icon.classList.add("pop");
  }
  $("s-live").textContent = w.stale ? "지연" : "LIVE";
  $("s-live").classList.toggle("off", w.stale);
  $("s-temp").innerHTML = `${w.temperature.toFixed(1)}<small>°C</small>`;
  $("s-cond").textContent = w.condition;
  $("s-hum").innerHTML = `${w.humidity != null ? w.humidity.toFixed(0) : "--"}<small>%</small>`;
  $("s-wind").innerHTML = `${w.wind_speed != null ? w.wind_speed.toFixed(1) : "--"}<small>m/s</small>`;
  $("s-rain").textContent = `1시간 강수 ${w.rain_1h != null ? w.rain_1h.toFixed(1) + "mm" : "-"}`;
  $("s-src").textContent = w.source;
  $("s-time").textContent = `관측 ${w.observed_at}${w.grid ? " · " + w.grid : ""}`;
  $("loc").textContent = w.grid ? `${w.location} (${w.grid})` : w.location;
  renderForecast(w.forecast || []);

  const temps = w.trend.map(p => p.temperature);
  if (temps.length) {
    const mx = Math.max(...temps), mn = Math.min(...temps);
    $("a-max").textContent = `${mx.toFixed(1)}°C`;
    $("a-min").textContent = `${mn.toFixed(1)}°C`;
    $("a-range").textContent = `${(mx - mn).toFixed(1)}°C`;
    const dir = temps[temps.length - 1] - w.temperature;
    const hours = temps.length - 1 - w.trend_now_index;
    const trendTxt = Math.abs(dir) < 1 ? "큰 변화 없이 유지될" : dir > 0 ? `약 ${dir.toFixed(1)}°C 오를` : `약 ${Math.abs(dir).toFixed(1)}°C 내려갈`;
    const tip = (mx - mn) >= 10 ? " 일교차가 크니 겉옷을 챙기세요." : "";
    const staleTxt = w.stale ? " (기상청 응답 지연으로 마지막 관측값을 표시 중)" : "";
    $("insight").textContent = hours > 0
      ? `현재 ${w.location}은(는) ${w.condition}, ${w.temperature.toFixed(1)}°C입니다. 기상청 예보상 앞으로 ${hours}시간 동안 기온은 ${trendTxt} 것으로 보입니다.${tip}${staleTxt}`
      : `현재 ${w.location}은(는) ${w.condition}, ${w.temperature.toFixed(1)}°C입니다.${staleTxt}`;
  }
  renderChart(w.trend, w.trend_now_index);
}

async function loadLogs() {
  const res = await fetch("/api/logs");
  const logs = await res.json();
  $("log-list").innerHTML = logs.slice().reverse().map(l =>
    `<div class="log-line"><span class="t">${esc(l.time)}</span> <span class="lv-${esc(l.level)}">[${esc(l.level)}]</span> <span class="a">${esc(l.agent)}</span> ${esc(l.message)}</div>`
  ).join("");
  $("log-count").textContent = `${logs.length} events`;
}

async function loadRecords() {
  const res = await fetch("/api/weather/records?limit=10");
  const rows = await res.json();
  $("db-total").textContent = res.headers.get("X-Total-Count") || rows.length;
  $("db-rows").innerHTML = rows.length
    ? rows.map(r => `<tr><td>#${r.id}</td><td>${r.temperature.toFixed(1)}°C</td><td>${esc(r.condition)}</td><td>${esc(r.timestamp)}</td></tr>`).join("")
    : `<tr><td colspan="4" class="empty">기록이 없습니다</td></tr>`;
}

// /api/weather 는 기상청 실측이면 서버에서 SQLite 자동 적재(관측 시각당 1건)까지 처리한다
async function refreshWeather() {
  const res = await fetch("/api/weather");
  if (!res.ok) {
    loadLogs();
    throw new Error(`KMA ${res.status}`);
  }
  const w = await res.json();
  renderWeather(w);
  loadRecords(); loadLogs();
  return w;
}

// 수동 동기화: 지금 즉시 기상청 데이터를 받아 화면 갱신 + DB 적재
async function syncWeather() {
  const btn = $("btn-sync");
  btn.disabled = true; $("ctrl-status").textContent = "기상청 데이터 동기화 중…";
  try {
    const w = await refreshWeather();
    const t = new Date().toLocaleTimeString("ko-KR");
    $("ctrl-status").textContent = w.saved_record
      ? `동기화 완료 · DB #${w.saved_record.id} (관측 ${w.saved_record.timestamp.slice(11, 16)}) · ${t}`
      : `기상청 응답 지연 · 마지막 관측값 표시 중(적재 안 함) · ${t}`;
  } catch (e) {
    $("ctrl-status").textContent = "동기화 실패 · 기상청(KMA) 데이터를 받지 못했습니다";
  } finally {
    btn.disabled = false;
  }
}

async function generateReport() {
  const btn = $("btn-report");
  btn.disabled = true; $("ctrl-status").textContent = "리포트 생성 중…";
  try {
    const res = await fetch("/api/report", { method: "POST" });
    const r = await res.json();
    $("report").style.display = "block";
    $("report").innerHTML = `<strong>📄 리포트 · ${esc(r.generated_at)}</strong><br>${esc(r.summary)}`;
    $("ctrl-status").textContent = "리포트 생성 완료";
  } catch (e) {
    $("ctrl-status").textContent = "리포트 생성 실패";
  } finally {
    btn.disabled = false; loadLogs();
  }
}

$("btn-sync").addEventListener("click", syncWeather);
$("btn-report").addEventListener("click", generateReport);

// 첫 로딩 + 5분마다 실시간 갱신 (같은 관측 시각은 DB에 중복 적재되지 않음)
refreshWeather().catch(() => { $("insight").textContent = "기상청(KMA) 데이터를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요."; loadRecords(); });
setInterval(loadLogs, 5000);
setInterval(() => refreshWeather().catch(() => {}), 5 * 60 * 1000);

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function renderChart(trend) {
  const svg = $("chart");
  if (!trend.length) { svg.innerHTML = ""; return; }
  const W = 600, H = 200, padX = 30, padY = 24;
  const temps = trend.map(p => p.temperature);
  const min = Math.min(...temps) - 1, max = Math.max(...temps) + 1;
  const x = i => padX + (i * (W - padX * 2)) / Math.max(trend.length - 1, 1);
  const y = t => H - padY - ((t - min) / (max - min)) * (H - padY * 2);
  const pts = trend.map((p, i) => `${x(i)},${y(p.temperature)}`).join(" ");
  const area = `${x(0)},${H - padY} ${pts} ${x(trend.length - 1)},${H - padY}`;
  const nowIdx = Math.floor(trend.length / 2);
  let labels = "";
  trend.forEach((p, i) => {
    if (i % 4 === 0) labels += `<text x="${x(i)}" y="${H - 6}" text-anchor="middle">${esc(p.time)}</text>`;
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

function renderWeather(w) {
  $("s-temp").innerHTML = `${w.temperature.toFixed(1)}<small>°C</small>`;
  $("s-cond").textContent = w.condition;
  $("s-hum").innerHTML = `${w.humidity != null ? w.humidity.toFixed(0) : "--"}<small>%</small>`;
  $("s-wind").innerHTML = `${w.wind_speed != null ? w.wind_speed.toFixed(1) : "--"}<small>m/s</small>`;
  $("s-src").textContent = w.source;
  $("s-time").textContent = `관측 ${w.observed_at}`;
  $("loc").textContent = w.location;

  const temps = w.trend.map(p => p.temperature);
  if (temps.length) {
    const mx = Math.max(...temps), mn = Math.min(...temps);
    $("a-max").textContent = `${mx.toFixed(1)}°C`;
    $("a-min").textContent = `${mn.toFixed(1)}°C`;
    $("a-range").textContent = `${(mx - mn).toFixed(1)}°C`;
    const next = temps.slice(Math.floor(temps.length / 2));
    const dir = next[next.length - 1] - w.temperature;
    const trendTxt = Math.abs(dir) < 1 ? "큰 변화 없이 유지될" : dir > 0 ? `약 ${dir.toFixed(1)}°C 오를` : `약 ${Math.abs(dir).toFixed(1)}°C 내려갈`;
    const tip = (mx - mn) >= 10 ? " 일교차가 크니 겉옷을 챙기세요." : "";
    $("insight").textContent = `현재 ${w.location}은(는) ${w.condition}, ${w.temperature.toFixed(1)}°C입니다. 앞으로 12시간 동안 기온은 ${trendTxt} 것으로 보입니다.${tip}`;
  }
  renderChart(w.trend);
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
  $("db-rows").innerHTML = rows.length
    ? rows.map(r => `<tr><td>#${r.id}</td><td>${r.temperature.toFixed(1)}°C</td><td>${esc(r.condition)}</td><td>${esc(r.timestamp)}</td></tr>`).join("")
    : `<tr><td colspan="4" class="empty">기록이 없습니다</td></tr>`;
}

async function refreshWeather() {
  const res = await fetch("/api/weather");
  renderWeather(await res.json());
}

// 수동 동기화: 현재 날씨를 받아 화면 갱신 + SQLite 적재
async function syncWeather() {
  const btn = $("btn-sync");
  btn.disabled = true; $("ctrl-status").textContent = "기상 데이터 동기화 · DB 적재 중…";
  try {
    await refreshWeather();
    const res = await fetch("/api/weather/records", { method: "POST" });
    if (!res.ok) throw new Error(res.status);
    const rec = await res.json();
    $("ctrl-status").textContent = `#${rec.id} 적재 완료 · ${new Date().toLocaleTimeString("ko-KR")}`;
  } catch (e) {
    $("ctrl-status").textContent = "동기화 실패";
  } finally {
    btn.disabled = false; loadLogs(); loadRecords();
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

// 첫 로딩은 조회만 (새로고침할 때마다 DB가 쌓이지 않도록)
refreshWeather().finally(loadLogs);
loadRecords();
setInterval(loadLogs, 5000);
setInterval(refreshWeather, 10 * 60 * 1000);

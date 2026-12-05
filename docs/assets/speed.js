// Two small charts on one distance axis, with a shared crosshair.
(async function () {
  const RIDES = [
    { key: "outbound", name: "Outbound (read left to right)", color: "var(--out)" },
    { key: "return", name: "Return (read right to left)", color: "var(--ret)" },
  ];
  const box = document.getElementById("charts");
  const readout = document.getElementById("readout");
  let data;
  try {
    const res = await fetch("data/bus-speed.json");
    if (!res.ok) throw new Error(res.status);
    data = await res.json();
  } catch (e) {
    readout.textContent = "The data could not be loaded.";
    return;
  }
  const maxKm = Math.max(...RIDES.flatMap((r) => data[r.key].samples.map((s) => s[0])));
  const maxV = 60;
  const NS = "http://www.w3.org/2000/svg";
  const el = (name, attrs, parent) => {
    const n = document.createElementNS(NS, name);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  };
  // speed at a place: the mean of the samples within 25 m
  const speedAt = (ride, km) => {
    let sum = 0, n = 0;
    for (const [s, v] of data[ride].samples) if (Math.abs(s - km) <= 0.025) { sum += v; n++; }
    return n ? sum / n : null;
  };
  const stopAt = (ride, km) => data[ride].stops.filter(([s]) => Math.abs(s - km) <= 0.05).reduce((a, [, d]) => a + d, 0);
  let charts = [];

  function draw() {
    box.textContent = "";
    charts = [];
    const W = Math.max(300, box.clientWidth), H = 210, L = 34, R = 8, T = 10, B = 28;
    const X = (km) => L + (km / maxKm) * (W - L - R);
    const Y = (v) => T + (1 - v / maxV) * (H - T - B);
    const step = W < 520 ? 4 : 2;
    for (const ride of RIDES) {
      const panel = document.createElement("section");
      panel.className = "panel";
      const h = document.createElement("h3");
      const key = document.createElement("span");
      key.className = "key";
      key.style.background = ride.color;
      h.append(key, ride.name);
      panel.appendChild(h);
      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${ride.name}: speed in km/h by distance in km` });
      for (let v = 0; v <= maxV; v += 20) {
        el("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v), class: "grid" }, svg);
        el("text", { x: L - 6, y: Y(v) + 4, "text-anchor": "end" }, svg).textContent = v;
      }
      for (let km = 0; km <= maxKm; km += step) el("text", { x: X(km), y: H - 8, "text-anchor": "middle" }, svg).textContent = km;
      el("text", { x: W - R, y: T + 2, "text-anchor": "end" }, svg).textContent = "km/h over km";
      let d = "", prev = null;
      for (const [km, v] of data[ride.key].samples) {
        d += `${prev === null || Math.abs(km - prev) > 0.05 ? "M" : "L"}${X(km).toFixed(1)} ${Y(v).toFixed(1)}`;
        prev = km;
      }
      el("path", { d, class: "series", style: `stroke:${ride.color}` }, svg);
      for (const [km, sec] of data[ride.key].stops) {
        const c = el("circle", { cx: X(km), cy: Y(0), r: Math.min(8, 3 + Math.sqrt(sec) / 2) * (W < 520 ? 0.7 : 1), class: "stop", style: `fill:${ride.color}` }, svg);
        el("title", {}, c).textContent = `Stopped ${sec} s at ${km.toFixed(1)} km`;
      }
      const cross = el("line", { y1: T, y2: H - B, class: "cross", visibility: "hidden" }, svg);
      const move = (ev) => {
        const r = svg.getBoundingClientRect();
        const x = (ev.clientX - r.left) * (W / r.width);
        show(Math.min(maxKm, Math.max(0, ((x - L) / (W - L - R)) * maxKm)));
      };
      svg.addEventListener("pointermove", move);
      svg.addEventListener("pointerdown", move);
      panel.appendChild(svg);
      box.appendChild(panel);
      charts.push({ cross, X });
    }
  }

  function show(km) {
    for (const c of charts) {
      c.cross.setAttribute("x1", c.X(km));
      c.cross.setAttribute("x2", c.X(km));
      c.cross.setAttribute("visibility", "visible");
    }
    const part = RIDES.map((r) => {
      const v = speedAt(r.key, km), s = stopAt(r.key, km);
      return `${r.key} ${v === null ? "–" : v.toFixed(0) + " km/h"}${s ? ` (stopped ${s} s nearby)` : ""}`;
    });
    readout.textContent = `${km.toFixed(2)} km · ${part.join(" · ")}`;
  }

  function table(id, head, rows) {
    const t = document.getElementById(id);
    const add = (cells, tag) => {
      const tr = t.insertRow();
      cells.forEach((c, i) => {
        const td = document.createElement(tag);
        td.textContent = c;
        if (i) td.className = "n";
        tr.appendChild(td);
      });
    };
    add(head, "th");
    rows.forEach((r) => add(r, "td"));
  }

  const S = (k) => data[k].summary;
  table("summary", ["", "Outbound", "Return"], [
    ["Mean speed, stops included (km/h)", S("outbound").mean_kmh, S("return").mean_kmh],
    ["Mean speed while moving (km/h)", S("outbound").moving_mean_kmh, S("return").moving_mean_kmh],
    ["Top speed (km/h)", S("outbound").max_kmh, S("return").max_kmh],
    ["Stops of 5 s or more", S("outbound").stops, S("return").stops],
    ["Time stopped (s)", S("outbound").stop_seconds, S("return").stop_seconds],
  ]);
  const bins = [];
  for (let a = 0; a < maxKm; a += 2) {
    const row = [`${a}–${Math.min(a + 2, maxKm).toFixed(a + 2 > maxKm ? 1 : 0)} km`];
    for (const r of RIDES) {
      const v = data[r.key].samples.filter(([s]) => s >= a && s < a + 2).map((s) => s[1]);
      row.push(v.length ? (v.reduce((x, y) => x + y, 0) / v.length).toFixed(1) : "–");
      row.push(data[r.key].stops.filter(([s]) => s >= a && s < a + 2).reduce((x, [, d]) => x + d, 0));
    }
    bins.push(row);
  }
  table("bins", ["Distance", "Out km/h", "Out stopped s", "Back km/h", "Back stopped s"], bins);

  draw();
  let width = box.clientWidth;
  addEventListener("resize", () => { if (box.clientWidth !== width) { width = box.clientWidth; draw(); } });
})();

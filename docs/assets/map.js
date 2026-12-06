// The day's bus rides on a dark map. The colour is the speed.
(async function () {
  const readout = document.getElementById("readout");
  const STYLE = "https://stars.optgeo.org/style/bvmap-koicha-nightsky";
  // slow to fast: dark violet, blue, green, yellow, white-hot
  const RAMP = [[0, "#3b2a6b"], [15, "#2f6fb0"], [30, "#2fa38a"], [45, "#e1d24a"], [60, "#fff3c4"]];
  const OFFSET = 3; // px: outbound to one side, return to the other

  let data;
  try {
    const res = await fetch("data/map-day.json");
    if (!res.ok) throw new Error(res.status);
    data = await res.json();
  } catch (e) {
    readout.textContent = "The data could not be loaded.";
    return;
  }

  const bar = document.createElement("div");
  bar.className = "bar";
  bar.style.background = "linear-gradient(90deg," + RAMP.map(([v, c]) => c + " " + (v / 60) * 100 + "%").join(",") + ")";
  document.getElementById("legend").append("0 km/h", bar, "60 km/h");

  let lo = [Infinity, Infinity], hi = [-Infinity, -Infinity];
  for (const f of data.features) {
    const cs = f.geometry.type === "Point" ? [f.geometry.coordinates] : f.geometry.coordinates;
    for (const [x, y] of cs) { lo = [Math.min(lo[0], x), Math.min(lo[1], y)]; hi = [Math.max(hi[0], x), Math.max(hi[1], y)]; }
  }

  const map = new maplibregl.Map({ container: "map", style: STYLE, bounds: [lo, hi], fitBoundsOptions: { padding: 30 }, hash: true, attributionControl: { compact: true } });
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
  map.on("error", (e) => { if (e && e.error && /style|fetch|Failed/i.test(String(e.error.message))) readout.textContent = "The base map could not be loaded. The line is still shown."; });

  // add the line as soon as the style is ready; do not wait for every base tile,
  // so the line still shows when the base map is slow or partly missing
  map.once("style.load", () => {
    // the long attribution starts folded on a small screen (the page footer has it in full)
    const attrib = document.querySelector(".maplibregl-ctrl-attrib");
    if (attrib) attrib.classList.remove("maplibregl-compact-show");
    map.addSource("day", { type: "geojson", data });
    const color = ["interpolate", ["linear"], ["get", "kmh"], ...RAMP.flatMap(([v, c]) => [v, c])];
    for (const [ride, off] of [["outbound", -OFFSET], ["return", OFFSET]]) {
      map.addLayer({ id: "ride-" + ride, type: "line", source: "day", filter: ["all", ["==", ["get", "kind"], "ride"], ["==", ["get", "ride"], ride]],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": color, "line-width": ["interpolate", ["linear"], ["zoom"], 9, 2, 15, 4], "line-offset": off } });
    }
    // wide invisible lines, so a finger can hit a thin line
    for (const [ride, off] of [["outbound", -OFFSET], ["return", OFFSET]]) {
      map.addLayer({ id: "hit-" + ride, type: "line", source: "day", filter: ["all", ["==", ["get", "kind"], "ride"], ["==", ["get", "ride"], ride]],
        paint: { "line-color": "#000", "line-opacity": 0.01, "line-width": 18, "line-offset": off * 2 } });
    }
    map.addLayer({ id: "stops", type: "circle", source: "day", minzoom: 11.5, filter: ["==", ["get", "kind"], "stop"],
      paint: { "circle-radius": ["interpolate", ["linear"], ["get", "seconds"], 5, 2.5, 60, 6], "circle-color": "#141a17",
        "circle-stroke-width": 2, "circle-stroke-color": ["match", ["get", "ride"], "outbound", "#c98500", "#3987e5"] } });

    const say = (f) => {
      const p = f.properties;
      const side = p.ride === "outbound" ? "Outbound" : "Return";
      readout.textContent = p.kind === "stop"
        ? side + ": stopped for " + p.seconds + " s, at " + p.km.toFixed(1) + " km along the road (outbound axis)"
        : side + ": " + p.kmh.toFixed(0) + " km/h, at " + p.km.toFixed(1) + " km along the road (outbound axis)";
    };
    for (const id of ["hit-outbound", "hit-return", "stops"]) {
      map.on("mousemove", id, (e) => { map.getCanvas().style.cursor = "pointer"; say(e.features[0]); });
      map.on("mouseleave", id, () => { map.getCanvas().style.cursor = ""; });
      map.on("click", id, (e) => say(e.features[0]));
    }
  });
})();

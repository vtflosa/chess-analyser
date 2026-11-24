// Graphique de l'avantage (ECharts) : chances de gain des blancs, points des fautes, clic = coup.

import * as echarts from "../vendor/echarts/echarts.esm.min.js";

const MARKERS = [
  { key: "inaccuracy", name: "Imprécision", color: "#e6b800", symbol: "circle", size: 9 },
  { key: "mistake", name: "Erreur", color: "#e68a00", symbol: "circle", size: 11 },
  { key: "blunder", name: "Gaffe", color: "#df5353", symbol: "circle", size: 13 },
  { key: "missed_capture", name: "Prise manquée", color: "#b065e0", symbol: "diamond", size: 14 },
  { key: "missed_opportunity", name: "Occasion manquée", color: "#3d8be0", symbol: "rect", size: 10 },
];

export function createChart(element, onSelect) {
  const chart = echarts.init(element, null, { renderer: "canvas" });
  let plyCount = 0;
  let labels = [];

  // Clic n'importe où dans le graphique : coup le plus proche.
  chart.getZr().on("click", (event) => {
    if (!plyCount) return;
    const point = chart.convertFromPixel({ gridIndex: 0 }, [event.offsetX, event.offsetY]);
    if (!point) return;
    onSelect(Math.max(0, Math.min(plyCount, Math.round(point[0]))));
  });
  window.addEventListener("resize", () => chart.resize());

  return {
    /** `plies` : coups de la partie ; `analysis` : résultat de analyse_game. */
    render(plies, analysis) {
      plyCount = plies.length;
      labels = ["Départ", ...plies.map((p) => `${p.move_number}${p.is_white ? "." : "..."} ${p.san}`)];
      const wins = analysis.positions.map((p, i) => [i, p.win_white]);
      const markerSeries = MARKERS.map((m) => ({
        name: m.name,
        type: "scatter",
        symbol: m.symbol,
        symbolSize: m.size,
        itemStyle: { color: m.color, borderColor: "#161512", borderWidth: 1 },
        z: 5,
        data: analysis.moves
          .filter((mv) => (m.key.startsWith("missed") ? mv.missed === m.key : mv.category === m.key))
          .map((mv) => [mv.ply, analysis.positions[mv.ply].win_white]),
      }));
      chart.setOption(
        {
          animation: false,
          grid: { left: 8, right: 8, top: 10, bottom: 10, containLabel: false },
          xAxis: { type: "value", min: 0, max: plyCount, show: false },
          yAxis: { type: "value", min: 0, max: 100, show: false },
          tooltip: {
            trigger: "axis",
            axisPointer: { type: "line", lineStyle: { color: "#666" } },
            backgroundColor: "#302e2c",
            borderColor: "#3d3a37",
            textStyle: { color: "#e8e6e3" },
            formatter: (params) => {
              const ply = params[0].data[0];
              return `${labels[ply]}<br>${analysis.positions[ply].eval}`;
            },
          },
          // Deux aires séparées (avantage blanc au-dessus de 50 %, noir en dessous) :
          // `visualMap` plante dans ECharts 6 avec un axe numérique.
          series: [
            {
              type: "line",
              data: wins.map(([x, y]) => [x, Math.max(y, 50)]),
              showSymbol: false,
              silent: true,
              lineStyle: { width: 0 },
              areaStyle: { origin: 50, color: "#d9d6d2", opacity: 0.85 },
              tooltip: { show: false },
            },
            {
              type: "line",
              data: wins.map(([x, y]) => [x, Math.min(y, 50)]),
              showSymbol: false,
              silent: true,
              lineStyle: { width: 0 },
              areaStyle: { origin: 50, color: "#57534e", opacity: 0.85 },
              tooltip: { show: false },
            },
            {
              id: "advantage",
              type: "line",
              data: wins,
              showSymbol: false,
              lineStyle: { width: 1.2, color: "#a7a29c" },
              markLine: {
                silent: true,
                symbol: "none",
                label: { show: false },
                lineStyle: { color: "#3692e7", width: 1.5, type: "solid" },
                data: [{ xAxis: 0 }],
              },
            },
            {
              type: "line",
              data: [
                [0, 50],
                [plyCount, 50],
              ],
              showSymbol: false,
              silent: true,
              lineStyle: { color: "#3d3a37", width: 1, type: "dashed" },
              tooltip: { show: false },
            },
            ...markerSeries,
          ],
        },
        true,
      );
    },
    /** Trait vertical sur le coup affiché. */
    setCurrent(ply) {
      if (!plyCount) return;
      chart.setOption({ series: [{ id: "advantage", markLine: { data: [{ xAxis: ply }] } }] });
    },
    clear() {
      plyCount = 0;
      chart.clear();
    },
    resize() {
      chart.resize();
    },
  };
}

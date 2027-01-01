/* Own icon set. The icons stand still: what moves with the cursor reads as trembling. */
(function () {
  "use strict";
  const P = (d, cls) => `<path d="${d}"${cls ? ` class="${cls}"` : ""}/>`;
  const R = (x, y, w, hh, cls) => `<rect x="${x}" y="${y}" width="${w}" height="${hh}"${cls ? ` class="${cls}"` : ""}/>`;
  const C = (x, y, r, cls) => `<circle cx="${x}" cy="${y}" r="${r}"${cls ? ` class="${cls}"` : ""}/>`;

  const ICONS = {
    home: C(12, 12, 5.5) + '<ellipse cx="12" cy="12" rx="10.4" ry="3.6" transform="rotate(-24)" class="a"/>',
    chat: P("M3 4h18v12H11l-5 4.5V16H3z") + P("M7.5 10h.01", "a dot") + P("M12 10h.01", "a dot") + P("M16.5 10h.01", "a dot"),
    mic: P("M9 4h6v9H9z", "a") + P("M5.5 11v5h13v-5") + P("M12 16v4.5M8.5 20.5h7"),
    model: P("M12 3l9 4.5-9 4.5-9-4.5z", "a") + P("M3 12l9 4.5 9-4.5", "b") + P("M3 16.5L12 21l9-4.5", "c"),
    tools: P("M20.500 7.200a5 5 0 0 1-6.700 5.300L7.300 19.800a2.200 2.200 0 0 1-3.100-3.100l7.300-6.500a5 5 0 0 1 5.300-6.700l-2.700 2.700.5 3.200 3.200.5z"),
    memory: R(4, 3.5, 16, 17) + P("M8 3.5v9l3-2.200 3 2.200v-9", "a") + P("M8 16.500h8"),
    activity: P("M2 12.500h4.500l3-8 5 15 3-7H22", "a"),
    look: P("M12 3s6.500 6.800 6.500 11.200a6.500 6.500 0 0 1-13 0C5.500 9.800 12 3 12 3z", "a") + P("M8.800 14.500a3.200 3.200 0 0 0 3.200 3.200", "b"),
    settings: P("M3 7h18M3 17h18") + R(6, 4.500, 5, 5, "a solid") + R(13, 14.500, 5, 5, "b solid"),
    logs: P("M4 5h9", "a") + P("M4 10h16", "a") + P("M4 15h12", "a") + P("M4 20h7", "a"),
    send: P("M12 20V4.500", "a") + P("M5 11.500l7-7 7 7", "a"),
    stop: R(6, 6, 12, 12, "a fill"),
    plus: P("M12 4v16M4 12h16", "a"),
    search: C(10.500, 10.500, 6.500, "a") + P("M15.500 15.500L21 21", "a"),
    trash: P("M3.500 6.500h17M9 6.500V3.500h6v3", "a") + P("M6 6.500l1 14h10l1-14M10 10.500v6M14 10.500v6"),
    edit: P("M4 20l1-4.500L16.500 4 20 7.500 8.500 19z", "a") + P("M13 20.500h8", "b"),
    copy: R(8, 8, 12.500, 12.500, "a") + P("M16 8V3.500H3.500V16H8"),
    close: P("M5 5l14 14M19 5L5 19", "a"),
    check: P("M4 12.500l5.500 5.500L20.500 6.500", "a"),
    chevron: P("M6 9l6 6 6-6", "a"),
    mail: R(3, 5, 18, 14) + P("M3 6l9 7.500L21 6", "a"),
    weather: C(9, 9, 3.500, "a") + P("M9 2v1.500M2 9h1.500M4 4l1 1M14 4l-1 1", "rays") + P("M8.500 20.500h9a3.700 3.700 0 0 0 .4-7.400 5 5 0 0 0-9.500-.6 4 4 0 0 0 .1 8z", "b"),
    bell: P("M5.500 17.500V11a6.500 6.500 0 0 1 13 0v6.500M3 17.500h18", "a") + P("M10 20.800h4", "b"),
    screen: R(3, 4, 18, 12.500) + P("M8.500 20.500h7M12 16.500v4") + P("M6 8h12", "a"),
    music: P("M9 18V5l11-2v13", "a") + C(6.500, 18, 2.500, "b") + C(17.500, 16, 2.500, "c"),
    cpu: R(6.500, 6.500, 11, 11) + R(10, 10, 4, 4, "a fill") + P("M9.500 2.500v4M14.500 2.500v4M9.500 17.500v4M14.500 17.500v4M2.500 9.500h4M2.500 14.500h4M17.500 9.500h4M17.500 14.500h4", "b"),
    file: P("M5.500 3h8.500l4.500 4.500V21h-13z") + P("M9 12h6M9 16h6", "a"),
    play: P("M7 4.500l12 7.500-12 7.500z", "a"),
    key: C(8, 15.500, 4.500, "a") + P("M11.500 12L20.500 3M16.500 7l3 3", "a"),
    refresh: P("M20 5v5h-5M4 19v-5h5", "a") + P("M19.500 10A8 8 0 0 0 5.500 7M4.500 14a8 8 0 0 0 14 3", "a"),
    arrow: P("M4 12h15.500M13 5.500l6.500 6.500-6.500 6.500", "a"),
    up: P("M6 15l6-6 6 6", "a"), down: P("M6 9l6 6 6-6", "a"),
    telegram: P("M21 4L2.500 11.500l6 2.500L18 7l-7.500 8.500V20l3.200-3.300L18 20z", "a"),
  };

  J.icon = (name) => {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
    svg.classList.add("ico"); svg.dataset.icon = name;
    svg.innerHTML = ICONS[name] || ICONS.home;        // constants from this file only
    return svg;
  };
})();

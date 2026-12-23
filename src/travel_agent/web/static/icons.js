const paths = {
  pin:"M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0ZM15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  copy:"M9 9h12v12H9zM15 6V3H3v12h3",
  download:"M12 3v12m-5-5 5 5 5-5M3 16v5h18v-5",
  stay:"M3 20V5m0 11h18v4M3 12h18v4M7 12V8h4v4m3 0V8h4q3 0 3 4",
  train:"M5 16V6q0-3 3-3h8q3 0 3 3v10H5ZM5 10h14M12 3v7M8 13h.1M16 13h.1M9 16l-4 5m10-5 4 5M8 19h8",
  settings:"M9 4l1-2h4l1 2 2 1 2.5-.2 2 3.5L20 10v4l1.5 1.7-2 3.5L17 19l-2 1-1 2h-4l-1-2-2-1-2.5.2-2-3.5L4 14v-4L2.5 8.3l2-3.5L7 5z M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
  history:"M3 4v5h5M3 9a9 9 0 1 1 0 6M12 7v5l3 2",
  spark:"M10 5Q11 12 18 13Q11 14 10 21Q9 14 2 13Q9 12 10 5ZM19 2v6M16 5h6",
  tune:"M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 1 4 0 2 2 0 1 1-4 0M13 17a2 2 0 1 1 4 0 2 2 0 1 1-4 0",
  compass:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M17 7l-3 7-7 3 3-7z",
  down:"M6 9l6 6 6-6", upload:"M12 16V3M6 9l6-6 6 6M3 15v5h18v-5",
  plus:"M5 12h14M12 5v14", swap:"M3 8h17l-4-4M21 16H4l4 4",
  chat:"M4 19V6Q4 3 7 3h11q3 0 3 3v9q0 3-3 3H9l-5 3zM9 9h7m-7 4h4",
  print:"M6 8V3h12v5M6 17H3V8h18v9h-3M6 14h12v7H6zM17 11h1",
  send:"M12 20V4M5 11l7-7 7 7", close:"M5 5l14 14M19 5 5 19",
  arrow:"M5 19 19 5H7m12 0v12", reset:"M4 4v6h6M4 10a8 8 0 1 1 1 7",
  map:"M3 5l6-2 6 2 6-2v16l-6 2-6-2-6 2zM9 3v16m6-14v16",
  list:"M4 5h1m4 0h11M4 12h1m4 0h11M4 19h1m4 0h11",
};

export function icon(name) {
  return `<svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
}

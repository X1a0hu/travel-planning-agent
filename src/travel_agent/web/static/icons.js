const paths = {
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

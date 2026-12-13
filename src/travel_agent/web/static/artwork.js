/**
 * 山海途研 · 离线分色风景版画。主景和目的地共用松林、飞鸟、帆船与塔楼。
 */

const CITY_THEMES = [
  {
    match: ["南京", "金陵"],
    grad: ["#17364a", "#657a78", "#ec945c"],
    accent: "#F3D3B3",
    subtitle: "金陵梧桐 · 秦淮城垣",
    silhouette: "nanjing",
  },
  {
    match: ["杭州", "西湖", "苏州", "乌镇", "江南"],
    grad: ["#123d46", "#318683", "#8fc6ba"],
    accent: "#E3F2EE",
    subtitle: "烟雨江南 · 湖山画卷",
    silhouette: "jiangnan",
  },
  {
    match: ["青岛", "大连", "厦门", "三亚", "威海", "海口", "烟台"],
    grad: ["#123957", "#3487a5", "#6db3d1"],
    accent: "#FDE7D4",
    subtitle: "山海晴光 · 海岸漫行",
    silhouette: "coast",
  },
  {
    match: ["成都", "重庆", "丽江", "大理", "桂林", "昆明"],
    grad: ["#163f38", "#608559", "#d7b15e"],
    accent: "#F5E9C9",
    subtitle: "巴蜀烟火 · 竹影茶香",
    silhouette: "mountain",
  },
  {
    match: ["北京", "西安", "洛阳", "大同", "开封"],
    grad: ["#3C2A2A", "#7A3F32", "#C98952"],
    accent: "#F8E3CA",
    subtitle: "古都红墙 · 千年风华",
    silhouette: "ancient",
  },
  {
    match: ["上海", "深圳", "香港", "广州"],
    grad: ["#1D334A", "#355C7D", "#C06C62"],
    accent: "#F5D9CE",
    subtitle: "摩登江畔 · 都市寻味",
    silhouette: "skyline",
  },
];

const DEFAULT_THEME = {
  grad: ["#123953", "#247c82", "#a4d3d4"],
  accent: "#F5E4CF",
  subtitle: "山海途研 · 定制旅途志",
  silhouette: "seascape",
};

export function resolveCityTheme(destinations) {
  const joined = Array.isArray(destinations) ? destinations.join(" ") : String(destinations || "");
  for (const theme of CITY_THEMES) {
    if (theme.match.some((city) => joined.includes(city))) {
      return theme;
    }
  }
  return DEFAULT_THEME;
}

function pines(x, y, size) {
  return `<g transform="translate(${x} ${y}) scale(${size})">
    <path d="M-20 0l9-14h-5l9-13h-4l9-18 8 18H3l8 13H7L16 0Z
             M7 1l7-9h-4l6-9h-3l6-13 6 13h-3l6 9h-4l6 9Z"/>
  </g>`;
}

function pagoda(x, y, size) {
  const floors = [0, 1, 2, 3, 4].map(i => `
    <g transform="translate(0 ${i * 16}) scale(${.62 + i * .1})">
      <path d="M-34 -4Q-23 2 -10 -12H10Q23 2 34 -4L21 5H16V17H-16V5H-21Z"/>
      <path d="M-9 6v7M0 6v7M9 6v7" stroke="#ffd699" stroke-width="4"/>
    </g>`).join("");
  return `<g transform="translate(${x} ${y}) scale(${size})">
    <path d="M0 -31L6 0H-6ZM-12 0H12V80H-12Z"/>${floors}
  </g>`;
}

const birds = `<path d="M0 0q11 0 15 7 5-10 15-11m13-15q8-1 12 6 3-8 11-8m-8 33q8-1 11 4 4-6 9-6"
  fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="2.5"/>`;

function sailboat(x, y, size) {
  return `<g transform="translate(${x} ${y}) scale(${size})">
    <path d="M-32 0Q-3 4 32 -1L23 6H-23Z"/>
    <path d="M0 0V-50" stroke="currentColor" stroke-width="2"/>
    <path d="M-2 -48Q-21 -25 -24 -4L-2 -3Z" fill="#df592e"/>
    <path d="M3 -39L23 -6 3 -4Z" fill="#fff6d9"/>
    <path d="M-24 10H18M-11 14H30" stroke="currentColor" opacity=".6" stroke-width="2"/>
  </g>`;
}

function landmark(kind) {
  if (kind === "coast") return `
    <path d="M405 156L413 70H433L442 156Z" fill="#fff8de"/>
    <path d="M409 114H437L435 94H411ZM405 73H441V67H405ZM409 53L423 40L437 53Z" fill="#ab482e"/>
    <path d="M413 66V54H433V66M423 131V151" stroke="#213f46" stroke-width="5" fill="none"/>
    <path d="M309 190L385 152 452 146 491 119 540 138 640 111V190Z"/> `;
  if (kind === "nanjing" || kind === "ancient") return `
    <path d="M270 124H331V88H445V122H534V176H410A22 22 0 0 0 366 176H270Z"/>
    <path d="M315 113Q342 112 366 84H409Q430 110 462 113L446 120H330Z
      M331 81Q358 78 364 54H411Q423 78 447 81L434 87H341Z"/>
    <path d="M357 87V97M372 87V97M387 87V97M402 87V97M417 87V97" stroke="#f6c27e" stroke-width="7"/>
    <path d="M270 129H529" stroke="#eed3ae" stroke-width="3" stroke-dasharray="9 9"/>`;
  if (kind === "mountain") return `
    <path d="M201 173Q321 151 391 122T572 104L640 176Z"/>
    <g stroke="currentColor" stroke-width="5" fill="none">
      <path d="M430 144Q419 90 438 21M450 137Q453 111 493 48M397 147L376 64"/>
    </g>
    ${[0,1,2].map(i => `<path transform="translate(${426+i*18} ${58+i*24})"
      d="M0 0Q-37 -27 -80 -11Q-49 -11 0 0Q-36 -8 -64 20Q-36 13 0 0Q34 -21 82 4Q46 -3 0 0Q42 5 54 34Q19 12 0 0Z"/>`).join("")}`;
  if (kind === "skyline") return `
    <path d="M259 173V115H290V87H309V153H328L335 63H353L363 150H370L385 104V50H390V104L405 150H421V85L444 71V143H463V96H488V171Z"/>
    <circle cx="387" cy="105" r="15"/><circle cx="387" cy="72" r="9"/>
    <path d="M340 74H349M340 86H349M340 98H349M430 94H437M430 107H437" stroke="#fcd69c" stroke-width="4"/>`;
  if (kind === "jiangnan") return `
    ${pagoda(410, 73, 1)}
    ${pines(449, 158, .9)}
    <path d="M329 170Q378 142 418 149T550 120V171Z"/>
    <path d="M174 169Q259 106 349 169M196 152V172M315 152V172" stroke="currentColor" stroke-width="6" fill="none"/>`;
  return `<path d="M310 165Q364 162 411 104L445 134L489 78L558 168Z"/>
    ${pines(408, 163, .9)}${pines(466, 164, 1.2)}`;
}

// 目的地的文字和标识均由外层按钮提供，SVG 不接收任意用户文本。
export function renderDestinationSvg(destinations, uid = "art") {
  const theme = resolveCityTheme(destinations);
  const [ink, ridge, sky] = theme.grad;
  const key = String(uid).replace(/[^a-zA-Z0-9_-]/g, "_");
  const sunX = theme.silhouette === "nanjing" ? 315 : 287;
  return `<svg viewBox="0 0 640 240" preserveAspectRatio="xMidYMid slice"
    xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false" data-theme="${theme.silhouette}">
    <defs>
      <linearGradient id="sky-${key}" x2="0" y2="1">
        <stop stop-color="${sky}"/><stop offset=".63" stop-color="${theme.accent}"/>
        <stop offset="1" stop-color="${ridge}"/>
      </linearGradient>
      <linearGradient id="mist-${key}" x2="0" y2="1">
        <stop stop-color="${ridge}"/><stop offset="1" stop-color="${theme.accent}"/>
      </linearGradient>
    </defs>
    <rect width="640" height="240" fill="url(#sky-${key})"/>
    <circle cx="${sunX}" cy="80" r="41" fill="#fff2c7"/>
    <path d="M224 62h73l-22 3h-96ZM302 83h67l-51 3Z" fill="#fffbed" opacity=".8"/>
    <path d="M0 115L78 65 113 82 169 48 240 109 258 96 311 122 378 92 417 119 558 39 603 62 640 33V165H0Z"
      fill="url(#mist-${key})" opacity=".55"/>
    <path d="M0 93Q70 51 140 114T245 120L306 143 355 117 416 143 510 75 559 97 640 42V167H0Z" fill="url(#mist-${key})"/>
    <path d="M0 156Q84 107 148 137T300 157L326 164H0ZM380 164Q489 160 515 123L590 88 640 109V164Z" fill="${ridge}"/>
    <g color="${ink}" fill="${ink}">
      ${landmark(theme.silhouette)}
      <path d="M0 212Q71 171 170 183L241 191 77 200 179 211 276 240H0ZM640 116L577 138 538 174 395 188 536 193 446 213 348 240H640Z"/>
      ${pines(144, 188, 1.05)}${pines(180, 188, .64)}
      <path d="M640 176L518 192 588 201 491 208 465 240H640ZM0 126L105 169 0 201Z" fill="${ridge}"/>
      <g transform="translate(219 87) scale(.68)">${birds}</g>
      <path d="M202 200h51m-5 20h113m-69-8h53m-2-11h61m-39-15h17m-124-9h74" stroke="#fff9e5" stroke-width="2"/>
      ${sailboat(290, 208, .78)}
    </g>
  </svg>`;
}

// 两侧山势把视线引向中间的水面，标题和描述留在远山上方。
export function renderCover() {
  return `<svg viewBox="0 0 1440 360" preserveAspectRatio="none"
    xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false" color="#123953">
    <defs>
      <linearGradient id="cover-haze" x2="0" y2="1">
        <stop stop-color="#95b9bf"/><stop offset="1" stop-color="#e5eeea"/>
      </linearGradient>
      <linearGradient id="cover-forest" x2="0" y2="1">
        <stop stop-color="#287777"/><stop offset="1" stop-color="#86beb0"/>
      </linearGradient>
      <linearGradient id="cover-tide" x2="0" y2="1">
        <stop stop-color="#d8ede6"/><stop offset=".52" stop-color="#a4d0cd"/>
        <stop offset="1" stop-color="#f6f4ef"/>
      </linearGradient>
    </defs>
    <circle cx="1094" cy="98" r="52" fill="#f58a52"/>
    <path fill="#ffedd6" d="M970 88l133-3 62 4H970ZM1062 111l76-5 83 4Z"/>
    <g transform="translate(307 81) scale(.84)">${birds}</g>
    <path fill="url(#cover-haze)" d="M0 95L65 31 92 49 113 41 157 88 199 73 238 116
      278 99 354 163 395 145 478 195 521 181 603 212 675 198 717 214 775 192 833 210
      914 171 937 178 976 141 1032 165 1086 118 1111 128 1183 60 1219 80 1254 54
      1292 67 1372 6 1440 49V241H0Z"/>
    <path fill="#fffaf1" opacity=".74" d="M0 128L168 114 317 127 86 123ZM1133 132l128-17 179 7v13l-205-9Z"/>
    <path fill="url(#cover-forest)" d="M0 121L66 74 103 108 132 96 158 130 173 124
      Q217 146 262 180L297 151Q367 184 436 206L473 202L604 240H0Z
      M816 240L934 201 969 204 1048 167 1094 184 1157 134 1194 149 1271 90
      1302 115 1378 63 1440 74V240Z"/>
    <path fill="#f8eed5" opacity=".5" d="M174 124l88 56-44-16-23 2ZM1271 90l-56 74 11-31-69 48Z"/>
    <path fill="url(#cover-tide)" d="M0 233H1440V360H0Z"/>
    <path fill="#307380" d="M0 100L95 148 115 145 175 182 261 192 327 218 534 236 318 238H0Z
      M831 238L999 227Q1040 200 1110 204L1209 159 1300 170 1440 61V238Z"/>
    <g fill="#164858">
      ${pines(176, 218, 1.24)}${pines(209, 226, .91)}${pines(262, 225, .58)}
      ${pagoda(1184, 125, 1.08)}
      ${pines(1227, 212, 1.1)}${pines(1144, 217, .82)}
      <path d="M0 137L70 157 114 199 248 225 283 223 420 247 159 250H0Z
        M978 251L1104 219 1191 202 1230 207 1373 135 1440 132V253Z"/>
    </g>
    <path fill="none" stroke="#fff8e7" stroke-width="2"
      d="M300 256h179m18-7h147m-73 17h170m-59-12h54m46-12h99m-19 15h159m-108 12h214m-35-11h141M128 269h289"/>
    <g fill="#123953">
      ${sailboat(495, 264, 1.02)}${sailboat(805, 251, .48)}
      ${pines(39, 216, 2.25)}${pines(106, 239, 1.82)}${pines(151, 270, 1.32)}
      ${pines(1390, 201, 2.35)}${pines(1336, 220, 1.31)}${pines(1298, 251, 1.02)}
      <path d="M0 172L80 207 142 255 217 273 70 286 185 291 332 329H0Z
        M1440 160L1362 196 1280 250 1169 269 1352 276 1260 292 1096 330H1440Z"/>
    </g>
    <path fill="#22626c" d="M0 221L71 254 19 242 55 280 0 301ZM1440 210L1362 253 1419 242 1312 312 1440 296Z"/>
  </svg>`;
}

export function renderLandingContoursSvg() {
  const rings = Array.from({ length: 10 }, (_, i) =>
    `<path transform="translate(${i * 12} ${i * 8})"
      d="M-160 114C32 -94 188 154 364 18S630 -47 678 -144M984 -86Q1090 45 1223 14T1530 118"/>`
  ).join("");
  return `<svg viewBox="0 0 1440 360" preserveAspectRatio="xMidYMin slice"
    xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false">
    <g fill="none" stroke="#c1d3cf">${rings}</g></svg>`;
}

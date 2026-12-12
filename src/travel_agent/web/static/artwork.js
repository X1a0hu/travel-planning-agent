/**
 * 原创离线目的地矢量插画与山河等高线封面（Retina 清晰、零外链图片风险）。
 */

const CITY_THEMES = [
  {
    match: ["南京", "金陵"],
    grad: ["#2C423B", "#526B5C", "#C98556"],
    accent: "#F3D3B3",
    subtitle: "金陵梧桐 · 秦淮城垣",
    silhouette: "nanjing",
  },
  {
    match: ["杭州", "西湖", "苏州", "乌镇", "江南"],
    grad: ["#194A4B", "#3B7A75", "#9EC4B8"],
    accent: "#E3F2EE",
    subtitle: "烟雨江南 · 湖山画卷",
    silhouette: "jiangnan",
  },
  {
    match: ["青岛", "大连", "厦门", "三亚", "威海", "海口", "烟台"],
    grad: ["#16435E", "#2C7394", "#D98A5C"],
    accent: "#FDE7D4",
    subtitle: "山海晴光 · 海岸漫行",
    silhouette: "coast",
  },
  {
    match: ["成都", "重庆", "丽江", "大理", "桂林", "昆明"],
    grad: ["#1F4D3F", "#3F7B5E", "#C69D59"],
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
  grad: ["#0F5C52", "#2D7A6E", "#C88A56"],
  accent: "#F5E4CF",
  subtitle: "山海途研 · 定制旅途志",
  silhouette: "mountain",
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

function silhouetteLayer(kind) {
  if (kind === "nanjing" || kind === "ancient") {
    return `
      <path d="M0 165 Q120 120 260 148 T560 135 T800 155 L800 220 L0 220 Z" fill="rgba(16,25,22,0.22)"/>
      <path d="M0 182 L70 182 L70 164 L92 164 L92 182 L135 182 L152 150 L228 150 L245 182 L310 182 L310 168 L330 168 L330 182 L470 182 L485 156 L515 138 L545 156 L560 182 L800 182 L800 220 L0 220 Z" fill="rgba(16,25,22,0.34)"/>
    `;
  }
  if (kind === "jiangnan") {
    return `
      <path d="M0 158 Q160 105 330 148 T660 132 T800 152 L800 220 L0 220 Z" fill="rgba(12,34,34,0.2)"/>
      <path d="M90 192 Q210 146 330 192" stroke="rgba(255,253,249,0.5)" stroke-width="3" fill="none"/>
      <path d="M0 192 L800 192 L800 220 L0 220 Z" fill="rgba(12,34,34,0.28)"/>
      <path d="M520 175 L540 155 L560 175 Z M530 155 L540 140 L550 155 Z" fill="rgba(12,34,34,0.36)"/>
    `;
  }
  if (kind === "coast") {
    return `
      <circle cx="620" cy="64" r="32" fill="rgba(255,235,205,0.38)"/>
      <path d="M0 166 Q140 138 280 164 T580 158 T800 170 L800 220 L0 220 Z" fill="rgba(13,38,54,0.26)"/>
      <path d="M180 164 L188 112 L202 112 L210 164 Z M184 112 L195 98 L206 112 Z" fill="rgba(255,253,249,0.55)"/>
      <path d="M0 192 Q120 182 240 192 T480 192 T720 192 T800 190" stroke="rgba(255,253,249,0.35)" stroke-width="2" fill="none"/>
    `;
  }
  if (kind === "skyline") {
    return `
      <path d="M0 190 L50 190 L50 140 L85 140 L85 190 L110 190 L110 112 L145 112 L145 190 L195 190 L210 85 L225 190 L270 190 L270 130 L315 130 L315 190 L430 190 L430 118 L470 118 L470 190 L530 190 L530 148 L590 148 L590 190 L800 190 L800 220 L0 220 Z" fill="rgba(15,24,36,0.32)"/>
    `;
  }
  return `
    <path d="M0 162 Q150 96 310 150 T640 120 T800 154 L800 220 L0 220 Z" fill="rgba(14,34,28,0.2)"/>
    <path d="M0 185 Q180 132 390 176 T800 158 L800 220 L0 220 Z" fill="rgba(14,34,28,0.3)"/>
  `;
}

export function renderDestinationSvg(destinations, uid = "art") {
  const theme = resolveCityTheme(destinations);
  const [c1, c2, c3] = theme.grad;
  return `
    <svg viewBox="0 0 800 220" preserveAspectRatio="xMidYMid slice" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
      <defs>
        <linearGradient id="g-${uid}" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="${c1}" />
          <stop offset="58%" stop-color="${c2}" />
          <stop offset="100%" stop-color="${c3}" />
        </linearGradient>
      </defs>
      <rect width="800" height="220" fill="url(#g-${uid})" />
      <g stroke="rgba(255,253,249,0.14)" stroke-width="1" fill="none">
        <path d="M-20 45 Q180 15 360 52 T780 34" />
        <path d="M-20 82 Q210 48 410 88 T820 66" />
        <path d="M-20 118 Q240 84 460 122 T820 98" />
      </g>
      <circle cx="670" cy="56" r="24" fill="${theme.accent}" opacity="0.32" />
      ${silhouetteLayer(theme.silhouette)}
    </svg>
  `;
}

export function renderLandingContoursSvg() {
  return `
    <svg viewBox="0 0 1440 460" preserveAspectRatio="xMidYMin slice" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
      <g fill="none" stroke="#D8D0C1" stroke-width="1">
        <path d="M-60 90 C220 20 480 160 760 92 C1040 24 1240 130 1500 72" />
        <path d="M-60 145 C240 75 500 215 780 148 C1060 80 1260 185 1500 128" />
        <path d="M-60 205 C260 135 520 270 800 205 C1080 140 1280 240 1500 188" />
        <path d="M-60 270 C280 205 540 330 820 268 C1100 206 1300 300 1500 254" />
        <path d="M-60 340 C300 280 560 390 840 335 C1120 280 1320 360 1500 322" />
      </g>
    </svg>
  `;
}

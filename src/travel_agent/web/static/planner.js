import { escapeHtml } from "./escape.js";
import { icon } from "./icons.js?v=4d743eb4c0";

export function compose({ text, origin, destination, date, days, budget, people, prefs }) {
  const cities = origin && destination ? `从${origin}出发去${destination}旅游` :
    destination ? `去${destination}旅游` : origin ? `从${origin}出发` : "";
  const parts = [date, cities, days && `玩 ${days} 天`, budget && `预算 ${budget} 元`,
    people && `${people} 人同行`, prefs.length && "偏好：" + prefs.join("、")].filter(Boolean);
  return parts.length ? parts.join("，") + (text.trim() ? "。补充说明：" + text.trim() : "") : text.trim();
}

const PREFERENCES = ["美食寻味", "老人友好", "亲子慢游", "高性价比", "深度人文", "避开人潮"];

const INSPIRATIONS = [
  {
    image: "nanjing.webp?v=0b85b1cfb1",
    cityKey: "南京",
    title: "南京 · 金陵两日慢行",
    origin: "上海", days: 2, budget: 1500, prefs: ["深度人文", "美食寻味"],
    prompt: "想逛南京博物院和老门东，傍晚去秦淮河散步。",
  },
  {
    image: "hangzhou.webp?v=1d55a87db3",
    cityKey: "杭州",
    title: "杭州 · 烟雨西湖寻茶",
    origin: "上海", days: 3, budget: 1500, prefs: ["美食寻味", "避开人潮"],
    prompt: "想走西湖环线，去龙井村喝茶，尝尝杭帮菜。",
  },
  {
    image: "coast.webp?v=16e7691293",
    cityKey: "青岛",
    title: "青岛与大连 · 看海",
    origin: "上海", destinations: "青岛，大连", days: 5, budget: 4000, prefs: ["老人友好"],
    prompt: "先逛青岛老城，再去大连看海，途中给长辈留足休息时间。",
  },
  {
    image: "xian.webp?v=9b55b9acb6",
    cityKey: "成都",
    title: "西安到成都 · 寻味",
    origin: "西安", days: 3, budget: 2500, prefs: ["美食寻味"],
    prompt: "想早起看大熊猫，下午逛宽窄巷子和老茶馆。",
  },
];

export const REFINE_PROMPTS = [
  { label: "压缩预算", text: "压缩预算" },
  { label: "减少步行", text: "第二天减少步行" },
  { label: "补充雨天备选", text: "如果遇到下雨或大风，请帮我给每一天补充室内替代路线" },
  { label: "增加地道美食", text: "帮我补充更多当地人常去的早餐、小吃和正餐推荐，避免纯网红排队店" },
  { label: "查返程高铁", text: "请帮我补充查询返程当天的 12306 高铁车次与购票建议" },
];


export function setupPlanner(els, notify) {
  const defaults = new Set();
  let selected = new Set();
  let customPreferences = false;
  function read() {
    return {
      text: els.freeformInput.value,
      origin: els.fieldOrigin.value.trim(),
      destination: els.fieldDest.value.trim(),
      date: els.fieldDate.value,
      days: els.fieldDays.value,
      budget: els.fieldBudget.value,
      people: els.fieldPeople.value,
      prefs: [...selected],
    };
  }

  function update() {
    const { origin, destination, date, days, budget, people, prefs } = read();
    els.conditionSummary.textContent = [
      origin && destination ? origin + " → " + destination : origin ? origin + "出发" : destination,
      date, days && days + " 天", budget && budget + " 元", people && people + " 人", ...prefs,
    ].filter(Boolean).join(" · ");
    const invalid = els.landingPlannerForm.querySelector('[aria-invalid="true"]');
    if (invalid?.validity.valid) {
      invalid.removeAttribute("aria-invalid");
      els.inputHint.textContent = "";
    }
  }

  function expand(open) {
    els.conditionsToggle.setAttribute("aria-expanded", open);
    els.tripConditions.hidden = !open;
    els.conditionSummary.hidden = open;
    update();
  }

  function preferences(container, values) {
    container.innerHTML = PREFERENCES.map(pref =>
      `<button type="button" aria-pressed="${values.has(pref)}" data-${container === els.defaults ? "default" : "pref"}="${pref}">${pref}</button>`
    ).join("");
    container.onclick = event => {
      const button = event.target.closest("button");
      if (!button) return;
      const value = button.textContent;
      if (values.has(value)) values.delete(value);
      else values.add(value);
      button.setAttribute("aria-pressed", values.has(value));
      if (container === els.defaults) {
        els.saved.textContent = "已保存偏好，新建行程时生效";
        // An inherited default or whitespace alone does not make this a trip draft.
        if (!customPreferences && !compose({ ...read(), prefs: [] })) {
          selected = new Set(defaults);
          preferences(els.prefChipsRow, selected);
        }
      } else {
        customPreferences = true;
      }
      update();
    };
  }

  els.conditionsToggle.onclick = () => expand(els.tripConditions.hidden);
  els.landingPlannerForm.oninput = update;
  els.landingPlannerForm.addEventListener("invalid", event => {
    const field = event.target;
    if (field !== els.landingPlannerForm.querySelector("input:invalid")) return;
    els.landingPlannerForm.querySelector('[aria-invalid="true"]')?.removeAttribute("aria-invalid");
    field.setAttribute("aria-invalid", "true");
    els.inputHint.textContent = field === els.fieldDays ? "天数须为 1 至 30 的整数，请修改后再开始规划。" :
      field === els.fieldPeople ? "出行人数须为正整数。" :
      field === els.fieldBudget ? "预算须至少为 1 元。" : "请选择有效的出发日期。";
  }, true);
  els.swapCitiesBtn.onclick = () => {
    [els.fieldOrigin.value, els.fieldDest.value] = [els.fieldDest.value, els.fieldOrigin.value];
    update();
  };
  els.inspirationGrid.innerHTML = INSPIRATIONS.map((item, idx) => `
    <button type="button" data-inspiration-idx="${idx}">
      <img src="/static/${item.image}" alt="" width="800" height="550">
      <span class="duration">${item.days} 天</span>
      <span class="idea-copy"><strong>${escapeHtml(item.title)}</strong>
        <small>${item.origin}出发 · 预算 <b>¥${item.budget}</b></small>
      </span>${icon("arrow")}
    </button>`).join("");
  els.inspirationGrid.onclick = event => {
    const button = event.target.closest("button");
    if (!button) return;
    const item = INSPIRATIONS[button.dataset.inspirationIdx];
    els.fieldOrigin.value = item.origin;
    els.fieldDest.value = item.destinations || item.cityKey;
    els.fieldDays.value = item.days;
    els.fieldBudget.value = item.budget;
    els.freeformInput.value = item.prompt;
    customPreferences = true;
    selected = new Set(item.prefs);
    preferences(els.prefChipsRow, selected);
    expand(true);
    els.freeformInput.focus({ preventScroll: true });
    els.landingPlannerForm.scrollIntoView({ block: "center" });
    notify("路线已填入，可继续编辑");
  };
  els.refineChips.innerHTML = REFINE_PROMPTS.map((item, idx) =>
    `<button type="button" data-refine-idx="${idx}">${item.label}</button>`).join("");
  preferences(els.defaults, defaults);
  function reset() {
    els.landingPlannerForm.reset();
    customPreferences = false;
    selected = new Set(defaults);
    preferences(els.prefChipsRow, selected);
    expand(false);
  }
  reset();
  return { reset, query: () => els.landingPlannerForm.reportValidity() ? compose(read()) : null };
}

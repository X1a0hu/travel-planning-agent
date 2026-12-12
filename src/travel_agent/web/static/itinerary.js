/**
 * 从 AI 生成的 Markdown 行程中拆解每日时间轴（Day 1 / Day 2 / 第1天）供右侧画板结构化展示。
 */

const DAY_HEADING_RE = /^(?:#{2,4}\s*|\*\*)?(Day\s*\d+|第\s*[一二三四五六七八九十\d]+\s*天)(?:[\s｜|：:—\-]+(.*))?$/i;
const SLOT_TIME_RE = /^(?:[-*•]\s*)?(?:\*\*)?((?:上午|中午|下午|傍晚|晚上|夜间|清晨|全天|\d{1,2}[:：]\d{2}(?:\s*[—\-–~至]\s*\d{1,2}[:：]\d{2})?)(?:[｜|\s]+[^：:*]+?)?)(?:\*\*)?[：:｜|]\s*(.+)$/;

export function extractDayTimelines(markdownText) {
  const lines = String(markdownText ?? "").replace(/\r\n?/g, "\n").split("\n");
  const days = [];
  let current = null;

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) continue;

    // 遇到后续非日程大板块时收尾当前天
    if (/^#{1,2}\s*(?:预算|特别提示|返程交通|风险提示|住宿|交通方案)/.test(line)) {
      if (current) {
        days.push(current);
        current = null;
      }
      continue;
    }

    const cleanedHeading = line.replace(/\*\*/g, "").trim();
    const dayMatch = cleanedHeading.match(DAY_HEADING_RE);
    if (dayMatch && (line.startsWith("#") || line.startsWith("**") || /^Day\s*\d+/i.test(line))) {
      if (current) days.push(current);
      current = {
        badge: dayMatch[1].replace(/\s+/g, " ").trim(),
        title: (dayMatch[2] || "").replace(/^\s*[:：｜|\-—]+\s*/, "").trim() || "行程安排",
        slots: [],
      };
      continue;
    }

    if (current) {
      if (/^#{1,2}\s+/.test(line) && !DAY_HEADING_RE.test(cleanedHeading)) {
        days.push(current);
        current = null;
        continue;
      }
      const slotMatch = line.match(SLOT_TIME_RE);
      if (slotMatch) {
        current.slots.push({
          time: slotMatch[1].replace(/\*\*/g, "").trim(),
          text: slotMatch[2].trim(),
        });
      } else if (/^[-*•]\s+/.test(line)) {
        current.slots.push({
          time: "贴士",
          text: line.replace(/^[-*•]\s+/, "").trim(),
        });
      } else if (current.slots.length > 0) {
        current.slots[current.slots.length - 1].text += `\n${line}`;
      } else {
        current.slots.push({ time: "概览", text: line });
      }
    }
  }

  if (current) days.push(current);
  return days.filter((d) => d.slots.length > 0);
}

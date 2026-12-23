"""D-05. Exercise the shipped native modules, including real FastAPI SSE framing.

Only the opt-in live browser cases use a QA-provided service. Injected events
and sources cannot establish production model or upstream acceptance.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from travel_agent.config import Settings
from travel_agent.contracts import PlanningResult, SourceCollection
from travel_agent.web import AppRuntime, create_app

STATIC = Path(__file__).resolve().parents[1] / "src/travel_agent/web/static"
WIDTHS = (375, 640, 641, 720, 768, 900, 901, 1199, 1200, 1440)
IMPORTS = """
import assert from 'node:assert/strict';
import {Thread, WorkbenchThread} from './session.js';
import {compose} from './planner.js';
import {validTimeline} from './validation.js';
import {board, details, publicLink} from './itinerary.js';
import {readEvents, subscribe} from './stream.js';
const noop = () => {};
const frame = (r,seq,event,extra={}) => 'id: '+seq+'\\nevent: '+event+'\\ndata: '+
  JSON.stringify({...r.input,seq,...extra})+'\\n\\n';
"""


def js(source, data=None):
    node = shutil.which("node")
    if not node:
        pytest.skip("Native ES module tests require Node 18.19+")
    proc = subprocess.run(
        [node, "--experimental-default-type=module", "--input-type=module", "-e",
         IMPORTS + "const fixture=" + json.dumps(data) + ";\n" + source],
        cwd=STATIC, capture_output=True, text=True, timeout=15,
    )
    assert proc.returncode == 0, proc.stderr


def test_static_module_contract():
    html = (STATIC / "index.html").read_text()
    app = "\n".join(file.read_text() for file in STATIC.glob("*.js"))
    ids = re.findall(r'\bid="(\w+)"', html)
    assert len(ids) == len(set(ids))
    assert set(re.findall(r"\bels\.(\w+)", app)) <= set(ids)
    assert {"historyView", "fieldPeople", "fieldDate", "fieldDays", "freeformInput", "landingUploadBtn", "detailPane"} <= set(ids)
    assert 'role="status"' in html and 'role="alert"' in html
    assert '<details id="trace">' in html
    assert 'min="3" max="20"' in html
    # Avoid cached pre-redesign assets when the same static paths are served by a CDN.
    def version(name):
        return hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:10]

    assert f'type="module" src="/static/app.js?v={version("app.js")}"' in html
    assert f'href="/static/styles.css?v={version("styles.css")}"' in html
    credits = (STATIC / "credits.html").read_text()
    assert f'href="/static/styles.css?v={version("styles.css")}"' in credits
    mark = f'/static/mark.svg?v={version("mark.svg")}'
    assert f'href="{mark}"' in html and f'src="{mark}"' in html
    for module in ("session.js", "itinerary.js", "planner.js", "services.js", "icons.js"):
        assert f'from "./{module}?v={version(module)}"' in (STATIC / "app.js").read_text()
    for importer in ("planner.js", "itinerary.js"):
        assert f'from "./icons.js?v={version("icons.js")}"' in (STATIC / importer).read_text()
    assert f'/static/lake.webp?v={version("lake.webp")}' in html
    for photo in ("coast.webp", "hangzhou.webp", "nanjing.webp", "xian.webp"):
        assert f'"{photo}?v={version(photo)}"' in (STATIC / "planner.js").read_text()
    for photo in ("lake.webp", "coast.webp", "hangzhou.webp", "nanjing.webp", "xian.webp"):
        assert f'/static/{photo}?v={version(photo)}' in credits
    assert 'data-mobile-pane="board"' in html
    for pane, pressed in (("talk", False), ("read", True)):
        tag = re.search(fr'<button [^>]*id="{pane}Btn"[^>]*>', html).group()
        assert ("is-active" in tag) == pressed
        assert f'aria-pressed="{str(pressed).lower()}"' in tag
    order = ["headline", "fieldOrigin", "fieldDest", "fieldDate", "fieldDays", "fieldPeople", "fieldBudget",
             "freeformInput", "conditionsToggle", "tripConditions", "landingSubmitBtn",
             "inspirationTitle", "boardPane", "chatPane", "detailPane"]
    indices = [html.index(f'id="{key}"') for key in order]
    assert indices == sorted(indices)
    assert 'id="fieldDays" type="number" min="1" max="30"' in html
    assert html.count('class="setting-group"') == 4
    for group in ("模型与服务", "规划参数", "默认偏好", "攻略管理"):
        assert group in html
    assert "行序" in html and "mark.svg" in html and "lake.webp" in html
    assert not (STATIC / "artwork.js").exists()
    for file in STATIC.glob("*.js"):
        assert not re.search("extractDayTimelines|research_agent|execute_tools", file.read_text())


def test_split_utf8_crlf_multiline():
    js(r"""
const bytes=new TextEncoder().encode(': ok\r\n\r\nid: 1\r\nevent: planner\r\ndata: {"city":\r\ndata: "杭州"}\r\n\r\n');
const frames=[];
await readEvents(new ReadableStream({start(c){
  for (const b of bytes) c.enqueue(Uint8Array.of(b));
  c.close();
}}), (...args)=>{frames.push(args)});
assert.deepEqual(frames, [[undefined,null,undefined], ['planner',{city:'杭州'},'1']]);
""")


def test_gap_replay_duplicate_eof_and_expiry():
    js("""
const t=new Thread(), r=t.start('上海',4);
const one=frame(r,1,'stage');
await subscribe(t,r,noop,async()=>new Response(one+one+frame(r,3,'done')));
assert.equal(t.state,'interrupted');
assert.equal(t.busy,false);
assert.equal(r.seq,1);
assert.equal(r.log.length,1);
assert.equal(t.start('意外重复',4),null);
await subscribe(t,r,noop,async(url,opts)=>{
  assert.deepEqual(JSON.parse(opts.body),{thread_id:t.id,run_id:r.input.run_id,after_seq:1});
  return new Response(one+frame(r,2,'done',{final_answer:'完成'})+frame(r,3,'error'));
});
assert.equal(t.state,'ready');
assert.equal(t.messages.length,2);
assert.equal(r.seq,2);
await subscribe(t,r,noop,()=>assert.fail('terminal was restarted'));
const next=t.start('改一下',4);
await subscribe(t,next,noop,async()=>new Response(''));
assert.equal(t.state,'interrupted');
await subscribe(t,next,noop,async(url,opts)=>{
  assert.equal(JSON.parse(opts.body).after_seq,0);
  return Response.json({code:'RUN_EXPIRED'},{status:410});
});
assert.equal(t.busy,false);
assert.equal(next.interrupted,false);
assert.equal(t.result.final_answer,'完成');
""")


def test_progress_duplicates_and_terminal_recovery():
    js("""
const a = new Thread('T1'), b = new Thread('T2');
const plan = '上海出发，杭州三日游，预算1500元';
const r = a.start(plan, 4);
const changes = [];
await subscribe(a, r, () => changes.push(r.status), async () => new Response(
  frame(r,1,'stage') + frame(r,1,'stage') + frame(r,2,'planner') +
  frame(r,3,'done',{result_version:'R2',final_answer:'杭州三日'})));
assert.deepEqual(r.log.map(x => x.event), ['stage','planner']);
assert.deepEqual(changes, ['正在提交…','正在规划','已整理旅行需求','已完成']);
assert.equal(a.messages.length, 2);
const other = b.start('青岛', 4);
b.accept(other,'done',{...other.input,seq:1,result_version:'R3'});
const retry = a.start('压缩预算', 4);
await subscribe(a, retry, noop, async () => new Response(frame(retry,1,'stage')));
assert.equal(a.state,'interrupted');
await subscribe(a, retry, noop, async (_,opts) => {
  assert.deepEqual(JSON.parse(opts.body),{thread_id:'T1',run_id:retry.input.run_id,after_seq:1});
  return Response.json({code:'RUN_EXPIRED'},{status:410});
});
assert.match(retry.status,/已过期/);
assert.equal(a.draft,'压缩预算');
assert.equal(a.messages.length,3);
await subscribe(a,retry,noop,()=>assert.fail('expired task resumed'));
assert.equal(a.result.result_version,'R2');
const missing = a.start(a.draft,4);
await subscribe(a,missing,noop,async()=>new Response(frame(missing,1,'stage')+
    frame(missing,2,'error',{code:'MODEL_NOT_CONFIGURED'})));
assert.equal(a.state,'unconfigured');
assert.match(missing.status,/设置/);
assert.equal(a.draft,'压缩预算');
assert.equal(a.result.result_version,'R2');
assert.equal(b.result.result_version,'R3');
assert.equal(b.messages.length,2);
""")


def test_idle_or_heartbeat_only():
    js("""
const timers=new Map();
globalThis.setTimeout=(fn,ms)=>{ const id=Symbol(); timers.set(id,{fn,ms}); return id; };
globalThis.clearTimeout=id=>timers.delete(id);
for (const ms of [45000,125000]) {
  const t=new Thread(), r=t.start('杭州',4);
  let stream;
  const body=new ReadableStream({start(c){stream=c;}});
  const task=subscribe(t,r,noop,async()=>new Response(body));
  const stall=[...timers.keys()].find(k=>timers.get(k).ms===125000);
  if(ms===125000) {
    for(let i=0;i<9;i++) {
      stream.enqueue(new TextEncoder().encode(': keep-alive\\n\\n'));
      await new Promise(resolve=>setImmediate(resolve));
    }
    assert(timers.has(stall));
  }
  [...timers.values()].find(x=>x.ms===ms).fn();
  assert.equal(t.busy,false);
  assert.equal(t.state,'interrupted');
  stream.close();
  await task;
  assert.equal(timers.size,0);
}
""")


def test_model_missing_reset_and_isolation():
    js("""
const a=new Thread('a'), b=new Thread('b');
const first=a.start('去杭州玩三天',4);
await subscribe(a,first,noop,async()=>Response.json({code:'MODEL_NOT_CONFIGURED'},{status:503}));
assert.equal(a.state,'unconfigured');
assert.equal(a.draft,'去杭州玩三天');
assert.equal(a.busy,false);
const r=a.start('上海',4);
b.draft='青岛';
assert.equal(a.accept(r,'done',{...r.input,thread_id:b.id,seq:1}),false);
let release;
const task=subscribe(a,r,noop,()=>new Promise(resolve=>{release=resolve}));
a.beginReset();
release(new Response(frame(r,1,'done',{final_answer:'旧结果'})));
await task;
assert.equal(a.result,null);
assert.equal(a.start('新建',3),null);
assert.equal(b.draft,'青岛');
assert.equal(b.busy,false);
assert.equal(b.result,null);
""")


EVIDENCE = {
    "evidence_id": "w", "source": "service", "transport": "mcp",
    "category": "weather", "target": {"city": "南京"}, "target_date": "2026-12-13",
    "queried_at": "2026-12-12T10:00:00+08:00", "valid_date": None, "kind": "live",
    "status": "error", "data": None,
    "error": {"code": "TIMEOUT", "message": "超时", "retryable": True},
}


def result():
    train = dict(EVIDENCE, evidence_id="t", category="transport", kind="reference",
                 target={"origin": "杭州", "destination": "南京"}, status="ok", error=None,
                 valid_date="2026-12-12", data={"text": "二等座有票", "reference_train": "G1"})
    return {
        "query_mode": "full", "result_version": "v1", "run_id": "r1",
        "trip_request": {"origin": "上海", "destinations": ["杭州", "南京"],
                         "travel_date": "2026-12-13"},
        "final_answer": "## 第99天\n<script>alert()</script>",
        "itinerary": {
            "day_count": 2, "day_count_source": "suggested",
            "budget": {"estimated_total": 1200, "breakdown": {"住宿": None}},
            "days": [{"day_index": 1, "city": "杭州", "date": "2026-12-13",
                      "activities": [{"city": "南京", "title": "<img>", "evidence_ids": ["w"]}],
                      "transport": [{"title": "有票", "evidence_ids": ["t"]}]},
                     {"day_index": 2, "city": "南京", "date": "2026-12-14",
                      "accommodation": {"title": "民宿"}}],
        },
        "sources": {"items": [EVIDENCE, train], "aggregate_status": "partial",
                    "failed_ids": ["w"], "conflicts": []},
    }


def year_end_result(*, budget=0):
    dates = ["2026-12-31", "2027-01-01"]
    data = PlanningResult(
        query_mode="full", final_answer="上海至南京跨年两日游",
        trip_request=dict(origin="上海", destinations=["南京"], travel_days=2, travel_date=dates[0],
                          budget=budget),
        sources=SourceCollection(items=[dict(EVIDENCE, target_date=dates[0])]),
        itinerary=dict(day_count=2, day_count_source="user", days=[
            dict(day_index=i+1, date=day, city="南京", evidence_ids=[] if i else ["w"],
                 activities=[dict(title="南京博物院" if i else "老门东")],
                 transport=[dict(title="乘坐公交")],
                 accommodation=None if i else dict(title="市区住宿"))
            for i, day in enumerate(dates)
        ], budget=dict(currency="CNY", traveler_count=1, estimated_total=800, limit=budget or None,
                       breakdown={"交通": 200, "餐饮": 200, "住宿": 400})),
    )
    return dict(data.model_dump(mode="json"), run_id="R1", result_version="V1")


def test_expired_resume_before_first_frame_keeps_manual_weather_retry():
    js("""
const t = new WorkbenchThread("T1");
const first = t.start("上海到南京跨年两天", 4);
first.input.run_id = "r1";
await subscribe(t, first, noop, async () => new Response(frame(first, 1, "done", fixture)));
assert.equal(t.state, "partial");
const base = t.result, saved = structuredClone(base), weather = base.sources.items[0];
t.selectedDay = 2;
t.pane = "detail";
t.expanded.add("w");
t.scroll.detail = {id:"w", offset:74};
const cut = t.start("压缩预算", 4);
cut.input.run_id = "r2";
const requests = [];
const request = async (_, opts) => {
  requests.push(JSON.parse(opts.body));
  if (requests.length === 1) return new Response("id: 1\\nevent: stage\\n");
  return Response.json({code:"RUN_EXPIRED"}, {status:410});
};
await subscribe(t, cut, noop, request);
assert.equal(t.state, "interrupted");
assert.equal(cut.seq, 0);
assert.deepEqual(requests, [cut.input]);
await subscribe(t, cut, noop, request);
assert(cut.terminal && !cut.interrupted && !t.busy);
assert.equal(cut.code, "RUN_EXPIRED");
assert.equal(t.draft, "压缩预算");
assert.equal(t.result, base);
assert.deepEqual(t.result, saved);
assert.equal(t.result.itinerary.budget.limit, 1500);
assert.equal(t.selectedDay, 2);
assert.equal(t.pane, "detail");
assert(t.expanded.has("w"));
assert.deepEqual(t.scroll.detail, {id:"w", offset:74});
assert(t.canRetry(weather));
assert.match(details(t), /重查天气/);
await subscribe(t, cut, noop, request);
await new Promise(resolve => setImmediate(resolve));
assert.deepEqual(requests, [cut.input, {thread_id:"T1", run_id:"r2", after_seq:0}]);

const retry = t.start("", 4, "w");
assert.deepEqual(retry.input.retry_source, {base_run_id:"r1", base_result_version:"v1", evidence_id:"w"});
t.fail(cut, {code:"RESULT_EXPIRED"}, 410);
assert(!t.accept(cut, "done", {...base, ...cut.input, seq:1, result_version:"late"}));
assert(t.canRetry(weather) && t.result === base && t.run === retry);
await subscribe(t, retry, noop, async (_, opts) => {
  requests.push(JSON.parse(opts.body));
  const item = {...weather, status:"ok", error:null, valid_date:weather.target_date, data:{temperature_max_c:12}};
  return new Response(frame(retry, 1, "done", {base_result_version:"v1", result_version:"v2",
    updated_evidence_id:"w", sources:{items:[item], failed_ids:[], conflicts:[], aggregate_status:"ok"}}));
});
assert.equal(requests.length, 3);
assert.deepEqual(requests[2], retry.input);
assert.equal(t.result.result_version, "v2");
assert.equal(t.result.itinerary, base.itinerary);
assert.equal(t.selectedDay, 2);
""", dict(year_end_result(budget=1500), run_id="r1", result_version="v1"))


def test_explicit_result_failures_take_precedence_over_http_status():
    js("""
for (const code of ["RESULT_EXPIRED", "STALE_RESULT", "THREAD_RESET"]) {
  const t = new WorkbenchThread("T1");
  t.result = fixture;
  const run = t.start("调整行程", 4);
  await subscribe(t, run, noop, async () => Response.json({code}, {status:410}));
  assert.equal(run.code, code);
  assert.equal(t.result, fixture);
  assert(t.expired && !t.canRetry(fixture.sources.items[0]));
  assert.equal(t.start("", 4, "w"), null);
}
""", year_end_result())


def test_timeline_matches_request_cities_days_and_budget():
    js("""
const {trip_request: trip, itinerary: plan} = fixture;
assert(validTimeline(fixture));
for (const city of ["", "   ", "123", "未知", "None", "上@海", null]) {
  assert(!validTimeline({...fixture, trip_request:{...trip, origin:city}}));
  // Even a matching stop cannot validate a placeholder destination.
  const copy = structuredClone(fixture);
  copy.trip_request.destinations.push(city);
  copy.itinerary.days[1].city = city;
  assert(!validTimeline(copy));
}
assert(!validTimeline({...fixture, trip_request:{...trip, destinations:[]}}));
plan.day_count_source = "suggested";
assert(!validTimeline(fixture));
trip.travel_days = 0;
assert(validTimeline(fixture));
plan.day_count_source = "user";
assert(!validTimeline(fixture));
plan.day_count_source = "suggested";
trip.budget = 1500;
assert(!validTimeline(fixture));
plan.budget.limit = 1500;
assert(validTimeline(fixture));
plan.budget.limit = 1200;
assert(!validTimeline(fixture));
trip.budget = 0;
assert(!validTimeline(fixture));
delete plan.budget.limit;
assert(validTimeline(fixture));
""", year_end_result())


def test_timeline_validates_day_and_optional_item_cities():
    js(r"""
const [first, second] = fixture.itinerary.days;
const invalid = ["", "  ", "123", "未知", "待定", "未指定", " Unknown ", "NONE", "null",
                 "南@京", "南=京", "<南京>", "南京\n", 42, false];
for (const city of [...invalid, null]) {
  second.city = city;
  assert(!validTimeline(fixture), JSON.stringify(city));
}
second.city = "南京";
for (const item of [first.activities[0], first.transport[0], first.accommodation]) {
  for (const city of invalid) {
    item.city = city;
    assert(!validTimeline(fixture), item.title + JSON.stringify(city));
  }
  item.evidence_ids = ["w"];
  item.city = null;
  assert(validTimeline(fixture), item.title);
  delete item.city;
  assert(validTimeline(fixture), item.title);
  item.city = " 南京 ";
  assert(validTimeline(fixture), item.title);
  item.city = "苏州";
  assert(!validTimeline(fixture), item.title);
  item.evidence_ids = [];
  assert(validTimeline(fixture), item.title);
}
""", year_end_result())


def test_timeline_requires_nonblank_titles_for_all_item_types():
    js(r"""
const day = fixture.itinerary.days[0];
for (const item of [day.activities[0], day.transport[0], day.accommodation]) {
  const original = item.title;
  for (const title of ["", " \t\n\u3000", "\u0085", null, 1]) {
    item.title = title;
    assert(!validTimeline(fixture), original);
  }
  item.title = " " + original + " ";
  assert(validTimeline(fixture), original);
  item.title = original;
}
""", year_end_result())


def test_timeline_budget_currency_and_traveler_count():
    js("""
const {budget} = fixture.itinerary;
delete budget.currency;
delete budget.traveler_count;
assert(validTimeline(fixture));
for (const currency of [null, "cny", "CN", "CNYX", "CN1", ["CNY"]]) {
  budget.currency = currency;
  assert(!validTimeline(fixture));
}
budget.currency = "USD";
for (const count of [null, 1, 3]) {
  budget.traveler_count = count;
  assert(validTimeline(fixture));
}
for (const count of [-1, 0, 1.5, "2", true]) {
  budget.traveler_count = count;
  assert(!validTimeline(fixture));
}
""", year_end_result())


def test_timeline_amounts_accept_only_nullable_nonnegative_numbers():
    js("""
const {budget, days:[day]} = fixture.itinerary;
for (const [record, key] of [
  [budget, "estimated_total"], [budget.breakdown, "住宿"],
  [day.activities[0], "estimated_cost"], [day.transport[0], "estimated_cost"],
  [day.accommodation, "estimated_cost"],
]) {
  const original = record[key];
  for (const value of [null, 0, 12.5]) {
    record[key] = value;
    assert(validTimeline(fixture), key);
  }
  for (const value of [-50, NaN, Infinity, -Infinity, "50", false, [], {}]) {
    record[key] = value;
    assert(!validTimeline(fixture), key);
  }
  record[key] = original;
}
for (const breakdown of [null, [], "400", 400, {" ": 0}]) {
  budget.breakdown = breakdown;
  assert(!validTimeline(fixture));
}
delete budget.breakdown;
assert(validTimeline(fixture));
""", year_end_result())


def test_timeline_checks_targets_even_for_uncited_sources():
    js("""
const extra = {...fixture.sources.items[0], evidence_id:"extra"};
fixture.sources.items.push(extra);
fixture.sources.failed_ids.push(extra.evidence_id);
const text = {query_mode:"simple", itinerary:null, final_answer:"南京", sources:fixture.sources};
for (const [category, valid, invalid] of [
  ["weather", {city:"南京"}, {place:"南京"}],
  ["transport", {origin:"上海", destination:"南京"}, {origin:"上海"}],
  ["accommodation", {place:"市区住宿"}, {topic:"住宿"}],
  ["destination", {destination:"南京"}, {province:"江苏"}],
  ["knowledge", {topic:"攻略"}, {country:"中国"}],
  ["search", {city:"南京"}, {city:" "}],
  ["calendar", {date:extra.target_date}, {date:"2027-01-01"}],
]) {
  Object.assign(extra, {category, target:valid});
  assert(validTimeline(fixture), category);
  assert(validTimeline(text), category);
  for (const target of [invalid, null, [], {}, "南京", {city:123}]) {
    extra.target = target;
    assert(!validTimeline(fixture), category);
    assert(!validTimeline(text), category);
  }
  delete extra.target;
  assert(!validTimeline(fixture), category);
  assert(!validTimeline(text), category);
}
""", year_end_result())


def test_timeline_source_outcomes_match_data_and_error():
    js("""
const sources = fixture.sources, weather = sources.items[0];
const timeout = weather.error, empty = {code:"EMPTY_RESULT", message:"暂无结果", retryable:false};
const check = (status, data, error, expected) => {
  Object.assign(weather, {status, data, error});
  sources.failed_ids = status === "ok" ? [] : ["w"];
  sources.aggregate_status = status === "ok" ? "ok" : "unavailable";
  assert.equal(validTimeline(fixture), expected, JSON.stringify(weather));
};
for (const data of [0, false, "晴", [1], {temperature_max_c:0}]) check("ok", data, null, true);
for (const data of [null, "", "　 ", [], {}]) check("ok", data, null, false);
check("ok", {temperature_max_c:10}, timeout, false);
check("error", null, timeout, true);
check("empty", null, empty, true);
check("empty", null, timeout, false);
check("error", null, empty, false);
check("unknown", null, timeout, false);
for (const [status, error] of [["error", timeout], ["empty", empty]]) {
  check(status, {}, error, false);
  for (const bad of [null, {}, {...error, message:" "}, {...error, retryable:1}]) {
    check(status, null, bad, false);
  }
}
""", year_end_result())


def test_timeline_source_summary_is_derived_from_current_items():
    js("""
const sources = fixture.sources;
assert(validTimeline(fixture));
for (const status of ["ok", "unavailable", "not_queried", "conflict", null]) {
  assert(!validTimeline({...fixture, sources:{...sources, aggregate_status:status}}));
}
for (const ids of [[], ["t"], ["w","w"], ["w","t"]]) {
  assert(!validTimeline({...fixture, sources:{...sources, failed_ids:ids}}));
}
sources.items.push({...sources.items[0], evidence_id:"extra"});
sources.failed_ids.push("extra");
assert(validTimeline(fixture));
sources.failed_ids.reverse();
assert(!validTimeline(fixture));
sources.failed_ids.reverse();
const train = sources.items[1];
train.data.availability_verified = true;
assert(!validTimeline(fixture));
train.data.availability_verified = false;
assert(validTimeline(fixture));
train.kind = "live";
assert(!validTimeline(fixture));
train.valid_date = train.target_date;
assert(!validTimeline(fixture));
train.data = {presale_status:"not_yet_on_sale"};
assert(!validTimeline(fixture));
train.data = {availability_verified:true, train_number:"G1"};
assert(validTimeline(fixture));
""", result())
    js("""
const sources = fixture.sources;
assert.equal(sources.aggregate_status, "conflict");
assert.deepEqual(sources.failed_ids, ["w"]);
assert(validTimeline(fixture));
sources.aggregate_status = "partial";
assert(!validTimeline(fixture));
const conflicts = sources.conflicts;
sources.conflicts = [];
assert(!validTimeline(fixture));
sources.conflicts = conflicts;
sources.aggregate_status = "conflict";
conflicts[0].values[0].value = 99;
assert(!validTimeline(fixture));
""", browser_result(conflict=True))


def test_timeline_matches_query_mode():
    js("""
assert(!validTimeline({...fixture, itinerary:null}));
assert(!validTimeline({...fixture, query_mode:"clarify", itinerary:null}));
// Isolate the mode check from the prohibition on sources in a clarification.
fixture.sources = {items:[], conflicts:[], failed_ids:[]};
fixture.itinerary.days[0].evidence_ids = [];
assert(validTimeline(fixture));
for (const mode of ["simple", "clarify"]) {
  const answer = {query_mode:mode, itinerary:null, final_answer:"请补充出发地。"};
  assert(validTimeline(answer));
  assert(validTimeline({...answer, sources:{items:[]}}));
  assert(!validTimeline({...fixture, query_mode:mode}));
}
""", year_end_result())


def test_timeline_dates_match_request_and_advance_one_calendar_day():
    js("""
const check = (start, first, second, expected) => {
  const data = structuredClone(fixture);
  data.trip_request.travel_date = start;
  data.itinerary.days[0].date = first;
  data.itinerary.days[1].date = second;
  data.sources.items[0].target_date = first;
  assert.equal(validTimeline(data), expected, JSON.stringify([start,first,second]));
};
check("2026-12-31", "2026-12-31", "2026-12-31", false);
check("2026-12-31", "2026-12-31", "2027-01-02", false);
check("2026-12-30", "2026-12-31", "2027-01-01", false);
check("2026-12-31", "2026-12-31", null, false);
check("2026-12-31", null, null, false);
check("", null, "2027-01-01", false);
check("", "2026-12-31", "2027-01-01", false);
check("2027-02-29", "2027-02-29", "2027-03-02", false);
check("2028-02-28", "2028-02-28", "2028-02-29", true);
check("", null, null, true);
""", year_end_result())


def test_timeline_requires_references_from_the_same_result():
    js("""
for (const part of ["day", "activities", "transport", "accommodation"]) {
  const data = structuredClone(fixture);
  const day = data.itinerary.days[0];
  const record = part === "day" ? day : part === "accommodation" ? day.accommodation : day[part][0];
  record.evidence_ids = ["w"];
  assert(validTimeline(data), part);
  record.evidence_ids = ["w", "absent"];
  assert(!validTimeline(data), part);
  record.evidence_ids = "w";
  assert(!validTimeline(data), part);
}
const missing = structuredClone(fixture);
missing.sources.items = [];
assert(!validTimeline(missing));
assert(validTimeline(fixture));
assert(validTimeline({query_mode:"simple", itinerary:null, final_answer:"建议预留半天游览西湖。"}));
""", year_end_result())


def test_timeline_resolves_city_and_date_for_each_reference():
    js("""
for (const part of ["day", "activities", "transport", "accommodation"]) {
  const data = structuredClone(fixture);
  const [day, next] = data.itinerary.days;
  const weather = data.sources.items[0];
  const record = part === "day" ? day : part === "accommodation" ? day.accommodation : day[part][0];
  day.evidence_ids = [];
  record.evidence_ids = ["w"];
  assert(validTimeline(data), part);
  weather.target_date = next.date;
  assert(!validTimeline(data), part);
  weather.target_date = null;
  weather.valid_date = next.date;
  assert(!validTimeline(data), part);
  weather.valid_date = day.date;
  weather.target.city = "上海";
  assert(!validTimeline(data), part);
  // Another stop makes Shanghai valid for the day, but not for a Nanjing item.
  day.activities.push({city:"上海", title:"外滩"});
  assert.equal(validTimeline(data), part === "day", part);
  if (part !== "day") {
    record.city = "上海";
    assert(validTimeline(data), part);
  }
}
""", year_end_result())
    js("""
const [day, next] = fixture.itinerary.days;
const train = fixture.sources.items.find(item => item.evidence_id === "t");
day.evidence_ids = ["w"];
assert.notEqual(train.valid_date, day.date);
assert(validTimeline(fixture));
train.target_date = next.date;
assert(!validTimeline(fixture));
""", result())


def test_timeline_covers_all_destinations_across_stops_and_transport():
    js("""
const [first, second] = fixture.itinerary.days;
const trip = fixture.trip_request;
trip.destinations.push("苏州", "无锡", "常州");
first.activities.push({title:"园林", city:"苏州"});
first.transport.push({title:"中转", origin:"无锡", destination:"常州"});
second.transport.push({title:"返程", origin:"南京", destination:"上海"});
assert(validTimeline(fixture));
for (const [record, key] of [[first.activities[1],"city"], [first.transport[1],"origin"],
                             [first.transport[1],"destination"]]) {
  const city = record[key];
  delete record[key];
  assert(!validTimeline(fixture), city);
  record[key] = city;
}
fixture.sources.items[0].target.city = "无锡";
assert(!validTimeline(fixture), "a transfer alone cannot locate day-level weather");
fixture.sources.items[0].target.city = "南京";
trip.destinations = "南京";
assert(validTimeline(fixture));
trip.destinations = ["南京", "青岛"];
assert(!validTimeline(fixture));
""", year_end_result())


def test_timeline_requires_one_undisputed_source_supporting_the_item():
    data = year_end_result()
    weather = data["sources"]["items"][0]
    place = dict(weather, category="destination", status="ok", error=None,
                 target={"city": "南京", "place": "老门东"}, valid_date=weather["target_date"])
    disputed = [dict(place, evidence_id=key, data={"distance_km": value})
                for key, value in (("a", 2), ("b", 3))]
    guide = dict(place, evidence_id="guide", category="knowledge", data={"text": "老门东攻略"})
    data["sources"] = SourceCollection(items=[weather, *disputed, guide]).model_dump(mode="json")
    js("""
const day = fixture.itinerary.days[0];
const activity = day.activities[0], stay = day.accommodation;
const guide = fixture.sources.items.find(ref => ref.evidence_id === "guide");
assert.equal(fixture.sources.conflicts.length, 1);
Object.assign(activity, {kind:"live", place:"老门东", evidence_ids:["w", "a", "b"]});
assert(!validTimeline(fixture));
activity.evidence_ids.push("guide");
assert(validTimeline(fixture));
guide.valid_date = null;
assert(!validTimeline(fixture));
guide.valid_date = day.date;
guide.target.place = "南京博物院";
assert(!validTimeline(fixture));
guide.target = {destination:"上海"};
assert(!validTimeline(fixture));
guide.target = {place:activity.title};
for (const category of ["destination", "search", "knowledge"]) {
  guide.category = category;
  assert(validTimeline(fixture), category);
}
guide.category = "accommodation";
assert(!validTimeline(fixture));
activity.kind = "generated";
Object.assign(stay, {kind:"live", address:"中山路", evidence_ids:["guide"]});
assert(!validTimeline(fixture));
guide.target = {place:stay.address};
assert(validTimeline(fixture));
guide.target = {city:day.city};
assert(validTimeline(fixture));
stay.kind = "reference";
assert(!validTimeline(fixture));
guide.kind = "reference";
assert(validTimeline(fixture));
stay.evidence_ids = [];
assert(!validTimeline(fixture));
""", data)


def test_timeline_reference_train_matches_route_or_local_city():
    js("""
const first = fixture.itinerary.days[0];
const leg = first.transport[0], train = fixture.sources.items[1];
leg.kind = "reference";
assert.notEqual(train.valid_date, first.date);
assert(validTimeline(fixture));
train.target.origin = "上海";
assert(!validTimeline(fixture));
leg.origin = "上海";
assert(!validTimeline(fixture));
leg.destination = "南京";
assert(validTimeline(fixture));
leg.destination = "苏州";
assert(!validTimeline(fixture));
leg.destination = "南京";
leg.origin = "杭州";
assert(!validTimeline(fixture));
leg.origin = "上海";
Object.assign(train, {status:"error", data:null, error:fixture.sources.items[0].error});
fixture.sources.failed_ids.push("t");
fixture.sources.aggregate_status = "unavailable";
assert(!validTimeline(fixture));
leg.kind = "generated";
assert(validTimeline(fixture));
""", result())


def test_year_end_itinerary_and_text_answer():
    js(r"""
const t = new Thread("T1");
t.result = fixture;
assert(validTimeline(fixture));
const html = board(t), info = details(t);
assert.match(html, /行程概览 · 2 天.*上海 → 南京.*CNY 800/s);
for (const [i,date,title] of [[1,"2026-12-31","老门东"],[2,"2027-01-01","南京博物院"]]) {
  const tab = html.split('data-select-day="'+i+'"')[1].split("</button>")[0];
  assert(tab.includes(date));
  const day = html.split('data-day="'+i+'"')[1].split("</section>")[0];
  for(const text of [date, title, "乘坐公交"]) assert(day.includes(text),text);
  assert.equal(day.includes("市区住宿"), i === 1);
  assert.equal(day.includes('data-slot="住宿"'), i === 1);
}
assert.match(html, /data-source="w".*天气待确认/s);
assert.match(info, /CNY 800.*交通 <span>CNY 200.*餐饮 <span>CNY 200.*住宿 <span>CNY 400/s);
const invalid = structuredClone(fixture);
invalid.itinerary.days.pop();
assert(!validTimeline(invalid));
const r = t.start("修改", 10);
t.accept(r, "error", {...r.input, seq:1, code:"INVALID_ITINERARY", error:"行程结构无效"});
assert.equal(r.code,"INVALID_ITINERARY");
assert.equal(t.result,fixture);
assert.equal(board(t),html);
const text = t.start("游览西湖",10);
t.accept(text,"done",{...text.input,seq:1,query_mode:"simple",itinerary:null,
  final_answer:"建议预留半天游览西湖。"});
assert.match(board(t),/建议预留半天游览西湖。/);
assert.doesNotMatch(board(t),/data-day=|timeline-slot|data-select-day/);
""", year_end_result())


@pytest.mark.parametrize(("field", "expected"), [
    ("base_result_version", "STALE_RESULT"),
    ("updated_evidence_id", "STALE_RESULT"),
    ("category", "INVALID_RESPONSE"),
    ("city", "INVALID_RESPONSE"),
    ("target_date", "INVALID_RESPONSE"),
])
def test_retry_single_mismatch_protects_reading(field, expected):
    js("""
const [base, field, expected] = fixture;
const t = new Thread("T1");
t.result = base;
t.selectedDay = 2;
t.scroll.board = {id:"day2-place1", offset:74, top:640};
const snapshot = structuredClone({result:t.result, scroll:t.scroll});
const r = t.start("",10,"w");
const data = {...structuredClone(base), ...r.input, seq:1, base_result_version:"V1",
  result_version:"V2", updated_evidence_id:"w"};
const item = data.sources.items[0];
Object.assign(item,{status:"ok",error:null,data:{temperature_max_c:21},valid_date:item.target_date});
Object.assign(data.sources,{aggregate_status:"ok",failed_ids:[]});
const control = new Thread("T1");
control.result = structuredClone(base);
control.merge(r, structuredClone(data));
assert.equal(control.result.result_version,"V2");
assert.match(board(control), /21°C/);
if(field==="city") item.target.city="杭州";
else if(field==="category") item.category="destination";
else if(field==="target_date") item.target_date="2027-01-01";
else if(field==="base_result_version") data.base_result_version="V0";
else data.updated_evidence_id="w2";
assert(t.accept(r,"done",data));
assert.equal(r.code,expected);
assert.equal(t.result,base);
assert.equal(t.result.result_version,"V1");
assert.deepEqual(t.result.itinerary,snapshot.result.itinerary);
assert.deepEqual(t.result.sources,snapshot.result.sources);
assert.deepEqual(t.scroll,snapshot.scroll);
assert.equal(t.selectedDay,2);
assert.doesNotMatch(board(t), /21°C/);
""", [year_end_result(), field, expected])


@pytest.mark.parametrize("defect", ["object", "null_item", "empty_data", "duplicate_id", "wrong_summary"])
def test_malformed_retry_is_terminal_and_preserves_last_result(defect):
    js("""
const [base, defect] = fixture;
const t = new Thread("T1");
t.result = base;
t.draft = "继续修改";
t.selectedDay = 2;
t.scroll.board = {id:"day2-place1", offset:74};
const before = structuredClone(base);
const r = t.start("", 10, "w");
const item = {...base.sources.items[0], status:"ok", error:null,
  valid_date:"2026-12-31", data:{temperature_max_c:21}};
const sources = {items:[item], failed_ids:[], conflicts:[], aggregate_status:"ok"};
if (defect === "object") sources.items = {};
if (defect === "null_item") sources.items = [null];
if (defect === "empty_data") item.data = {};
if (defect === "duplicate_id") sources.items.push(item);
if (defect === "wrong_summary") sources.aggregate_status = "unavailable";
const response = frame(r, 1, "done", {sources, base_result_version:"V1",
  updated_evidence_id:"w", result_version:"V2"});
await subscribe(t,r,noop,async()=>new Response(response));
assert(r.terminal && !r.interrupted && !t.busy);
assert.equal(r.code, "INVALID_RESPONSE");
assert.equal(r.seq, 1);
assert.equal(t.result, base);
assert.deepEqual(t.result, before);
assert.equal(t.selectedDay, 2);
assert.equal(t.draft, "继续修改");
assert.deepEqual(t.scroll.board, {id:"day2-place1", offset:74});
await subscribe(t,r,noop,()=>assert.fail("a bad terminal frame must not be replayed"));
""", [year_end_result(), defect])


def test_retry_late_response_cannot_roll_back_success():
    js("""
const t = new Thread("T1");
t.result = fixture;
t.selectedDay = 2;
t.scroll.board = {id:"day2-place1", offset:74};
const r = t.start("",10,"w");
const data = {...structuredClone(fixture), ...r.input, seq:1, base_result_version:"V1",
  result_version:"V2", updated_evidence_id:"w"};
Object.assign(data.sources.items[0], {status:"ok",error:null,data:{temperature_max_c:21},
  valid_date:"2026-12-31"});
Object.assign(data.sources,{aggregate_status:"ok",failed_ids:[]});
// Thread.start serializes submissions. Simulate an already in-flight response
// winning the race at the merge boundary while r still refers to V1.
const earlier = structuredClone(r);
earlier.input.run_id="winner";
t.merge(earlier,{...structuredClone(data),run_id:"winner"});
assert.equal(t.result.result_version,"V2");
assert.equal(t.result.itinerary,fixture.itinerary);
const winner = structuredClone(t.result);
data.result_version="late";
data.sources.items[0].data.temperature_max_c=12;
t.accept(r,"done",data);
assert.equal(r.code,"STALE_RESULT");
assert.deepEqual(t.result,winner);
assert.equal(t.selectedDay,2);
assert.deepEqual(t.scroll.board,{id:"day2-place1",offset:74});
assert.match(board(t),/21°C/);
assert.doesNotMatch(board(t),/12°C/);
""", year_end_result())


def test_retry_version_checks_precede_content_validation():
    js("""
for (const key of ["base_run_id", "base_result_version", "updated_evidence_id", "result_version"]) {
  const t = new Thread("T1");
  t.result = fixture;
  const r = t.start("",10,"w");
  const bad = {...r.input, seq:1, result_version:"V2", base_result_version:"V1",
    updated_evidence_id:"w", sources:{items:[]}};
  if(key === "base_run_id") r.input.retry_source.base_run_id = "R0";
  else bad[key] = key === "result_version" ? "V1" : "mismatch";
  assert(t.accept(r,"done",bad));
  assert.equal(r.code,"STALE_RESULT");
  assert.equal(t.result,fixture);
}
""", year_end_result())


def test_render_sources_reference_conflict_unavailable_and_legacy():
    js("""
const t=new Thread();
t.result=fixture;
const html=board(t)+details(t);
for(const text of ['南京','天气待确认','重查天气','参考车次','民宿','待估算','建议','生成建议','&lt;img&gt;'])
  assert(html.includes(text),text);
assert(!/第99天|有票|<img>/.test(html));
assert.match(html, /预算总览.*分类费用.*住宿 <span>待估算.*资料来源/s);
assert.match(html, /目标日余票未核实/);
assert.match(html, /费用 · 待估算/);
assert.doesNotMatch(html, /CNY 0/);
assert.match(html, /class="route-strip"[^>]*>.*&lt;img&gt;/s);
assert.equal(publicLink('javascript:alert(1)'),'');
assert.equal(publicLink('https://a:b@example.org/'),'');
assert.match(publicLink('https://example.org/'),/noopener noreferrer/);
const s=fixture.sources;
const w=s.items[0];
w.error={code:'AUTH_FAILED',retryable:false};
assert(!details(t).includes('data-retry'));
s.aggregate_status='unavailable';
s.items=[w];
assert.match(board(t),/当前信息无法核实/);
s.aggregate_status='conflict';
const peers=['A','B'].map((source,i)=>({...w,source,status:'ok',target:{city:'杭州'},
  evidence_id:source,data:{temperature_max_c:12+i*6}}));
s.items.push(...peers);
s.conflicts=[{category:'weather',target:{city:'杭州'},valid_date:w.target_date,field:'temperature_max_c',
  values:[{evidence_id:'A',value:12},{evidence_id:'B',value:18}]}];
assert.match(details(t),/A · 最高 12°C.*B · 最高 18°C/s);
assert.match(details(t),/南京.*天气待确认/s);
t.result={final_answer:fixture.final_answer};
assert(!board(t).includes('data-day='));
assert.match(board(t),/第99天.*&lt;script&gt;/s);
""", result())


def test_retry_timeout_stale_and_target_mismatch():
    js("""
const t=new Thread();
t.result=fixture;
t.selectedDay=2;
t.draft='草稿';
t.scroll.board={top:640};
const first=t.start('',4,'w');
assert.equal(t.start('',4,'w'),null);
await subscribe(t,first,noop,async()=>new Response(frame(first,1,'error',{code:'TIMEOUT',retryable:true})));
assert.equal(t.result,fixture);
assert.equal(t.busy,false);
assert.match(details(t),/重查天气/);
const next=t.start('',4,'w');
const late={...fixture,...next.input,seq:1,result_version:'v2',updated_evidence_id:'w',base_result_version:'v1'};
t.result={...fixture,result_version:'v3'};
t.accept(next,'done',late);
assert.equal(next.code,'STALE_RESULT');
assert.equal(t.result.result_version,'v3');
assert(t.canRetry(fixture.sources.items[0]));
const mismatch=t.start('',4,'w');
t.accept(mismatch,'done',{...late,...mismatch.input,base_result_version:'v3'});
assert.equal(mismatch.code,'INVALID_RESPONSE');
assert.equal(t.result.result_version,'v3');
assert.equal(t.selectedDay,2);
assert.equal(t.scroll.board.top,640);
assert.equal(t.draft,'草稿');
const expired=t.start('',4,'w');
t.fail(expired,{code:'RESULT_EXPIRED'},410);
assert(!details(t).includes('data-retry'));
""", result())


def test_valid_replacement_for_different_city_is_rejected():
    js("""
const t=new Thread('T1');
t.result=fixture;
t.selectedDay=2;
t.scroll.board={id:'day2-place1',offset:74};
assert.match(board(t), /data-anchor="day2-place1"/);
const r=t.start('',4,'w');
const response=structuredClone(fixture);
Object.assign(response,r.input,{base_result_version:'v1',result_version:'v2',updated_evidence_id:'w',seq:1});
Object.assign(response.sources.items[0],{target:{city:'青岛'},error:null,data:{temperature_max_c:21},
    status:'ok',valid_date:'2026-12-13'});
response.sources.failed_ids=[];
t.accept(r,'done',response);
assert.equal(r.code,'INVALID_RESPONSE');
assert.equal(t.result,fixture);
assert.equal(t.selectedDay,2);
assert.equal(t.scroll.board.offset,74);
assert.doesNotMatch(board(t), /21°C/);
""", browser_result())


async def test_fastapi_stream_resume_and_retry(tmp_path):
    """Send real create, resume and retry requests, then consume their wire bytes in JS."""
    calls = []

    async def stream(graph, message, **kwargs):
        calls.append(message)
        yield "stage", {"stage": "planner"}
        yield "done", result()

    async def retry(graph, item, *, deadline):
        calls.append(item["evidence_id"])
        return dict(item, status="ok", valid_date=item["target_date"], error=None,
                    data={"temperature_max_c": 12})

    rt = AppRuntime(
        settings=Settings(_env_file=None, openai_api_key="", embedding_model="",
                          travel_docs_dir=str(tmp_path)),
        graph=object(), manager=Mock(initialize=AsyncMock(), aclose=AsyncMock()),
        event_stream=stream, retry_source=retry,
    )
    app = create_app(rt)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://workbench"
    ) as client:
        for asset in ["app", "session", "stream", "itinerary", "escape", "icons", "validation", "services", "planner"]:
            assert (await client.get(f"/static/{asset}.js")).status_code == 200
        url = "/api/chat/stream"
        ids = {"thread_id": "t1", "run_id": "r1"}
        create = await client.post(url, json=dict(ids, message="杭州", max_research_steps=4))
        resume = await client.post(url, json=dict(ids, after_seq=1))
        version = json.loads(resume.text.split("data: ")[1])["result_version"]
        query = dict(thread_id="t1", run_id="r2", message="重查天气", retry_source=dict(
            base_run_id="r1", base_result_version=version, evidence_id="w"))
        updated = await client.post(url, json=query)
        assert updated.status_code == 200
        assert (await client.post(url, json=query)).content == updated.content
        assert calls == ["杭州", "w"]

    js("""
const [create,resume,updated,query]=fixture;
const t=new Thread('t1'), r=t.start('杭州',4);
r.input.run_id='r1';
await subscribe(t,r,noop,async()=>new Response(create.split('\\n\\n')[0]+'\\n\\n'));
assert.equal(t.state,'interrupted');
await subscribe(t,r,noop,async()=>new Response(resume));
assert.equal(t.state,'partial');
const v1=t.result;
const retry=t.start('',4,'w');
assert.notEqual(retry.input.run_id,'r1');
retry.input.run_id='r2';
t.selectedDay=2;
await subscribe(t,retry,noop,async(url,opts)=>{
  assert.deepEqual(JSON.parse(opts.body),query);
  return new Response(updated);
});
assert.equal(t.state,'ready');
assert.equal(t.result.itinerary,v1.itinerary);
assert.equal(t.result.sources.items[1],v1.sources.items[1]);
assert.equal(t.selectedDay,2);
assert.equal(t.messages.length,2);
assert.equal(t.result.run_id,'r2');
assert.notEqual(t.result.result_version,v1.result_version);
assert.match(board(t),/12°C/);
assert(!details(t).includes('data-retry'));
""", [create.text, resume.text, updated.text, query])


def browser_result(*, conflict=False):
    """Put two links to one forecast on a day long enough to scroll at every width."""
    data = result()
    first, second = data["itinerary"]["days"]
    data["trip_request"]["travel_date"] = "2026-12-12"
    second.update(date=first["date"], evidence_ids=["w"], transport=first.pop("transport"),
                  activities=[{"title": "抵达南京", "evidence_ids": ["w"]}] +
                  [{"title": f"步行路线 {i}"} for i in range(12)])
    first.update(date="2026-12-12", activities=[{"title": "漫步西湖"}])
    items = data["sources"]["items"]
    if conflict:
        first["evidence_ids"] = ["A", "B"]
        for source, high in (("A", 12), ("B", 18)):
            items.append(dict(EVIDENCE, evidence_id=source, source=source, status="ok", error=None,
                              target={"city": first["city"]}, target_date=first["date"],
                              valid_date=first["date"], data={"temperature_max_c": high,
                                                             "temperature_min_c": 6}))
        items.append(dict(items[1], evidence_id="rail", source="rail", kind="live",
                          valid_date=second["date"], data={"duration_minutes": 75}))
        second["transport"].append({"title": "杭州至南京", "origin": "杭州", "destination": "南京",
                                    "kind": "live", "evidence_ids": ["rail"]})
        data["sources"] = SourceCollection(items=items).model_dump(mode="json")
    else:
        items[0] = dict(EVIDENCE, url="https://example.org/weather")
    return data


def test_disputed_fields_preserve_agreement_timeout_and_transport():
    data = browser_result(conflict=True)
    items = data["sources"]["items"]
    forecasts = [item for item in items if item["evidence_id"] in ("A", "B")]
    for item, speed in zip(forecasts, (8, 11), strict=True):
        item["data"].update(wind_speed=speed, units={"wind_speed": "m/s"}, precipitation_mm=0)
    data["sources"] = SourceCollection(items=items).model_dump(mode="json")
    js("""
const t = new Thread();
t.result = fixture;
const timeline = board(t), drawer = details(t);
for (const html of [timeline, drawer]) {
  assert.equal(html.split('最低 6°C').length - 1, 2);
  assert.equal(html.split('降水 0mm').length - 1, 2);
  assert.match(html, /南京.*天气待确认/s);
  assert.match(html, /参考车次/);
  assert.match(html, /用时 75分钟/);
}
assert.match(drawer, /A · 最高 12°C.*B · 最高 18°C/s);
assert(drawer.includes('A · wind_speed 8 m/s'));
assert(drawer.includes('B · wind_speed 11 m/s'));
assert.match(drawer, /TIMEOUT.*重查天气/s);
assert.match(drawer, /G1/);
assert.doesNotMatch(timeline, /最高 (12|18)°C/);
assert.doesNotMatch(drawer.slice(drawer.indexOf('data-evidence-id=')), /最高 (12|18)°C|wind_speed (8|11)/);
""", data)


async def switch_back(page, thread_id):
    await page.click("#sessionsBtn")
    await page.click(f'[data-select-thread="{thread_id}"]')
    assert await page.get_attribute("#studioView", "data-thread-id") == thread_id
    assert not await page.is_visible("#historyView")


async def submit_turn(page, selector, message):
    previous = await page.get_attribute("#studioView", "data-result-version")
    await page.fill(selector, message)
    await page.press(selector, "Enter")
    await page.wait_for_function(
        """previous => {
            const view = document.querySelector('#studioView').dataset;
            return ['error', 'interrupted'].includes(view.runState) ||
                (view.runState === 'done' && view.resultVersion && view.resultVersion !== previous);
        }""", arg=previous, timeout=300_000,
    )
    assert await page.get_attribute("#studioView", "data-run-state") == "done"
    assert await page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


@pytest.mark.parametrize("width", [375, 768, 1440])
async def test_live_workbench(width):
    """Opt in only with an isolated QA service authorized for uploads and real model calls."""
    port = os.getenv("TRAVEL_WORKBENCH_QA_PORT")
    if not port:
        pytest.skip("No isolated live workbench port provided by QA")
    from decimal import Decimal
    from playwright.async_api import async_playwright, expect

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport={"width": width, "height": 850}, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(f"http://127.0.0.1:{int(port)}/")
        async with page.expect_file_chooser() as chooser:
            await page.click("#landingUploadBtn")
        await (await chooser.value).set_files({
            "name": "杭州.md", "mimeType": "text/markdown", "buffer": "杭州西湖步行攻略".encode(),
        })
        await expect(page.locator("#landingUploadStatus")).to_contain_text("已导入", timeout=100_000)
        await submit_turn(page, "#freeformInput", "去杭州玩三天")
        assert await page.get_attribute("#studioView", "data-state") == "clarify"
        assert "出发" in await page.inner_text("#chatMessages")
        thread_id = await page.get_attribute("#studioView", "data-thread-id")
        totals = []
        for turn in ("上海", "压缩预算"):
            await submit_turn(page, "#followupInput", turn)
            assert await page.get_attribute("#studioView", "data-thread-id") == thread_id
            if width <= 900:
                await page.click("#readBtn")
            assert await page.locator("#boardContent [data-day]:visible").count() == 3
            title = await page.inner_text("#boardContent h2")
            assert "上海" in title and "杭州" in title
            await page.click('[data-select-day="2"]')
            await page.click("#detailsBtn")
            amount = await page.inner_text('#detailContent [data-anchor="budget"] strong')
            currency, value = amount.split()
            totals.append((currency, Decimal(value.replace(",", ""))))
            await page.keyboard.press("Escape")
            assert await page.evaluate("document.activeElement.id") == "detailsBtn"
            assert not await page.is_visible("#detailPane")
            if width <= 900:
                await page.click("#talkBtn")
        assert totals[0][0] == totals[1][0] and totals[1][1] < totals[0][1]
        await page.fill("#followupInput", "保留第二天的安排")
        if width <= 900:
            await page.click("#readBtn")
        version = await page.get_attribute("#studioView", "data-result-version")
        await page.click("#newTripBtn")
        await submit_turn(page, "#freeformInput", "青岛有哪些景点")
        assert await page.get_attribute("#studioView", "data-thread-id") != thread_id
        await switch_back(page, thread_id)
        assert await page.get_attribute("#studioView", "data-result-version") == version
        assert await page.is_visible('[data-select-day="2"][aria-selected="true"]')
        if width <= 900:
            await page.click("#talkBtn")
        assert await page.input_value("#followupInput") == "保留第二天的安排"
        assert errors == []
        await browser.close()


async def check_panes(page, width, pane, *, expanded=False, settings=False):
    await page.wait_for_function(
        """([width, pane, expanded, settings]) => {
            const dialog = expanded && width < 1200;
            const root = document.getElementById('studioView');
            if (root.dataset.mobilePane !== pane || root.inert !== settings ||
                getComputedStyle(root).gridTemplateColumns.split(' ').length !==
                    (expanded && width >= 1200 ? 3 : width > 900 ? 2 : 1)) return false;
            const details = document.getElementById('detailPane');
            if (!!details.clientWidth !== expanded || details.inert !== (settings || !expanded) ||
                document.getElementById('detailsBtn').getAttribute('aria-expanded') !== String(expanded) ||
                (dialog && !details.contains(document.activeElement))) return false;
            return ['chat', 'board'].every(name => {
                const panel = document.getElementById(name + 'Pane');
                const button = root.querySelector('[aria-controls="' + panel.id + '"]');
                const selected = name === pane;
                const accessible = width > 900 || selected;
                const visible = name === 'board' || accessible;
                return !!panel.clientWidth === visible && panel.inert === (!accessible || dialog || settings) &&
                    button.classList.contains('is-active') === selected &&
                    button.getAttribute('aria-pressed') === String(selected);
            });
        }""", arg=[width, pane, expanded, settings], timeout=3000,
    )


async def measure_layout(page, width, phase):
    boxes = await page.evaluate("""async () => {
        await document.fonts.ready;
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        return ['chatPane','boardPane','detailPane'].map(id => {
            const el = document.getElementById(id);
            const {left, right, width} = el.getBoundingClientRect();
            return {left, right, width, overflow: el.scrollWidth > el.clientWidth};
        });
    }""")
    assert await page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert all(not box["overflow"] for box in boxes)
    chat, board, detail = boxes
    if phase == "open":
        assert 0 < detail["width"] <= width
        assert await page.get_attribute("#detailPane", "role") == ("dialog" if width < 1200 else "complementary")
        await page.locator("#closeDetailsBtn").click(trial=True)
        if width >= 1200:
            assert chat["width"] > 0 and board["width"] > 0
            assert board["right"] <= chat["left"] < chat["right"] <= detail["left"] < detail["right"] <= width
            await page.locator("#followupInput").click(trial=True)
            await page.locator("#detailsBtn").click(trial=True)
    elif width > 900:
        a, r = chat["width"], board["width"]
        assert a > 0 and r > 0 and detail["width"] == 0
        ratio = a / (a + r)
        print(f"{width}px {phase} A={a} R={r} A/(A+R)={ratio}")
        assert 0.30 <= ratio <= 0.36


async def test_browser_workbench(tmp_path):
    """Exercise Chromium against the ASGI app with a controlled cut after frame 1."""
    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    from urllib.parse import urlsplit

    messages, retries, payloads = [], [], []

    async def stream(graph, message, **kwargs):
        messages.append(message)
        yield "stage", {"stage": "planner"}
        yield "done", browser_result(conflict=message == "青岛")

    async def lookup(graph, item, *, deadline):
        retries.append(item["evidence_id"])
        return dict(item, status="ok", valid_date=item["target_date"], error=None,
                    data={"temperature_max_c": 12})

    runtime = AppRuntime(
        settings=Settings(_env_file=None, openai_api_key="", embedding_model="",
                          travel_docs_dir=str(tmp_path)),
        graph=object(), manager=Mock(initialize=AsyncMock(), aclose=AsyncMock(), get_statuses=dict),
        event_stream=stream, retry_source=lookup,
    )
    app = create_app(runtime)
    async with playwright.async_playwright() as pw, app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        browser = await pw.chromium.launch()
        page = await browser.new_page(reduced_motion="reduce")
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        async def handle(route):
            request = route.request
            path = urlsplit(request.url).path
            response = await client.request(request.method, path, content=request.post_data_buffer,
                                            headers={"content-type": request.headers.get("content-type", "")})
            body = response.content
            if path == "/api/chat/stream":
                payloads.append(request.post_data_json)
                if len(payloads) == 1:
                    body = body.split(b"\n\n", 1)[0] + b"\n\n"
            await route.fulfill(status=response.status_code, body=body,
                                content_type=response.headers.get("content-type", "text/plain"))

        await page.route("**/*", handle)
        for width in WIDTHS:
            await page.set_viewport_size(dict(width=width, height=850))
            await page.goto("http://localhost/")
            assert await page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            for selector in ("#newTripBtn", "#tabStudioBtn", "#sessionsBtn", "#openDrawerBtn", "#fieldDest", "#fieldDays"):
                assert await page.is_visible(selector)
            assert not await page.is_visible("#prefChipsRow")
            assert await page.get_attribute("#conditionsToggle", "aria-expanded") == "false"
            assert await page.inner_text("#headline") == "下一站，想去哪儿？"
            assert await page.evaluate("""async () => {
                const images = [...document.querySelectorAll('#landingView img')];
                await Promise.all(images.map(image => image.decode()));
                return images.length === 5 && images.every(image =>
                    image.currentSrc.startsWith(location.origin + '/static/') && image.naturalWidth >= 800);
            }""")
            assert await page.evaluate("""() => ['brandHomeBtn','freeformInput','landingSubmitBtn'].every(id => {
                const r = document.getElementById(id).getBoundingClientRect();
                return r.height > 0 && r.top >= 0 && r.bottom <= innerHeight;
            })""")
            await page.click("#conditionsToggle")
            assert await page.is_visible("#prefChipsRow")
            # A field can fit in the grid while its placeholder is clipped.
            assert await page.locator("#fieldDest").evaluate("""async input => {
                await document.fonts.ready;
                const style = getComputedStyle(input, '::placeholder');
                const box = getComputedStyle(input);
                const ctx = document.createElement('canvas').getContext('2d');
                ctx.font = [style.fontWeight, style.fontSize, style.fontFamily].join(' ');
                const available = input.clientWidth - parseFloat(box.paddingLeft) - parseFloat(box.paddingRight);
                return input.placeholder.includes('逗号') && ctx.measureText(input.placeholder).width <= available;
            }""")
            assert await page.evaluate("""() => {
                const view = document.querySelector('#landingView');
                const grid = document.querySelector('#inspirationGrid');
                const submit = document.querySelector('#landingSubmitBtn');
                return view.scrollWidth <= view.clientWidth &&
                    (innerWidth > 720 || (grid.children[0].offsetWidth === grid.clientWidth &&
                        submit.offsetWidth === submit.parentElement.clientWidth)) &&
                    [...view.querySelectorAll('button,input,textarea')].filter(el => el.offsetWidth)
                        .every(el => el.offsetWidth >= 44 && el.offsetHeight >= 44);
            }""")
            await page.click("#openDrawerBtn")
            assert await page.locator("#settingsDrawer .drawer-body").evaluate(
                "el => el.scrollWidth <= el.clientWidth")
            await page.keyboard.press("Escape")
            assert await page.evaluate("document.activeElement.id") == "openDrawerBtn"
            await page.fill("#freeformInput", "杭州")
            await page.press("#freeformInput", "Enter")
            if width == 375:
                await page.click("#boardFeedback [data-resume]")
                assert payloads[1] == {k: payloads[0][k] for k in ("thread_id", "run_id")} | {"after_seq": 1}
            await page.wait_for_selector('[data-state="partial"]')
            thread_id = await page.get_attribute("#studioView", "data-thread-id")
            if width == 375:
                assert len(payloads) == 2 and payloads[0]["thread_id"] == thread_id
                assert await page.locator("#chatMessages > div").count() == 2
                await page.click("#sessionsBtn")
                assert await page.locator("[data-select-thread]").count() == 1
                await page.keyboard.press("Escape")
            await check_panes(page, width, "board")
            await measure_layout(page, width, "initial")
            original_version = await page.get_attribute("#studioView", "data-result-version")
            if width <= 900:
                await page.click("#talkBtn")
                await check_panes(page, width, "chat")
            await page.fill("#followupInput", "预算再低一点")
            if width <= 900:
                await page.click("#readBtn")
                assert not await page.is_visible("#chatPane")
            await page.press('[data-select-day="1"]', "ArrowRight")
            assert await page.is_visible('[data-select-day="2"][aria-selected="true"]')
            await page.click("#detailsBtn")
            await check_panes(page, width, "board", expanded=True)
            await measure_layout(page, width, "open")
            assert not await page.locator("#trace").evaluate("el => el.open")
            await page.keyboard.press("Escape")
            assert await page.evaluate("document.activeElement.id") == "detailsBtn"
            await check_panes(page, width, "board")
            await measure_layout(page, width, "closed")

            # Open the second link by keyboard. Rebinding to the first matching
            # evidence id or falling back to the settings button must fail.
            link = page.locator('[data-day="2"] .timeline-slot [data-source="w"]')
            offset = """el => el.getBoundingClientRect().top -
                document.querySelector('#boardScroll').getBoundingClientRect().top"""
            await link.focus()
            await link.evaluate("el => el.scrollIntoView({block:'center'})")
            before = await link.evaluate(offset)
            if width == 375:
                await page.click("#talkBtn")
                await check_panes(page, width, "chat")
                await page.click("#readBtn")
                await check_panes(page, width, "board")
                assert await link.evaluate(offset) == pytest.approx(before, abs=1)
                await link.focus()
            assert await page.locator("#boardScroll").evaluate("el => el.scrollTop > 0")
            await page.keyboard.press("Enter")
            card = page.locator('[data-evidence-id="w"]')
            focused = "el => el === document.activeElement"
            assert await card.evaluate(focused)
            if width == 375:
                for boundary in (900, 901, 1199, 1200, 1199, 901, 900, 375):
                    await page.set_viewport_size(dict(width=boundary, height=850))
                    await check_panes(page, boundary, "board", expanded=True)
                    assert await card.evaluate(focused)
                    assert await page.is_visible('[data-select-day="2"][aria-selected="true"]')
                assert await link.evaluate(offset) == pytest.approx(before, abs=1)
            await page.keyboard.press("Tab")
            assert await card.locator("a[href]").evaluate(focused)
            await page.keyboard.press("Tab")
            assert await card.locator('[data-retry="w"]').evaluate(focused)
            await page.keyboard.press("Shift+Tab")
            assert await card.locator("a[href]").evaluate(focused)
            await page.keyboard.press("Tab")
            await page.keyboard.press("Enter")
            await page.wait_for_selector('[data-state="ready"]')
            version = await page.get_attribute("#studioView", "data-result-version")
            assert version and version != original_version
            assert payloads[-1]["retry_source"]["base_result_version"] == original_version
            assert payloads[-1]["thread_id"] == thread_id
            assert await link.get_attribute("data-source-status") == "ok"
            assert await page.locator("#boardContent [data-day]").count() == 2
            assert "12°C" in await page.inner_text("#boardContent")
            assert await page.is_visible('[data-select-day="2"][aria-selected="true"]')
            assert await card.evaluate(focused)
            await page.keyboard.press("Tab")
            assert await card.locator("a[href]").evaluate(focused)
            if width < 1200:
                assert await link.get_attribute("aria-expanded") == "true"
                assert await page.locator("#detailPane").evaluate("el => el.contains(document.activeElement)")
                await page.keyboard.press("Tab")
                assert await page.locator("#trace summary").evaluate(focused)
                await page.keyboard.press("Tab")
                assert await page.locator("#closeDetailsBtn").evaluate(focused)
                await page.keyboard.press("Shift+Tab")
                assert await page.locator("#trace summary").evaluate(focused)
            await page.keyboard.press("Escape")
            assert not await page.is_visible("#detailPane")
            assert await link.get_attribute("aria-expanded") == "false"
            assert await link.evaluate(focused)
            assert await link.evaluate(offset) == pytest.approx(before, abs=1)

            await page.click("#newTripBtn")
            await page.fill("#freeformInput", "青岛")
            await page.press("#freeformInput", "Enter")
            await page.wait_for_selector('[data-state="partial"]')
            assert await page.get_attribute("#studioView", "data-thread-id") != thread_id
            assert await page.input_value("#followupInput") == ""
            assert await link.get_attribute("data-source-status") == "error"
            if width <= 900:
                await page.click("#readBtn")
            for source in ("A", "B"):
                summary = await page.inner_text(f'[data-source="{source}"]')
                assert "最高待确认" in summary and "最低 6°C" in summary
            await link.focus()
            await page.keyboard.press("Enter")
            assert await card.evaluate(focused)
            await page.keyboard.press("Tab")
            assert await card.locator('[data-retry="w"]').evaluate(focused)
            assert await page.locator("[data-conflicts] li").all_inner_texts() == [
                "A · 最高 12°C", "B · 最高 18°C",
            ]
            assert "TIMEOUT" in await card.inner_text()
            assert "G1" in await page.inner_text('[data-evidence-id="t"]')
            assert "用时 75分钟" in await page.inner_text('[data-evidence-id="rail"]')
            await page.keyboard.press("Escape")
            assert await link.evaluate(focused)
            other_id = await page.get_attribute("#studioView", "data-thread-id")
            await page.click('[data-select-day="1"]')
            if width <= 900:
                await page.click("#talkBtn")
            await page.fill("#followupInput", "多看海")
            if width <= 900:
                await page.click("#readBtn")
            other_top = await page.eval_on_selector("#boardScroll", "el => el.scrollTop")
            await switch_back(page, thread_id)
            assert await page.get_attribute("#studioView", "data-result-version") == version
            assert await page.is_visible('[data-select-day="2"][aria-selected="true"]')
            assert await link.get_attribute("data-source-status") == "ok"
            assert await link.evaluate(offset) == pytest.approx(before, abs=1)
            if width <= 900:
                await page.click("#talkBtn")
            assert await page.input_value("#followupInput") == "预算再低一点"
            await page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
            assert await page.locator("#boardScroll [data-evidence-id]").count() == 2
            await page.emulate_media(media="print")
            assert not await page.is_visible("#chatPane")
            assert not await page.locator(".board-head:visible, .cover-actions:visible, [data-retry]:visible").count()
            assert await page.locator("#boardScroll").evaluate(
                "el => getComputedStyle(el).overflow === 'visible' && el.scrollHeight <= el.clientHeight + 1")
            assert await page.locator('[data-anchor="budget"]:visible').count() == 1
            assert await page.locator('[data-day]:visible').count() == 2
            await page.emulate_media(media="screen")
            await page.evaluate("window.dispatchEvent(new Event('afterprint'))")
            await check_panes(page, width, "chat" if width <= 900 else "board")
            assert await page.locator("#boardPane").evaluate("el => el.inert") == (width <= 900)
            if width <= 900:
                assert not await page.is_visible("#boardPane")
                await page.click("#readBtn")
            assert await page.is_visible('[data-select-day="2"][aria-selected="true"]')
            await switch_back(page, other_id)
            assert await page.is_visible('[data-select-day="1"][aria-selected="true"]')
            assert await page.eval_on_selector("#boardScroll", "el => el.scrollTop") == pytest.approx(other_top, abs=1)
            if width <= 900:
                await page.click("#talkBtn")
            assert await page.input_value("#followupInput") == "多看海"
            assert await page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        assert errors == []
        assert messages == ["杭州", "青岛"] * len(WIDTHS)
        assert retries == ["w"] * len(WIDTHS)
        await browser.close()


async def serve_workbench_page(route, path):
    if path == "/":
        return await route.fulfill(path=STATIC / "index.html")
    if path.startswith("/static/"):
        return await route.fulfill(path=STATIC / Path(path).name)
    if path in ("/api/status", "/api/reload"):
        return await route.fulfill(json={"ready": True})
    return await route.fulfill(status=404)


def hangzhou_result(total):
    days = [dict(day_index=i, city="杭州", activities=[dict(title=title)])
            for i, title in enumerate(["游览西湖", "龙井村喝茶", "漫步运河"], 1)]
    return PlanningResult(
        query_mode="full", final_answer=f"杭州三日游，预计 {total} 元",
        trip_request=dict(origin="上海", destinations=["杭州"], travel_days=3),
        itinerary=dict(day_count=3, day_count_source="user", days=days,
                       budget=dict(currency="CNY", estimated_total=total)),
    ).model_dump(mode="json")


def test_hangzhou_followup_and_expired_resume():
    js("""
const t = new Thread("T1");
const first = t.start("上海出发，杭州三日游，预算1500元",10);
const stage = frame(first,1,"stage");
await subscribe(t,first,noop,async()=>new Response(stage+stage+frame(first,2,"planner")+
    frame(first,3,"done",{...fixture[0],result_version:"V1"})));
assert.equal(t.state,"ready");
assert.deepEqual(first.log.map(e=>e.event),["stage","planner"]);
assert.equal(first.seq,3);
assert(validTimeline(t.result));
assert.match(board(t),/上海 → 杭州.*1,500.*游览西湖.*龙井村喝茶.*漫步运河/s);
const next = t.start("压缩预算",10);
assert.equal(next.input.thread_id,first.input.thread_id);
assert.notEqual(next.input.run_id,first.input.run_id);
await subscribe(t,next,noop,async()=>new Response(frame(next,1,"done",{...fixture[1],result_version:"V2"})));
assert.equal(t.messages.length,4);
assert.match(board(t),/1,200/);
const saved = t.result;
const cut = t.start("周末出发",10);
await subscribe(t,cut,noop,async()=>new Response(frame(cut,1,"stage")+frame(cut,1,"stage")));
assert.equal(t.state,"interrupted");
assert.equal(cut.log.length,1);
await subscribe(t,cut,noop,async(_,opts)=>{
  assert.deepEqual(JSON.parse(opts.body),{thread_id:t.id,run_id:cut.input.run_id,after_seq:1});
  return Response.json({code:"RUN_EXPIRED"},{status:410});
});
assert.equal(t.result,saved);
assert.equal(t.draft,"周末出发");
assert.equal(t.busy,false);
assert.match(cut.status,/已过期/);
""", [hangzhou_result(1500), hangzhou_result(1200)])


@pytest.mark.parametrize("defect", [
    "duplicate_date", "missing_evidence", "wrong_day", "wrong_city",
    "missing_destination", "unsupported_live", "unsupported_reference",
    "wrong_day_count_source", "empty_origin", "wrong_budget_limit", "wrong_query_mode",
    "negative_accommodation", "uncited_missing_target",
    "empty_title", "blank_title", "invalid_currency", "negative_traveler_count",
    "unknown_day_city", "false_weather_success",
])
async def test_browser_invalid_done_preserves_year_end_result(defect):
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    requests = []

    async def route_request(route):
        path = urlsplit(route.request.url).path
        if path != "/api/chat/stream":
            return await serve_workbench_page(route, path)
        body = route.request.post_data_json
        requests.append(body)
        data = year_end_result(budget=1500 if defect == "wrong_budget_limit" else 0)
        data.update(thread_id=body["thread_id"], run_id=body["run_id"], seq=1)
        if len(requests) == 2:
            data["result_version"] = "V2"
            days = data["itinerary"]["days"]
            if defect == "duplicate_date":
                days[1]["date"] = days[0]["date"]
            elif defect == "missing_evidence":
                days[0]["evidence_ids"] = ["absent"]
            elif defect == "wrong_day":
                days[1]["evidence_ids"] = ["w"]
            elif defect == "wrong_city":
                data["sources"]["items"][0]["target"]["city"] = "上海"
            elif defect == "missing_destination":
                data["trip_request"]["destinations"].append("青岛")
            elif defect == "unsupported_live":
                days[0]["activities"][0].update(kind="live", evidence_ids=["w"])
            elif defect == "unsupported_reference":
                days[1]["transport"][0]["kind"] = "reference"
            elif defect == "wrong_day_count_source":
                data["itinerary"]["day_count_source"] = "suggested"
            elif defect == "empty_origin":
                data["trip_request"]["origin"] = ""
            elif defect == "wrong_budget_limit":
                data["itinerary"]["budget"]["limit"] = 1200
            elif defect == "wrong_query_mode":
                data["query_mode"] = "simple"
            elif defect == "negative_accommodation":
                data["itinerary"]["budget"]["breakdown"]["住宿"] = -50
            elif defect == "uncited_missing_target":
                items = data["sources"]["items"]
                extra = dict(items[0], evidence_id="extra")
                data["sources"] = SourceCollection(items=[*items, extra]).model_dump(mode="json")
                del data["sources"]["items"][-1]["target"]
            elif defect == "empty_title":
                days[0]["activities"][0]["title"] = ""
            elif defect == "blank_title":
                days[1]["transport"][0]["title"] = " \t\u3000"
            elif defect == "invalid_currency":
                data["itinerary"]["budget"]["currency"] = "cny"
            elif defect == "negative_traveler_count":
                data["itinerary"]["budget"]["traveler_count"] = -1
            elif defect == "unknown_day_city":
                days[1]["city"] = "未知"
            elif defect == "false_weather_success":
                data["sources"]["items"][0]["status"] = "ok"
        await route.fulfill(content_type="text/event-stream",
                            body=f"id: 1\nevent: done\ndata: {json.dumps(data)}\n\n")

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport=dict(width=1440, height=640), reduced_motion="reduce")
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.route("**/*", route_request)
        await page.goto("http://localhost/")
        await submit_turn(page, "#freeformInput", "上海到南京跨年两日游")
        await page.press('[data-select-day="1"]', "ArrowRight")
        await page.wait_for_selector('[data-select-day="2"][aria-selected="true"]')
        assert await page.get_attribute("#studioView", "data-result-version") == "V1"
        board = await page.inner_html("#boardContent")
        sources = await page.inner_html("#detailContent")
        assert 'data-evidence-id="w"' in sources
        anchor = page.locator('[data-anchor="day2-place1"]')
        offset = "el => el.getBoundingClientRect().top - el.closest('#boardScroll').getBoundingClientRect().top"
        top = await anchor.evaluate(offset)
        scroll = await page.eval_on_selector("#boardScroll", "el => el.scrollTop")
        assert scroll > 0
        await page.fill("#followupInput", "调整第二天的安排")
        await page.press("#followupInput", "Enter")
        await page.wait_for_selector('#studioView[data-error-code="INVALID_ITINERARY"]')
        assert len(requests) == 2
        assert "INVALID_ITINERARY" in await page.inner_text('#chatFeedback [role="alert"]')
        assert await page.get_attribute("#studioView", "data-result-version") == "V1"
        assert await page.inner_html("#boardContent") == board
        assert await page.inner_html("#detailContent") == sources
        assert await page.get_attribute('[data-select-day="2"]', "aria-selected") == "true"
        assert await anchor.evaluate(offset) == pytest.approx(top, abs=1)
        assert await page.eval_on_selector("#boardScroll", "el => el.scrollTop") == pytest.approx(scroll, abs=1)
        assert not errors
        await browser.close()


def transport_retry_results():
    initial = year_end_result()
    second = initial["itinerary"]["days"][1]
    failed = dict(EVIDENCE, evidence_id="rail", category="transport", target_date=second["date"],
                  target={"origin": "南京", "destination": "上海"})
    second["transport"] = [
        dict(title="高铁返程", description="查看返程方案", evidence_ids=["rail"]),
        *[dict(title=f"换乘安排 {i}") for i in range(5)],
    ]
    items = initial["sources"]["items"]
    initial["sources"] = SourceCollection(items=[*items, failed]).model_dump(mode="json")
    reference = dict(failed, status="ok", kind="reference", error=None, valid_date="2026-12-31",
                     data={"reference_train": "G1", "availability_verified": False})
    update = dict(base_result_version="V1", result_version="V2", updated_evidence_id="rail",
                  sources=SourceCollection(items=[*items, reference]).model_dump(mode="json"))
    return initial, update


def test_transport_retry_uses_reference_text_without_mutating_the_plan():
    js(r"""
const [initial, update] = fixture;
const t = new Thread("T1");
t.result = initial;
t.selectedDay = 2;
assert(validTimeline(initial));
assert.match(board(t), /高铁返程.*查看返程方案/s);
const retry = t.start("", 10, "rail");
assert(t.accept(retry, "done", {...retry.input, seq:1, ...update}));
assert.equal(t.result.result_version, "V2");
assert.equal(t.result.itinerary, initial.itinerary);
assert.equal(t.selectedDay, 2);
const html = board(t);
assert.match(html, /<strong>参考车次<\/strong>.*目标日余票未核实.*换乘安排 0/s);
assert.doesNotMatch(html, /高铁返程|查看返程方案/);
assert.match(details(t), /G1/);
""", transport_retry_results())


async def test_browser_transport_retry_refreshes_linked_slot_in_place():
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    initial, update = transport_retry_results()
    requests = []

    async def route_request(route):
        path = urlsplit(route.request.url).path
        if path != "/api/chat/stream":
            return await serve_workbench_page(route, path)
        body = route.request.post_data_json
        requests.append(body)
        data = dict(update if "retry_source" in body else initial,
                    thread_id=body["thread_id"], run_id=body["run_id"], seq=1)
        await route.fulfill(content_type="text/event-stream",
                            body=f"id: 1\nevent: done\ndata: {json.dumps(data)}\n\n")

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport=dict(width=1440, height=640), reduced_motion="reduce")
        page.set_default_timeout(5000)
        await page.route("**/*", route_request)
        await page.goto("http://localhost/")
        await submit_turn(page, "#freeformInput", "上海到南京跨年两日游")
        await page.press('[data-select-day="1"]', "ArrowRight")
        slot = page.locator('[data-anchor="day2-route1"]')
        assert await slot.locator("strong").inner_text() == "高铁返程"
        assert "查看返程方案" in await slot.inner_text()
        link = slot.locator('[data-source="rail"]')
        await link.evaluate("el => el.scrollIntoView({block:'center'})")
        offset = "el => el.getBoundingClientRect().top - el.closest('#boardScroll').getBoundingClientRect().top"
        before = await link.evaluate(offset)
        assert await page.eval_on_selector("#boardScroll", "el => el.scrollTop > 0")
        await link.press("Enter")
        card = page.locator('[data-evidence-id="rail"]')
        await playwright.expect(card).to_be_focused()
        opened = await link.evaluate(offset)
        await card.locator('[data-retry="rail"]').press("Enter")
        await page.wait_for_selector('#studioView[data-result-version="V2"]')
        assert requests[1]["retry_source"] == dict(base_run_id=requests[0]["run_id"],
                                                   base_result_version="V1", evidence_id="rail")
        assert await slot.locator("strong").inner_text() == "参考车次"
        assert await slot.locator("[data-slot-description]").inner_text() == "目标日余票未核实"
        assert "查看返程方案" not in await slot.inner_text()
        assert "G1" in await card.inner_text()
        assert await link.get_attribute("data-source-kind") == "reference"
        assert await page.get_attribute('[data-select-day="2"]', "aria-selected") == "true"
        assert await link.evaluate(offset) == pytest.approx(opened, abs=1)
        await playwright.expect(card).to_be_focused()
        await page.keyboard.press("Escape")
        await playwright.expect(link).to_be_focused()
        assert await link.evaluate(offset) == pytest.approx(before, abs=1)
        await browser.close()


@pytest.mark.parametrize("delayed_path", ["/api/status", "/api/reload", "/api/kb/upload"])
async def test_browser_upload_and_status_ordering(delayed_path):
    import asyncio
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    pending, release = asyncio.Event(), asyncio.Event()

    async def route_request(route):
        path = urlsplit(route.request.url).path
        if path == delayed_path:
            pending.set()
            await release.wait()
        if path == "/api/reload" or (path == "/api/status" and path == delayed_path):
            return await route.fulfill(json={"ready": True, "kb": {"sources": []},
                                             "model": {"chat_model": "status-model"}})
        if path == "/api/kb/upload":
            return await route.fulfill(json={"kb": {"sources": ["guide.md"]}, "result": {"files": 1, "chunks": 2}})
        return await serve_workbench_page(route, path)

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        page.set_default_timeout(5000)
        await page.route("**/*", route_request)
        await page.goto("http://localhost/")
        await page.click("#openDrawerBtn")
        guide = {"name": "guide.md", "mimeType": "text/markdown", "buffer": b"guide"}
        try:
            if delayed_path == "/api/kb/upload":
                await page.set_input_files("#kbFileInput", guide)
                await asyncio.wait_for(pending.wait(), 5)
                await page.click("#reloadConfigBtn")
                await playwright.expect(page.locator("#drawerFeedback")).to_contain_text("已重载")
                assert "暂无攻略文档" in await page.inner_text("#kbSourceList")
                assert "正在导入" in await page.inner_text("#uploadFeedback")
            else:
                if delayed_path == "/api/reload":
                    await page.click("#reloadConfigBtn")
                await asyncio.wait_for(pending.wait(), 5)
                await page.set_input_files("#kbFileInput", guide)
                await playwright.expect(page.locator("#uploadFeedback")).to_contain_text("已导入")
                assert "guide.md" in await page.inner_text("#kbSourceList")
        finally:
            release.set()
        await playwright.expect(page.locator("#modelKvBox")).to_contain_text("status-model")
        await playwright.expect(page.locator("#uploadFeedback")).to_contain_text("已导入")
        assert "guide.md" in await page.inner_text("#kbSourceList")
        await browser.close()


async def test_browser_service_configuration_and_retry():
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    methods = []

    async def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/api/status":
            return await route.fulfill(json={"ready": False})
        if path == "/api/reload":
            methods.append(route.request.method)
            if len(methods) == 1:
                return await route.fulfill(status=503, json={"detail": "不可用"})
            return await route.fulfill(json={"ready": True, "model": {"chat_model": "ready-model"}})
        return await serve_workbench_page(route, path)

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        page.set_default_timeout(5000)
        await page.route("**/*", serve)
        await page.goto("http://localhost/")
        await page.click("#setupOpenDrawerBtn")
        await playwright.expect(page.locator("#serviceSummary")).to_contain_text("未配置")
        await page.click("#reloadConfigBtn")
        await playwright.expect(page.locator("#drawerFeedback")).to_contain_text("重载失败")
        assert await page.is_enabled("#reloadConfigBtn")
        await page.click("#reloadConfigBtn")
        await playwright.expect(page.locator("#drawerFeedback")).to_contain_text("已重载")
        assert methods == ["POST", "POST"]
        assert "ready-model" in await page.inner_text("#modelKvBox")
        await page.keyboard.press("Escape")
        assert not await page.is_visible("#setupBanner")
        await playwright.expect(page.locator("#openDrawerBtn")).to_be_focused()
        await browser.close()


async def test_browser_planning_turns_and_result_protection():
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    requests = []

    async def route_request(route):
        path = urlsplit(route.request.url).path
        if path != "/api/chat/stream":
            return await serve_workbench_page(route, path)
        body = route.request.post_data_json
        requests.append(body)
        turn = len(requests)

        def frame(seq, event, **payload):
            payload.update(thread_id=body["thread_id"], run_id=body["run_id"], seq=seq)
            return f"id: {seq}\nevent: {event}\ndata: {json.dumps(payload)}\n\n"

        if turn == 1:
            stream = frame(1, "done", **year_end_result())
        elif turn in (2, 3):
            stream = frame(1, "stage", label="开始规划") * 2 + frame(2, "planner", label="已整理需求")
            stream += frame(3, "done", **hangzhou_result(1500 if turn == 2 else 1200), result_version=f"V{turn}")
        elif turn == 4:
            stream = frame(1, "stage")
        elif turn == 5:
            return await route.fulfill(status=410, json={"code": "RUN_EXPIRED"})
        elif turn == 6:
            stream = frame(1, "error", code="INVALID_ITINERARY", error="行程结构无效")
        elif turn == 7:
            bad = hangzhou_result(1000)
            bad["itinerary"]["days"].pop()
            stream = frame(1, "done", **bad, result_version="bad")
        elif turn == 8:
            stream = frame(1, "done", query_mode="simple", itinerary=None, result_version="V8",
                           final_answer="建议预留半天游览西湖。")
        else:
            stream = frame(1, "done", query_mode="clarify", itinerary=None, result_version="V9",
                           final_answer="请补充出发地。")
        await route.fulfill(content_type="text/event-stream", body=stream)

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport=dict(width=1440, height=850), reduced_motion="reduce")
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.route("**/*", route_request)
        await page.goto("http://localhost/")
        await page.press('[data-inspiration-idx="0"]', "Enter")
        assert not requests
        for field, value in [("Origin", "上海"), ("Dest", "南京"), ("Days", "2"), ("Budget", "1500")]:
            assert await page.input_value("#field" + field) == value
            assert await page.is_editable("#field" + field)
        await page.click("#conditionsToggle")
        assert "南京" in await page.inner_text("#conditionSummary")
        await page.press("#landingSubmitBtn", "Enter")
        await page.wait_for_selector('[data-result-version="V1"]')
        assert "从上海出发去南京旅游，玩 2 天，预算 1500 元" in requests[0]["message"]
        assert "上海 → 南京" in await page.inner_text("#boardContent h2")
        for i, date, place in [(1, "2026-12-31", "老门东"), (2, "2027-01-01", "南京博物院")]:
            day = page.locator(f'[data-day="{i}"]')
            assert date in await page.inner_text(f'[data-select-day="{i}"]')
            assert date in await day.inner_text() and place in await day.inner_text()
            assert "乘坐公交" in await day.inner_text()
            assert ("市区住宿" in await day.inner_text()) == (i == 1)
        await page.press("#detailsBtn", "Enter")
        assert "CNY 800" in await page.inner_text('[data-anchor="budget"]')
        for key, amount in [("交通", 200), ("餐饮", 200), ("住宿", 400)]:
            assert await page.inner_text(f'[data-expense="{key}"] span') == f"CNY {amount}"
        await page.press("#closeDetailsBtn", "Enter")
        await playwright.expect(page.locator("#detailsBtn")).to_be_focused()
        # Inspect the clipboard payload without accessing the host clipboard.
        await page.evaluate("""() => { Object.defineProperty(navigator, 'clipboard', {
            value: { writeText: async text => { window.copiedPlan = text; } }
        }); }""")
        await page.click('[data-board-action="copy"]')
        assert await page.evaluate("window.copiedPlan") == year_end_result()["final_answer"]
        async with page.expect_download() as download:
            await page.click('[data-board-action="export"]')
        exported = await download.value
        assert exported.suggested_filename.endswith(".md")
        assert (await exported.path()).read_text(encoding="utf-8") == year_end_result()["final_answer"]
        await page.click("#newTripBtn")
        await page.click("#openDrawerBtn")
        await page.press("#maxStepsSlider", "Home")
        assert await page.input_value("#maxStepsSlider") == "3"
        await page.press("#maxStepsSlider", "End")
        assert await page.input_value("#maxStepsSlider") == "20"
        await page.keyboard.press("Escape")
        plan = "上海出发，杭州三日游，预算1500元"
        await submit_turn(page, "#freeformInput", plan)
        assert requests[1]["message"] == plan and requests[1]["max_research_steps"] == 20
        assert (await page.text_content("#traceLog")).count("开始规划") == 1
        assert "已整理需求" in await page.text_content("#traceLog")
        assert await page.locator("[data-day]").count() == 3
        assert "1,500" in await page.inner_text("#boardContent")
        await submit_turn(page, "#followupInput", "压缩预算")
        assert requests[2]["thread_id"] == requests[1]["thread_id"]
        assert requests[2]["run_id"] != requests[1]["run_id"]
        assert "1,200" in await page.inner_text("#boardContent")
        assert await page.locator("#chatMessages > div").count() == 4
        await page.click('[data-board-action="copy"]')
        assert await page.evaluate("window.copiedPlan") == hangzhou_result(1200)["final_answer"]
        async with page.expect_download() as download:
            await page.click('[data-board-action="export"]')
        updated_file = await (await download.value).path()
        assert updated_file.read_text(encoding="utf-8") == hangzhou_result(1200)["final_answer"]
        await page.press('[data-select-day="1"]', "ArrowRight")
        saved = await page.inner_html("#boardContent")
        await page.fill("#followupInput", "周末出发")
        await page.press("#followupInput", "Enter")
        await page.wait_for_selector("#chatFeedback [data-resume]")
        await page.press("#chatFeedback [data-resume]", "Enter")
        await page.wait_for_selector('[data-error-code="RUN_EXPIRED"]')
        assert requests[4] == {k: requests[3][k] for k in ("thread_id", "run_id")} | {"after_seq": 1}
        assert await page.input_value("#followupInput") == "周末出发"
        await playwright.expect(page.locator("#followupInput")).to_be_focused()
        assert "过期" in await page.inner_text('#chatFeedback [role="alert"]')
        for turn in ("更换路线", "再试一次"):
            async with page.expect_response("**/api/chat/stream"):
                await page.fill("#followupInput", turn)
                await page.press("#followupInput", "Enter")
            await page.wait_for_selector('[data-error-code="INVALID_ITINERARY"]')
            assert await page.get_attribute("#studioView", "data-result-version") == "V3"
            assert await page.inner_html("#boardContent") == saved
            assert "行程结构无效" in await page.inner_text('#chatFeedback [role="alert"]')
        await submit_turn(page, "#followupInput", "游览西湖要多久")
        assert "建议预留半天游览西湖。" in await page.inner_text("#boardContent")
        assert not await page.locator("[data-day]").count()
        await submit_turn(page, "#followupInput", "规划新路线")
        assert await page.get_attribute("#studioView", "data-state") == "clarify"
        assert "请补充出发地" in await page.inner_text("#chatMessages")
        assert not errors
        await browser.close()


@pytest.mark.parametrize("width,scenario", [
    (375, "retained"), (901, "retained"), (375, "removed"), (901, "removed"),
    (1440, "moved_focus"),
])
async def test_browser_delayed_followup_refreshes_open_source(width, scenario):
    import asyncio
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    pending, release = asyncio.Event(), asyncio.Event()
    requests = []

    async def route_request(route):
        path = urlsplit(route.request.url).path
        if path != "/api/chat/stream":
            return await serve_workbench_page(route, path)
        body = route.request.post_data_json
        requests.append(body)
        turn = len(requests)
        if turn == 2:
            pending.set()
            await release.wait()
        data = hangzhou_result(1200) if turn == 2 and scenario == "removed" else browser_result()
        data.update(thread_id=body["thread_id"], run_id=body["run_id"], seq=1, result_version=f"V{turn}")
        await route.fulfill(content_type="text/event-stream",
                            body=f"id: 1\nevent: done\ndata: {json.dumps(data)}\n\n")

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport=dict(width=width, height=850), reduced_motion="reduce")
        page.set_default_timeout(5000)
        await page.route("**/*", route_request)
        await page.goto("http://localhost/")
        await submit_turn(page, "#freeformInput", "杭州南京两日游")
        if width <= 900:
            await page.click("#talkBtn")
        followup = page.locator("#followupInput")
        await followup.fill("改成杭州三日游" if scenario == "removed" else "压缩预算")
        await followup.press("Enter")
        try:
            await asyncio.wait_for(pending.wait(), 5)
            assert requests[0]["thread_id"] == requests[1]["thread_id"]
            assert requests[0]["run_id"] != requests[1]["run_id"]
            if width <= 900:
                await page.click("#readBtn")
            await page.click('[data-select-day="2"]')
            # Open the second occurrence of w, not the day-level link.
            source = page.locator('[data-day="2"] .timeline-slot [data-source="w"]')
            await source.press("Enter")
            await check_panes(page, width, "board", expanded=True)
            card = page.locator('#detailContent [data-evidence-id="w"]')
            await playwright.expect(card).to_be_focused()
            if scenario == "moved_focus":
                await followup.focus()
        finally:
            release.set()
        await page.wait_for_selector('#studioView[data-result-version="V2"][data-run-state="done"]')
        await check_panes(page, width, "board", expanded=True)
        trigger = source
        if scenario == "removed":
            assert await card.count() == 0
            trigger = page.locator("#detailsBtn")
            await playwright.expect(page.locator("#closeDetailsBtn")).to_be_focused()
        elif scenario == "moved_focus":
            await playwright.expect(followup).to_be_focused()
        else:
            await playwright.expect(card).to_be_focused()
        assert await trigger.get_attribute("aria-expanded") == "true"
        await page.keyboard.press("Escape")
        await check_panes(page, width, "board")
        await playwright.expect(trigger).to_be_focused()
        assert await trigger.get_attribute("aria-expanded") == "false"
        await browser.close()


@pytest.mark.parametrize("width", [375, 901])
async def test_browser_settings_return_to_detail(width):
    """Escape unwinds settings, then the source drawer, without losing either reading position."""
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    requests = []

    async def route_request(route):
        path = urlsplit(route.request.url).path
        if path != "/api/chat/stream":
            return await serve_workbench_page(route, path)
        body = route.request.post_data_json
        requests.append(body)
        if len(requests) > 1:
            return await route.fulfill(status=503, json={"code": "MODEL_NOT_CONFIGURED"})
        data = browser_result(conflict=True)
        data.update(thread_id=body["thread_id"], run_id=body["run_id"], result_version="R1", seq=1)
        await route.fulfill(content_type="text/event-stream",
                            body=f"id: 1\nevent: done\ndata: {json.dumps(data)}\n\n")

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport=dict(width=width, height=850), reduced_motion="reduce")
        page.set_default_timeout(5000)
        await page.route("**/*", route_request)
        await page.goto("http://localhost/")
        await submit_turn(page, "#freeformInput", "杭州")
        if width <= 900:
            await page.click("#talkBtn")
        await page.fill("#followupInput", "压缩预算")
        await page.press("#followupInput", "Enter")
        await page.wait_for_selector('[data-state="unconfigured"]')
        if width <= 900:
            await page.click("#readBtn")
        await page.click('[data-select-day="2"]')
        source = page.locator('[data-day="2"] .timeline-slot [data-source="w"]')
        await source.evaluate("el => el.scrollIntoView({block:'center'})")
        await source.press("Enter")
        await check_panes(page, width, "board", expanded=True)
        board = page.locator("#boardScroll")
        detail = page.locator("#detailScroll")
        board_top = await board.evaluate("el => el.scrollTop")
        detail_top = await detail.evaluate("el => el.scrollTop = 128")
        assert board_top > 0 and await detail.evaluate("el => el.scrollTop") == detail_top

        trigger = page.locator("#detailFeedback [data-settings]")
        await trigger.press("Enter")
        await playwright.expect(page.locator("#closeDrawerBtn")).to_be_focused()
        assert await page.is_visible("#settingsDrawer") and not await page.is_visible("#detailPane")
        assert await page.locator("#settingsDrawer").evaluate("el => !el.inert && el.ariaHidden === 'false'")
        assert await page.locator("#detailPane").evaluate("el => el.inert")
        assert await trigger.get_attribute("aria-expanded") == "true"
        assert await source.get_attribute("aria-expanded") == "false"
        assert await page.get_attribute("#detailsBtn", "aria-expanded") == "false"

        await page.keyboard.press("Escape")
        await check_panes(page, width, "board", expanded=True)
        assert not await page.is_visible("#settingsDrawer")
        assert await page.locator("#settingsDrawer").evaluate("el => el.inert && el.ariaHidden === 'true'")
        assert await trigger.get_attribute("aria-expanded") == "false"
        assert await source.get_attribute("aria-expanded") == "true"
        assert await page.get_attribute("#detailsBtn", "aria-expanded") == "true"
        await playwright.expect(trigger).to_be_focused()
        await trigger.click(trial=True)
        assert await detail.evaluate("el => el.scrollTop") == pytest.approx(detail_top, abs=1)
        assert await page.is_visible('[data-select-day="2"][aria-selected="true"]')
        await page.keyboard.press("Tab")
        await playwright.expect(page.locator("#closeDetailsBtn")).to_be_focused()
        await page.keyboard.press("Escape")
        await check_panes(page, width, "board")
        await playwright.expect(source).to_be_focused()
        assert await source.get_attribute("aria-expanded") == "false"
        assert await board.evaluate("el => el.scrollTop") == pytest.approx(board_top, abs=1)
        assert await page.get_attribute("#studioView", "data-result-version") == "R1"
        assert await page.input_value("#followupInput") == "压缩预算"
        assert len(requests) == 2
        await browser.close()


@pytest.mark.parametrize("switch_thread", [False, True], ids=["current", "other"])
@pytest.mark.parametrize("open_settings", [False, True], ids=["history", "settings"])
async def test_browser_delayed_reset_with_settings_open(switch_thread, open_settings):
    """A pending reset may finish while the user is browsing history again."""
    import asyncio
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    pending, release = asyncio.Event(), asyncio.Event()
    resets = []

    async def route_request(route):
        path = urlsplit(route.request.url).path
        if path == "/api/threads/reset":
            resets.append(route.request.post_data_json)
            pending.set()
            await release.wait()
            return await route.fulfill(json={"ok": True})
        if path != "/api/chat/stream":
            return await serve_workbench_page(route, path)
        body = route.request.post_data_json
        data = browser_result()
        data.update(thread_id=body["thread_id"], run_id=body["run_id"], seq=1,
                    result_version="R2" if resets else "R1")
        await route.fulfill(content_type="text/event-stream",
                            body=f"id: 1\nevent: done\ndata: {json.dumps(data)}\n\n")

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport=dict(width=375, height=850), reduced_motion="reduce")
        page.set_default_timeout(5000)
        await page.route("**/*", route_request)
        await page.goto("http://localhost/")
        await submit_turn(page, "#freeformInput", "杭州")
        view = page.locator("#studioView")
        original = await view.get_attribute("data-thread-id")
        await page.click("#readBtn")
        await check_panes(page, 375, "board")
        await page.click("#sessionsBtn")
        await page.click("#resetThreadBtn")
        assert await page.is_visible("#confirmReset")
        await playwright.expect(page.locator('#confirmReset button[value="cancel"]')).to_be_focused()
        await page.keyboard.press("Enter")
        await playwright.expect(page.locator("#resetThreadBtn")).to_be_focused()
        assert not resets and await view.get_attribute("data-result-version") == "R1"
        await page.click("#resetThreadBtn")
        await page.click('#confirmReset button[value="reset"]')
        await asyncio.wait_for(pending.wait(), 5)
        assert resets == [{"thread_id": original}]
        assert not await page.is_visible("#historyView")

        if switch_thread:
            await page.click("#newTripBtn")
            await submit_turn(page, "#freeformInput", "青岛")
            await page.click("#talkBtn")
            await page.fill("#followupInput", "看海")
            await page.click("#readBtn")
        current = await view.get_attribute("data-thread-id")
        assert (current != original) == switch_thread
        messages = await page.text_content("#chatMessages")
        await page.click("#sessionsBtn")
        await check_panes(page, 375, "board", settings=True)
        history = page.locator(f'[data-select-thread="{original}"]')
        await history.focus()
        pane = "board" if switch_thread else "chat"
        if open_settings:
            await page.keyboard.press("Escape")
            await page.click("#openDrawerBtn")
            await page.focus("#maxStepsSlider")
            async with page.expect_response("**/api/threads/reset"):
                release.set()
            await check_panes(page, 375, pane, settings=True)
            await playwright.expect(page.locator("#maxStepsSlider")).to_be_focused()
            assert await page.get_attribute("#openDrawerBtn", "aria-expanded") == "true"
            await page.keyboard.press("Escape")
            await playwright.expect(page.locator("#openDrawerBtn")).to_be_focused()
            assert not await page.is_visible("#settingsDrawer")
            assert await page.get_attribute("#openDrawerBtn", "aria-expanded") == "false"
            await page.click("#sessionsBtn")
            await history.focus()
        else:
            release.set()
        await playwright.expect(history).to_have_text("新行程")
        await playwright.expect(history).to_be_focused()
        await check_panes(page, 375, pane, settings=True)
        assert await page.get_attribute("#sessionsBtn", "aria-expanded") == "true"
        assert await page.is_enabled("#resetThreadBtn")
        await page.keyboard.press("Escape")
        await playwright.expect(page.locator("#sessionsBtn")).to_be_focused()
        assert not await page.is_visible("#historyView")
        assert await page.get_attribute("#sessionsBtn", "aria-expanded") == "false"
        await check_panes(page, 375, pane)
        assert await view.get_attribute("data-thread-id") == current
        assert await view.get_attribute("data-result-version") == ("R2" if switch_thread else "")
        assert await page.text_content("#chatMessages") == (messages if switch_thread else "")
        if switch_thread:
            await page.click('[data-select-day="2"]')
        await page.click("#talkBtn")
        assert await page.input_value("#followupInput") == ("看海" if switch_thread else "")
        await page.click("#followupInput")
        await page.keyboard.type("1500")
        assert await page.is_enabled("#followupSendBtn")
        await browser.close()


def coastal_result():
    stops = [("青岛", "漫步老城"), ("青岛", "游览栈桥"), ("大连", "抵达大连"),
             ("大连", "滨海路看海"), ("大连", "星海广场")]
    days = [dict(day_index=i, city=city, activities=[dict(title=title)])
            for i, (city, title) in enumerate(stops, 1)]
    return PlanningResult(
        query_mode="full", scenario_type="multi_destination", final_answer="青岛、大连海岸五日游",
        trip_request=dict(origin="上海", destinations=["青岛", "大连"], travel_days=5, budget=4000),
        itinerary=dict(day_count=5, day_count_source="user", days=days, budget=dict(limit=4000)),
    ).model_dump(mode="json")


async def test_browser_input_recovery_and_delayed_turn():
    """Local-only browser fixtures. No model, uploads or remote service involved."""
    import asyncio
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    requests, uploads = [], []
    pending, release = asyncio.Event(), asyncio.Event()

    async def route_request(route):
        path = urlsplit(route.request.url).path
        if path == "/api/kb/upload":
            uploads.append(path)
            if len(uploads) == 1:
                return await route.fulfill(status=400, json={"detail": "格式错误"})
            return await route.fulfill(json={"kb": {"sources": ["guide.md"]}, "result": {"files": 1, "chunks": 2}})
        if path != "/api/chat/stream":
            return await serve_workbench_page(route, path)
        body = route.request.post_data_json
        requests.append(body)
        turn = len(requests)
        if turn == 2:
            return await route.fulfill(status=503, json={"code": "MODEL_NOT_CONFIGURED"})
        if turn == 4:
            pending.set()
            await release.wait()
        data = coastal_result() if turn == 5 else browser_result()
        data.update(thread_id=body["thread_id"], run_id=body["run_id"], result_version=f"R{turn}", seq=1)
        return await route.fulfill(content_type="text/event-stream",
                                   body=f"id: 1\nevent: done\ndata: {json.dumps(data)}\n\n")

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport=dict(width=375, height=850), reduced_motion="reduce")
        page.set_default_timeout(5000)
        await page.route("**/*", route_request)
        await page.goto("http://localhost/")

        cdp = await page.context.new_cdp_session(page)

        async def compose(selector, value):
            # A synthetic compositionstart leaves Enter as a regular textarea newline.
            await page.fill(selector, "")
            await page.focus(selector)
            await cdp.send("Input.imeSetComposition", {
                "text": value, "selectionStart": len(value), "selectionEnd": len(value),
            })
            await cdp.send("Input.dispatchKeyEvent", {
                "type": "rawKeyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 229,
            })
            await cdp.send("Input.insertText", {"text": value})
            await cdp.send("Input.dispatchKeyEvent", {
                "type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13,
            })
            assert await page.input_value(selector) == value

        await page.press("#conditionsToggle", "Enter")
        await page.fill("#fieldOrigin", "杭州")
        await page.fill("#fieldDest", "上海")
        await page.click("#swapCitiesBtn")
        await page.fill("#fieldDate", "2027-05-01")
        await page.fill("#fieldBudget", "1500")
        await page.fill("#fieldDays", "3")
        pref = page.locator('[data-pref="美食寻味"]')
        await pref.click()
        await pref.click()
        assert await pref.get_attribute("aria-pressed") == "false"
        await page.click('[data-pref="深度人文"]')
        await page.click("#conditionsToggle")
        summary = await page.inner_text("#conditionSummary")
        for value in ("上海", "杭州", "2027-05-01", "3 天", "1500 元", "深度人文"):
            assert value in summary
        assert not await page.is_visible("#prefChipsRow")
        await compose("#freeformInput", "西湖")
        assert not requests
        guide = {"name": "guide.md", "mimeType": "text/markdown", "buffer": b"guide"}
        for status in ("导入失败", "已导入"):
            await page.set_input_files("#kbFileInput", guide)
            await playwright.expect(page.locator("#landingUploadStatus")).to_contain_text(status)
            assert await page.is_enabled("#landingUploadBtn") and await page.is_enabled("#uploadZone")
            assert await page.input_value("#freeformInput") == "西湖"
        await page.press("#freeformInput", "Enter")
        await page.wait_for_selector('[data-result-version="R1"]')
        assert len(requests) == 1
        assert requests[0]["message"] == "2027-05-01，从上海出发去杭州旅游，玩 3 天，预算 1500 元，偏好：深度人文。补充说明：西湖"
        await page.click("#talkBtn")
        await compose("#followupInput", "压缩预算")
        assert len(requests) == 1
        await page.press("#followupInput", "Enter")
        await page.wait_for_selector('[data-state="unconfigured"]')
        assert await page.get_attribute("#studioView", "data-result-version") == "R1"
        assert await page.input_value("#followupInput") == "压缩预算"
        await page.click("#chatFeedback [data-settings]")
        assert "guide.md" in await page.inner_text("#kbSourceList")
        await page.click("#reloadConfigBtn")
        await playwright.expect(page.locator("#drawerFeedback")).to_contain_text("已重载")
        await page.keyboard.press("Escape")
        assert await page.locator("#chatFeedback [data-settings]").evaluate("b => b === document.activeElement")
        await page.click("#followupSendBtn")
        await page.wait_for_selector('[data-result-version="R3"]')
        assert requests[2]["thread_id"] == requests[0]["thread_id"]
        await page.click("#talkBtn")
        await page.click('[data-refine-idx="0"]')
        await asyncio.wait_for(pending.wait(), 5)
        await page.click("#newTripBtn")
        await page.click('[data-inspiration-idx="2"]')
        assert await page.input_value("#fieldDest") == "青岛，大连"
        assert await page.input_value("#fieldDays") == "5"
        assert await page.input_value("#fieldBudget") == "4000"
        assert await page.is_editable("#freeformInput") and len(requests) == 4
        await page.click("#landingSubmitBtn")
        await page.wait_for_selector('[data-result-version="R5"]')
        other = requests[4]["thread_id"]
        assert other != requests[0]["thread_id"] and "青岛" in requests[4]["message"]
        assert "青岛，大连" in requests[4]["message"]
        assert await page.locator("#boardContent [data-day]").count() == 5
        assert "青岛" in await page.text_content('[data-day="1"] .day-title')
        assert "大连" in await page.text_content('[data-day="5"] .day-title')
        coastal_board = await page.inner_html("#boardContent")
        chat = await page.inner_text("#chatMessages")
        async def background_title():
            # Inactive threads refresh their history entry when the drawer opens.
            await page.click("#sessionsBtn")
            title = await page.inner_text(f'[data-select-thread="{requests[0]["thread_id"]}"]')
            await page.keyboard.press("Escape")
            return title

        busy = " · 进行中"
        pending_title = await background_title()
        assert pending_title.endswith(busy)

        # The reader cancels the stream after the terminal frame, so Chromium
        # may emit requestfailed even when the correct response was consumed.
        async with page.expect_response(
            lambda res: res.url.endswith("/api/chat/stream")
            and res.request.post_data_json["run_id"] == requests[3]["run_id"]
        ) as delayed:
            release.set()
        assert (await delayed.value).status == 200

        # Wait for R4 to finish while R5 is still selected, even on a slow host.
        async with asyncio.timeout(5):
            while (title := await background_title()).endswith(busy):
                pass
        assert title == pending_title.removesuffix(busy)
        assert await page.inner_text("#chatMessages") == chat
        assert await page.inner_html("#boardContent") == coastal_board
        assert await page.get_attribute("#studioView", "data-result-version") == "R5"
        assert await page.get_attribute("#studioView", "data-thread-id") == other
        await switch_back(page, requests[0]["thread_id"])
        assert await page.get_attribute("#studioView", "data-result-version") == "R4"
        assert len(requests) == 5
        await browser.close()


def test_xingxu_planner_and_verified_turns():
    updated = hangzhou_result(1500)
    updated["itinerary"]["days"][1]["activities"][0].update(
        title="乘车到龙井村喝茶，减少步行", time="10:00", place="龙井村", estimated_cost=60,
    )
    updated["itinerary"]["days"][1]["transport"] = [
        dict(title="公交直达", departure_time="09:00", arrival_time="09:45")
    ]
    js("""
const form = {text:'  ', origin:'', destination:'', date:'', days:'', budget:'', people:'', prefs:[]};
const t = new WorkbenchThread('T1');
assert.equal(compose(form), '');
assert.equal(t.start(compose(form), 10), null);
assert.equal(t.messages.length, 0);
assert.equal(compose({...form,people:'2'}), '2 人同行');
assert.equal(compose({...form,origin:'上海',destination:'杭州',date:'2027-05-01',
  days:'3',budget:'1500',people:'2',prefs:['深度人文'],text:'  西湖  '}),
  '2027-05-01，从上海出发去杭州旅游，玩 3 天，预算 1500 元，2 人同行，偏好：深度人文。补充说明：西湖');
const plan='上海出发，杭州三日游，预算1500元';
const r=t.start(compose({...form,text:plan}),10);
const stage=frame(r,1,'stage',{label:'解析需求'});
await subscribe(t,r,noop,async()=>new Response(stage+stage+
  frame(r,2,'planner',{run_id:'foreign'})+frame(r,2,'planner')+
  frame(r,3,'done',{...fixture[0], result_version:'V1'})));
assert.deepEqual(r.log.map(entry=>entry.seq),[1,2]);
assert.match(board(t),/上海 → 杭州.*1,500.*游览西湖.*龙井村喝茶.*漫步运河/s);
const follow=t.start('第二天减少步行',10);
assert.equal(follow.input.thread_id,'T1');
assert.notEqual(r.input.run_id,follow.input.run_id);
await subscribe(t,follow,noop,async()=>new Response(
  frame(follow,1,'tool_start',{tools:[{name:'route'}]})+
  frame(follow,2,'tool_result',{traces:[{tool:'route'}]})+
  frame(follow,3,'cards',{cards:{transport:[]}})+
  frame(follow,4,'done',{...fixture[1],result_version:'V2'})));
assert.equal(t.state,'ready');
assert.deepEqual(follow.log.map(entry=>entry.event),['tool_start','tool_result','cards']);
assert.equal(t.messages.length,4);
assert.equal(t.messages[0].text,plan);
assert.equal(t.messages[2].text,'第二天减少步行');
assert.match(board(t),/data-day="2".*09:00.*公交直达.*10:00.*减少步行.*CNY 60.*data-day="3"/s);
assert.equal(t.result.result_version,'V2');
""", [hangzhou_result(1500), updated])


def test_rejected_done_and_expiry_preserve_verified_reader():
    js("""
const t=new WorkbenchThread('T1');
t.result=fixture;
t.selectedDay=2;
const prior=board(t);
for(const mutate of [
  x=>delete x.itinerary.days[1].date,
  x=>x.itinerary.days.forEach(day=>day.city='广州'),
  x=>x.itinerary.budget.estimated_total=-1,
  x=>x.itinerary.days[0].evidence_ids=['unknown'],
]){
  const data=structuredClone(fixture);
  mutate(data);
  const r=t.start('新的安排',10);
  await subscribe(t,r,noop,async()=>new Response(frame(r,1,'stage')+
    frame(r,2,'done',{...data,run_id:r.input.run_id,result_version:'bad'})));
  assert.equal(r.code,'INVALID_ITINERARY');
  assert.equal(t.draft,'新的安排');
  assert.equal(t.result,fixture);
  assert.equal(board(t),prior);
}
const r=t.start('第二天减少步行',10);
await subscribe(t,r,noop,async()=>new Response(frame(r,1,'stage')+frame(r,2,'planner',{seq:null})));
assert.equal(t.state,'interrupted');
assert.equal(r.seq,1);
await subscribe(t,r,noop,async(_,opts)=>{
  assert.deepEqual(JSON.parse(opts.body),{thread_id:'T1',run_id:r.input.run_id,after_seq:1});
  return new Response('',{status:410});
});
assert.equal(r.code,'RUN_EXPIRED');
assert.equal(t.result,fixture);
assert.equal(t.draft,'第二天减少步行');
await subscribe(t,r,noop,()=>assert.fail('expired task resumed'));
assert.notEqual(t.start(t.draft,10).input.run_id,r.input.run_id);
""", year_end_result())


@pytest.mark.parametrize("width", [375, 1440])
@pytest.mark.parametrize("days", ["", "3"], ids=["natural-duration", "corrected-duration"])
async def test_browser_xingxu_validation_and_walking_adjustment(width, days):
    from urllib.parse import urlsplit

    playwright = pytest.importorskip("playwright.async_api", reason="Browser host requires Playwright")
    requests = []

    async def serve(route):
        path = urlsplit(route.request.url).path
        if path != "/api/chat/stream":
            return await serve_workbench_page(route, path)
        body = route.request.post_data_json
        requests.append(body)
        result = hangzhou_result(1500)
        if len(requests) == 2:
            result["itinerary"]["days"][1]["activities"][0]["title"] = "改乘公交，减少步行"
        result.update(thread_id=body["thread_id"], run_id=body["run_id"], seq=1,
                      result_version=f"v{len(requests)}")
        await route.fulfill(content_type="text/event-stream",
                            body=f"id: 1\nevent: done\ndata: {json.dumps(result)}\n\n")

    async with playwright.async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport={"width": width, "height": 812}, reduced_motion="reduce")
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.route("**/*", serve)
        await page.goto("http://localhost/")
        await page.click("#landingSubmitBtn")
        await playwright.expect(page.locator("#inputHint")).to_contain_text("请填写旅行条件")
        await page.fill("#freeformInput", "   ")
        await page.press("#freeformInput", "Enter")
        await playwright.expect(page.locator("#freeformInput")).to_be_focused()
        assert not requests and await page.is_visible("#inputHint")
        await page.click("#openDrawerBtn")
        choice = page.locator('[data-default="亲子慢游"]')
        await choice.click()
        assert await choice.get_attribute("aria-pressed") == "true"
        await playwright.expect(page.locator("#saved")).to_contain_text("已保存")
        inherited = page.locator('[data-pref="亲子慢游"]')
        assert await inherited.get_attribute("aria-pressed") == "true"
        await choice.click()
        assert await choice.get_attribute("aria-pressed") == "false"
        assert await inherited.get_attribute("aria-pressed") == "false"
        await page.keyboard.press("Escape")
        await page.click("#sessionsBtn")
        assert "暂无行程" in await page.inner_text("#threadList")
        await page.keyboard.press("Escape")
        await playwright.expect(page.locator("#sessionsBtn")).to_be_focused()
        await page.click("#conditionsToggle")
        await page.fill("#fieldPeople", "2")
        await page.click("#conditionsToggle")
        assert "2 人" in await page.inner_text("#conditionSummary")
        plan = "上海出发，杭州三日游，预算1500元"
        await page.fill("#freeformInput", plan)
        await page.fill("#fieldDays", "31")
        await page.click("#landingSubmitBtn")
        await playwright.expect(page.locator("#inputHint")).to_contain_text("1 至 30")
        await playwright.expect(page.locator("#fieldDays")).to_be_focused()
        assert await page.get_attribute("#fieldDays", "aria-invalid") == "true"
        assert await page.get_attribute("#studioView", "data-thread-id") is None
        await page.click("#sessionsBtn")
        assert await page.locator("[data-select-thread]").count() == 0
        await page.keyboard.press("Escape")
        assert not requests
        await page.fill("#fieldDays", days)
        assert not await page.inner_text("#inputHint")
        await submit_turn(page, "#freeformInput", plan)
        assert len(requests) == 1
        if days:
            assert requests[0]["message"] == "玩 3 天，2 人同行。补充说明：" + plan
        else:
            assert requests[0]["message"] == "2 人同行。补充说明：" + plan
        assert await page.locator("[data-day]:visible").count() == 3
        await page.click('[data-select-day="2"]')
        if width == 375:
            await page.click("#talkBtn")
            assert await page.locator("#chatPane").evaluate(
                "el => Math.abs(el.getBoundingClientRect().bottom - innerHeight) < 1")
        else:
            await page.click("#closeChat")
            assert not await page.is_visible("#chatPane")
            await page.press("#toggleChat", "Enter")
        await submit_turn(page, "#followupInput", "第二天减少步行")
        assert requests[1]["message"] == "第二天减少步行"
        assert requests[1]["thread_id"] == requests[0]["thread_id"]
        assert requests[1]["run_id"] != requests[0]["run_id"]
        assert "减少步行" in await page.inner_text('[data-day="2"]')
        assert plan in await page.text_content("#chatMessages")
        assert not errors
        await browser.close()

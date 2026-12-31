"""Compare workbench frontends in headless Chromium against identical synthetic responses."""

import argparse
import json
import time
from collections import Counter, defaultdict
from contextlib import ExitStack
from math import ceil
from pathlib import Path
from statistics import median

from playwright.sync_api import sync_playwright

from browser_fixtures import RUN, git, serve


def metrics(cdp):
    return {m["name"]: m["value"] for m in cdp.send("Performance.getMetrics")["metrics"]}


def collect(cdp):
    cdp.send("HeapProfiler.collectGarbage")
    m = metrics(cdp)
    return dict(heap_mib=m["JSHeapUsedSize"] / 2**20, nodes=m["Nodes"], listeners=m["JSEventListeners"],
                task_seconds=m["TaskDuration"], script_seconds=m["ScriptDuration"])


def soak(browser, revisions, seconds, save):
    """Run normal two-second polling in independent tabs, without accelerating the clock."""
    with ExitStack() as stack:
        pages = []
        errors = []
        for rev in revisions:
            url, data = stack.enter_context(serve(rev, busy=True))
            page = browser.new_page()
            stack.callback(page.close)
            page.on("pageerror", lambda err: errors.append(str(err)))
            cdp = page.context.new_cdp_session(page)
            cdp.send("Performance.enable")
            page.goto(url + "#jobs")
            page.wait_for_selector("#queue progress")
            pages.append((rev, data, page, cdp))
        start = time.monotonic()
        elapsed = 0
        while True:
            time.sleep(max(0, start + elapsed - time.monotonic()))
            for rev, data, page, cdp in pages:
                if errors or page.evaluate("document.hidden || !$('notice').hidden || !$('queue').querySelector('progress')"):
                    raise RuntimeError(errors or "Polling page unavailable")
                save(dict(revision=rev, scenario="poll", seconds=time.monotonic() - start,
                          requests=data.ticks, **collect(cdp)))
            if elapsed >= seconds:
                return
            elapsed = min(elapsed + 60, seconds)


INIT = """
performance.setResourceTimingBufferSize(2000);
window.slowTasks = [];
new PerformanceObserver(list => {
  for (const entry of list.getEntries()) slowTasks.push(entry);
}).observe({type:'longtask', buffered:true});

// Resolve after a frame containing the requested content has had a chance to paint.
window.measureView = ({target, selector, count, query, day}) => new Promise((resolve, reject) => {
  const start = target ? performance.now() : 0;
  const timeout = setTimeout(() => reject(Error('Timeout ' + location.hash + ' ' + selector +
    ' ' + document.querySelector('#notice')?.textContent)), 45000);
  const check = () => {
    const matches = document.querySelectorAll(selector);
    const status = matches[0]?.closest('.deck')?.nextElementSibling?.querySelector('[data-deck-status]');
    const paged = target !== 'show-all' && count > 50 && matches.length === 50 && status?.textContent.startsWith('已显示 50 / ' + count + ' ');
    if (matches.length !== count && !paged) return;
    if (day && document.querySelector('#dayLabel')?.textContent === day) return;
    if (day && !document.querySelector('#orders').textContent.includes(document.querySelector('#dayLabel').textContent)) return;
    observer.disconnect();
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const end = performance.now();
      clearTimeout(timeout);
      setTimeout(() => {
        const entries = performance.getEntriesByType('resource').filter(e => e.startTime >= start && e.startTime < end);
        const tasks = slowTasks.filter(e => e.startTime >= start && e.startTime < end);
        resolve({ms:end-start, rendered:matches.length, long_tasks:tasks.length, longest_ms:Math.max(0,...tasks.map(e=>e.duration)),
          blocking_ms:tasks.reduce((sum,e)=>sum+Math.max(0,e.duration-50),0),
          elements:document.getElementsByTagName('*').length,
          calls:entries.filter(e=>e.name.includes('/api/')).map(e=>new URL(e.name).pathname),
          resources:entries.length, kib:entries.reduce((sum,e)=>sum+e.encodedBodySize,0)/1024,
          js_kib:entries.filter(e=>new URL(e.name).pathname.endsWith('.js')).reduce((sum,e)=>sum+e.encodedBodySize,0)/1024,
          fcp:performance.getEntriesByName('first-contentful-paint')[0]?.startTime});
      },0);
    }));
  };
  const observer = new MutationObserver(check);
  observer.observe(document,{subtree:true, childList:true, attributes:true});
  if (!target) check();
  else if (target==='filter') {
    const input=document.querySelector('#search');
    input.value=query;
    input.dispatchEvent(new Event('input',{bubbles:true}));
  } else if (target==='show-all') document.querySelector('#list [data-deck-all]').click();
  else if (target==='previous') document.querySelector('#prevDay').click();
  else location.hash=target;
});
window.firstPage = measureView({selector:'#live:not([hidden]) #graph polyline',count:2});
"""


def sample(page, cdp, name, target=None, selector="", count=1, **extra):
    before = metrics(cdp) if target else {}
    if target:
        result = page.evaluate("opts=>measureView(opts)", dict(target=target, selector=selector, count=count, **extra))
    else:
        result = page.evaluate("firstPage")
    after = metrics(cdp)
    for field in ("TaskDuration", "ScriptDuration", "LayoutDuration", "RecalcStyleDuration"):
        result[field] = (after[field] - before.get(field, 0)) * 1000
    if target:
        result.pop("fcp", None)
    elif result.get("fcp") is None:
        # Paint timing can be published after the chart frames. Keep the original end timestamp.
        result["fcp"] = page.evaluate("""async () => {
          for (let i=0; i<5; i++) {
            const paint=performance.getEntriesByName('first-contentful-paint')[0];
            if (paint) return paint.startTime;
            await new Promise(resolve=>requestAnimationFrame(resolve));
          }
          return null;
        }""")
    return dict(scenario=name, **result)


def exercise(browser, url, data, profile, repeat, save, experiment=None):
    mobile = profile == "mobile"
    page = browser.new_page(viewport=dict(width=390, height=844) if mobile else dict(width=1440, height=900),
                            is_mobile=mobile, has_touch=mobile, device_scale_factor=2 if mobile else 1)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda r: errors.append(f"{r.status}: {r.url}") if r.status >= 400 else None)
    page.add_init_script(INIT)
    cdp = page.context.new_cdp_session(page)
    cdp.send("Performance.enable")
    cdp.send("Network.enable")
    cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
    if mobile:
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
        cdp.send("Network.emulateNetworkConditions", dict(offline=False, latency=150,
                                                         downloadThroughput=200000, uploadThroughput=93750))

    def run(*args, **kwargs):
        row = sample(page, cdp, *args, **kwargs)
        if errors:
            raise RuntimeError(errors)
        save(dict(profile=profile, repeat=repeat, **row))

    try:
        data.configure()
        page.goto(url + "#home", timeout=60000)
        run("home")
        if experiment == "delivery":
            return
        if mobile:
            run("history100", "history", "#list [data-run]", 100)
            return
        case = "case/" + RUN + "/mom"
        for count, years in [(100, 5), (500, 10), (1000, None)]:
            data.configure(count)
            run(f"history{count}", "history", "#list [data-run]", count)
            if years:
                data.configure(100, 243 * years)
                run(f"chart{years}", case, "#accountDay #dayLabel")
        run("narrow", "filter", "#list [data-run]", 10, query="动量回测 000")
        run("expand", "filter", "#list [data-run]", 1000, query="")
        data.configure()
        if experiment == "app" and page.locator("#list [data-deck-all]").count():
            run("history-all", "show-all", "#list [data-run]", 1000)
        run("archive500", "factor/single", "[data-archive-card]", 500)
        run("candidates500", "factor/candidates", "[data-candidate-card]", 500)
        if experiment == "layout":
            return
        run("paper", "paper/1", "#orders .records")
        if repeat == 0 and experiment != "app":
            for _ in range(100):
                run("previous", "previous", "#orders .records", day=page.locator("#dayLabel").text_content())
            run("warm-home", "home", "#live:not([hidden]) #graph polyline", 2)
            for i in range(101):
                if i and i % 2:
                    run("switch-history", "history", "#list [data-run]", 100)
                elif i:
                    run("switch-home", "home", "#live:not([hidden]) #graph polyline", 2)
                if i % 20 == 0:
                    save(dict(profile=profile, scenario="memory", switches=i, **collect(cdp)))
    except Exception:
        print("Page", page.url, errors[:5], page.locator("#notice").text_content(), flush=True)
        raise
    finally:
        page.close()


def burst(browser, url, data, profile, repeat, save):
    """Change routes before the previous list response arrives. Check the final view."""
    page = browser.new_page(viewport=dict(width=1440, height=900))
    requests = {}
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")

    def started(event):
        if event["request"]["url"] == url + "api/runs":
            requests[event["requestId"]] = "pending"

    def finished(event):
        if event["requestId"] in requests:
            requests[event["requestId"]] = "complete"

    def failed(event):
        if event["requestId"] in requests:
            requests[event["requestId"]] = "canceled" if event.get("canceled") else event["errorText"]

    try:
        page.goto(url + "#home")
        page.wait_for_selector("#live:not([hidden]) #graph polyline", state="attached")
        cdp.on("Network.requestWillBeSent", started)
        cdp.on("Network.loadingFinished", finished)
        cdp.on("Network.loadingFailed", failed)
        data.delay = .25
        page.evaluate("""async () => {
          for (let i=0; i<9; i++) {
            location.hash=i%2?'home':'history';
            await new Promise(done => setTimeout(done, 50));
          }
        }""")
        page.locator("#list [data-run]").nth(49).wait_for(state="attached")
        page.wait_for_load_state("networkidle")
        counts = Counter(requests.values())
        if (errors or len(requests) != 9 or counts["complete"] + counts["canceled"] != 9
                or not page.evaluate("$('notice').hidden && location.hash==='#history'")):
            raise RuntimeError((errors, counts, page.url))
        save(dict(profile=profile, repeat=repeat, scenario="burst", complete=counts["complete"],
                  canceled=counts["canceled"]))
    finally:
        data.delay = 0
        page.close()


SCROLL_CHECK = """async () => {
  const frame = () => new Promise(done => requestAnimationFrame(done));
  const settle = async () => {for(let i=0; i<5; i++) await frame();};
  const cards = [...document.querySelectorAll('#list [data-run]')];
  await settle();
  const height = () => document.documentElement.scrollHeight;
  const initial = height();
  const jumps = [];
  for (const i of [499, 998, 249, 750, 2]) {
    const card=cards[i];
    card.scrollIntoView({block:'center',behavior:'instant'});
    await settle();
    const rect = card.getBoundingClientRect();
    const box=card.querySelector('[data-pick]');
    box.focus();
    await settle();
    const pos=box.getBoundingClientRect();
    jumps.push({i,focus:document.activeElement===box,
      visible:pos.y>=0 && pos.bottom<=innerHeight, drift:rect.top+rect.height/2-innerHeight/2});
  }
  scrollTo(0,0);
  await settle();
  const intervals = [];
  let last = await frame();
  for(let n=0;n<1000 && Math.ceil(scrollY+innerHeight)<height();n++){
    scrollBy(0,Math.ceil(innerHeight*.75));
    const stamp=await frame();
    intervals.push(stamp-last);
    last=stamp;
  }
  await settle();
  intervals.sort((a,b)=>a-b);
  return {initial, final:height(), jumps, frames:intervals.length, bottom:Math.ceil(scrollY+innerHeight)>=height(),
    slow:intervals.filter(x=>x>50.5).length, p95:intervals[Math.ceil(intervals.length*.95)-1],
    max:intervals.at(-1)};
}"""


def scroll(browser, url, data, profile, repeat, save, experiment):
    width, height = (390, 844) if profile == "mobile" else (1440, 900)
    data.configure(1000)
    page = browser.new_page(viewport=dict(width=width, height=height), is_mobile=profile == "mobile")
    try:
        page.goto(url + "#history")
        page.locator("#list [data-run]").nth(49).wait_for(state="attached")
        show_all = page.locator("[data-deck-all]")
        if show_all.count():
            show_all.click()
        page.locator("#list [data-run]").nth(999).wait_for(state="attached")
        row = page.evaluate(SCROLL_CHECK)
        if not row["bottom"] or not all(j["focus"] and j["visible"] for j in row["jumps"]):
            raise RuntimeError(row)
        save(dict(profile=profile, scenario=experiment, repeat=repeat, **row))
    finally:
        page.close()


def diagnose(browser, revision, experiment, repeats, save):
    """Rotate controls and variants to reduce order effects."""
    variants = ["original", "bundle", "gzip", "bundle-gzip"] if experiment == "delivery" else ["original", "offscreen"]
    if experiment == "scroll":
        variants.append("offscreen-300")
    test = scroll if experiment == "scroll" else exercise
    with ExitStack() as stack:
        servers = {key: stack.enter_context(serve(revision, variant=key)) for key in variants}
        for profile in (["desktop"] if experiment == "layout" else ["desktop", "mobile"]):
            for n in range(repeats):
                offset = n % len(variants)
                for key in variants[offset:] + variants[:offset]:
                    def record(row, variant=key):
                        save(dict(revision=revision, variant=variant, **row))

                    test(browser, *servers[key], profile, n, record, experiment=experiment)


def compare(browser, revisions, profile, repeats, save, app=False):
    server = serve
    if app:
        from browser_app import serve_app
        server = serve_app
    with ExitStack() as stack:
        servers = {rev: stack.enter_context(server(rev)) for rev in revisions}
        test = burst if profile == "burst" else exercise
        for n in range(repeats):
            offset = n % len(revisions)
            for rev in revisions[offset:] + revisions[:offset]:
                def record(row, rev=rev):
                    save(dict(revision=rev, **row))

                test(browser, *servers[rev], profile, n, record, **({"experiment": "app"} if app else {}))


def report(path):
    groups = defaultdict(list)
    with path.open() as stream:
        for row in map(json.loads, stream):
            key = (row["revision"][:7], row.get("profile", "soak"), row.get("variant", ""), row["scenario"])
            groups[key].append(row)
    for key, rows in sorted(groups.items()):
        label = " ".join(filter(None, key))
        if "ms" in rows[0]:
            values = sorted(row["ms"] for row in rows)
            p95 = values[ceil(.95 * len(rows)) - 1]
            print(f"{label}  n={len(rows)}  P50={median(values):.1f} ms  P95={p95:.1f} ms")
        elif key[-1] == "scroll":
            print(f"{label}  height={median(r['initial'] for r in rows)} → {median(r['final'] for r in rows)} px")
        elif key[-1] == "burst":
            print(f"{label}  canceled={sum(r['canceled'] for r in rows)}  completed={sum(r['complete'] for r in rows)}")
        else:
            first, last = rows[0], rows[-1]
            print(f"{label}  heap={first['heap_mib']:.3f} → {last['heap_mib']:.3f} MiB"
                  f"  nodes={first['nodes']} → {last['nodes']}  listeners={first['listeners']} → {last['listeners']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("refs", nargs="+", help="Local Git revisions whose static files will be served")
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--profile", default="desktop",
                        choices=["desktop", "mobile", "burst", "both", "layout", "scroll", "delivery"])
    parser.add_argument("--app", action="store_true", help="Use the revision's ASGI app for page comparisons")
    parser.add_argument("--soak", type=int, default=0, help="Run the live polling test for N seconds instead")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.app and (args.soak or args.profile not in ("desktop", "mobile", "both")):
        parser.error("--app requires desktop, mobile or both without --soak")
    if args.repeats < 1 or args.soak < 0:
        parser.error("repeats must be positive and soak must be nonnegative")
    revisions = [git("rev-parse", "--verify", "--end-of-options", ref+"^{commit}").decode().strip() for ref in args.refs]
    with sync_playwright() as playwright, args.output.open("x") as stream:
        browser = playwright.chromium.launch()

        def save(row):
            print(json.dumps(dict(chromium=browser.version, **row)), file=stream, flush=True)
            if row["scenario"] not in {"home", "poll", "burst", "scroll"}:
                return
            progress = round(row["seconds"]) if "seconds" in row else row["repeat"] + 1
            print(row["revision"][:7], row.get("profile", "soak"), row.get("variant", ""), progress, flush=True)

        try:
            if args.soak:
                soak(browser, revisions, args.soak, save)
            elif args.profile in {"layout", "scroll", "delivery"}:
                for revision in revisions:
                    diagnose(browser, revision, args.profile, args.repeats, save)
            else:
                profiles = ["desktop", "mobile"] if args.profile == "both" else [args.profile]
                for profile in profiles:
                    compare(browser, revisions, profile, args.repeats, save, args.app)
        finally:
            browser.close()
    report(args.output)


if __name__ == "__main__":
    main()

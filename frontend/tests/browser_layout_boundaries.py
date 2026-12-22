"""实际测量侧栏键盘焦点、知识库长标题和管理分类在视口变化后的表现。"""
import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_operations_states import stats_row
from browser_resource_feedback import Resources


def settle(page):
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def luminance(rgb):
    channels = [int(n) / 255 for n in re.findall(r"\d+", rgb)[:3]]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def check_focus(page, base, baseline):
    page.goto(base + "/", wait_until="networkidle")
    target = page.locator("#desktop-navigation").get_by_role("link", name="文件空间")
    for _ in range(24):
        page.keyboard.press("Tab")
        if target.evaluate("el => el === document.activeElement"):
            break
    expect(target).to_be_focused()
    result = target.evaluate("""el => {
      const s = getComputedStyle(el), r = el.getBoundingClientRect()
      const extension = parseFloat(s.outlineWidth) + parseFloat(s.outlineOffset)
      let background, clipped = []
      for(let p=el.parentElement; p; p=p.parentElement){
        const style = getComputedStyle(p)
        if(!background && style.backgroundColor !== 'rgba(0, 0, 0, 0)') background = style.backgroundColor
        const b = p.getBoundingClientRect(), left = b.left+p.clientLeft, top = b.top+p.clientTop
        if((style.overflowX !== 'visible' && (r.left-extension < left || r.right+extension > left+p.clientWidth))
           || (style.overflowY !== 'visible' && (r.top-extension < top || r.bottom+extension > top+p.clientHeight)))
          clipped.push(p.className || p.tagName)
      }
      return {color:s.outlineColor, background, width:s.outlineWidth, offset:s.outlineOffset,
        visible:el.matches(':focus-visible'), style:s.outlineStyle, clipped}
    }""")
    ratio = (luminance(result["background"]) + 0.05) / (luminance(result["color"]) + 0.05)
    result["contrast"] = round(ratio, 3)
    assert result["visible"] and result["style"] == "solid"
    assert result["width"] == result["offset"] == "3px"
    assert (ratio < 3 if baseline else ratio >= 3), result
    assert not result["clipped"], result
    return result


def check_title(page, base, title, baseline, screenshot, library_id="library"):
    page.goto(f"{base}/knowledge?kb={library_id}", wait_until="networkidle")
    heading = page.locator(".knowledge-summary h2")
    expect(heading).to_have_text(title)
    measurements = []
    for width in (1440, 1280, 390):
        page.set_viewport_size({"width": width, "height": 940})
        settle(page)
        heading.locator("xpath=ancestor::*[contains(@class,'knowledge-summary')][1]").scroll_into_view_if_needed()
        geometry = heading.evaluate("""h => {
          const t=h.firstChild, panel=h.closest('.knowledge-summary').getBoundingClientRect()
          function measure(start,end){
            const range=document.createRange()
            range.setStart(t,start); range.setEnd(t,end)
            return Array.from(range.getClientRects(), r=>({left:r.left,right:r.right,top:r.top,bottom:r.bottom}))
          }
          const rects=measure(0,t.length)
          return {width:innerWidth, left:panel.left, right:panel.right, title_chars:t.length,
            lines:rects.length, first_char:measure(0,1)[0], last_char:measure(t.length-1,t.length)[0],
            max_right:Math.max(...rects.map(r=>r.right)), min_left:Math.min(...rects.map(r=>r.left)),
            fits:rects.every(r=>r.left>=panel.left && r.right<=panel.right && r.top>=panel.top && r.bottom<=panel.bottom)}
        }""")
        measurements.append(geometry)
        assert geometry["title_chars"] == 100
        if not baseline:
            assert geometry["fits"], geometry
        if width == 390 and screenshot:
            page.screenshot(path=screenshot)
    if baseline:
        assert all(not m["fits"] for m in measurements if m["width"] in (390,1280)), measurements
    return {"title": title, "sizes": measurements}


def check_tabs(page, base, baseline, screenshot):
    results = []
    for route in ("/logs", "/stats", "/system"):
        page.set_viewport_size({"width": 1440, "height": 940})
        page.goto(base + route, wait_until="networkidle")
        nav = page.get_by_role("navigation", name="管理分类")
        expect(nav.get_by_role("link")).to_have_count(7)
        page.locator(".management-content button:visible").first.focus()
        page.evaluate("window.qaFocus = document.activeElement")
        page.set_viewport_size({"width": 390, "height": 940})
        settle(page)
        geo = nav.evaluate("""el=>{
          const nav=el.getBoundingClientRect(), a=el.querySelector('[aria-current=page]').getBoundingClientRect()
          return {bar:[nav.left,nav.right], link:[a.left,a.right], visible:a.left>=nav.left-1 && a.right<=nav.right+1,
            focus_same:window.qaFocus===document.activeElement, auto_scroll:el.scrollLeft}
        }""")
        if not baseline:
            assert geo["visible"] and geo["focus_same"], (route, geo)
            if route == "/stats" and screenshot:
                page.screenshot(path=screenshot)
            nav.hover()
            page.mouse.wheel(-800, 0)
            page.wait_for_function("document.querySelector('.management-categories').scrollLeft < 1")
            settle(page)
            geo["manual_scroll"] = nav.evaluate("el=>el.scrollLeft")
            assert geo["manual_scroll"] == 0
        results.append({"route":route, **geo})
    if baseline:
        assert not results[1]["visible"] and not results[2]["visible"], results
    return results


def round_of_checks(browser, base, number, baseline, output):
    run = Resources(browser, base, number)
    page = run.page
    title = "A" + ("W" if number == 1 else "M") * 98 + "Z"
    run.bases[0]["name"] = title
    perms = ["files:read", "rag:read", "rag:write", "agents:manage", "skills:manage", "evaluations:read",
             "users:manage", "roles:manage", "logs:read", "stats:read", "system:read"]
    run.context.route("**/auth/me", lambda r:r.fulfill(json=dict(id="qa",membership_id="member",
                      username="qa", display_name="隔离验收", org={"id":"layout","name":"验收组织"},
                      is_system_admin=True, authz_version=1, permissions=perms)))
    run.context.route("**/logs/**", lambda r:r.fulfill(json={"items":[],"total":0}))
    run.context.route("**/stats/overview", lambda r:r.fulfill(json=stats_row(number,10)))
    run.context.route("**/system/health", lambda r:r.fulfill(json={"dependencies":{},"version":"test"}))
    run.context.route("**/agents/executors", lambda r:r.fulfill(json={"items":[]}))
    result = {6:check_focus(page, base, baseline)}
    if output and not baseline:
        page.locator("#desktop-navigation").screenshot(path=output/f"qa06-focus-{number}.png")
    result[14] = check_title(page, base, title, baseline, output/f"qa14-title-{number}.png" if output and not baseline else None)
    result[16] = check_tabs(page, base, baseline, output/f"qa16-tabs-{number}.png" if output and not baseline else None)
    run.close()
    return result


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url",required=True)
    parser.add_argument("--baseline",action="store_true")
    parser.add_argument("--evidence",type=Path)
    args=parser.parse_args()
    stage="before" if args.baseline else "fixed"
    if args.evidence:
        args.evidence.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        rows=[round_of_checks(browser,args.base_url.rstrip("/"),n,args.baseline,args.evidence) for n in (1,2)]
        for issue in (6,14,16):
            report={"browser":browser.version,"mode":"isolated Chromium with controlled API responses",
                    "stage":stage,"rounds":[{"round":n,"measurements":r[issue]} for n,r in enumerate(rows,1)]}
            if args.evidence:
                (args.evidence/f"qa{issue:02d}-{stage}.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
            print(f"QA-{issue:02d} {stage}: 2 rounds verified")
        browser.close()

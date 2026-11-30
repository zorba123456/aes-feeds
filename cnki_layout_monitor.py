"""知网版式监测：每晚抓完存指纹，结构变化时告警。

设计要点（§2026-12-01）：
- 知网页面异步：先期号树、后文章列表；刚打开可能停在网络首发或空目录。
  所以**只用「已成功抓到当期目录」页面的结构特征**做指纹，不拿半渲染页面比。
- 指纹 = 期号树 / 文章行 / 标题 / 作者 / 页码 各自的选择器是否命中（结构），
  不含条数与文字内容 → 内容更新不会误报。
- 首轮只建基线；之后结构键集合变化才告警（macOS 通知 + 通知中心 report）。
- 历史保留最近 120 天，方便回溯「哪天变的」。
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
SNAPSHOT_PATH = os.path.join(PROJECT_ROOT, "data", "cnki_layout_snapshots.json")
KEEP_DAYS = 120
SELECTOR_SET = {
    "issue_tree": "#YearIssueTree",
    "year_group": "#YearIssueTree dl",
    "issue_link": '#YearIssueTree a[id^="yq"]',
    "net_first_group": "#YearIssueTree dl#NetFirstYear",
    "catalog_box": "#CataLogContent",
    "catalog_row": "#CataLogContent dd",
    "title_link": "#CataLogContent dd span.name a",
    "author": "#CataLogContent dd .author",
    "page_meta": "#CataLogContent dd .company",
    "date_list": "span.date-list",
}


def load_snapshots():
    if os.path.exists(SNAPSHOT_PATH):
        try:
            with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_snapshots(data):
    cutoff = (datetime.now() - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    for code in list(data):
        data[code] = [s for s in data.get(code, []) if s.get("date", "") >= cutoff][-KEEP_DAYS:]
    os.makedirs(os.path.dirname(SNAPSHOT_PATH), exist_ok=True)
    tmp = SNAPSHOT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SNAPSHOT_PATH)


def page_layout_fingerprint(page):
    """返回 {特征名: 是否命中} —— 纯结构，不含条数/文字。"""
    selectors = json.dumps(SELECTOR_SET, ensure_ascii=False)
    js = "() => Object.fromEntries(Object.entries(" + selectors + ").map(([name, selector]) => [name, document.querySelector(selector) !== null]))"
    try:
        return page.evaluate(js)
    except Exception:
        return None


def layout_key(fp):
    if fp is None:
        return None
    return ",".join(sorted(k for k, v in fp.items() if v))


def check_layout(page, code, name, snapshot_data=None, today=None):
    """抓完一刊后调用。返回 (status, detail)。

    status: "baseline"（首轮建基线）| "same" | "changed" | "empty"（页面没读到，不记）
    """
    fp = page_layout_fingerprint(page)
    if (not fp or not fp.get("catalog_box") or not fp.get("catalog_row")
            or not fp.get("title_link") or not fp.get("issue_link")
            or not fp.get("date_list")):
        return "empty", "当期目录未读到，跳过版式记录"
    try:
        if page.evaluate("() => !!document.querySelector('#YearIssueTree dl#NetFirstYear.cur')"):
            return "empty", "当前仍是网络首发视图，跳过正刊版式记录"
    except Exception:
        return "empty", "当前视图未核实，跳过版式记录"
    key = layout_key(fp)
    today = today or datetime.now().strftime("%Y-%m-%d")
    data = snapshot_data if snapshot_data is not None else load_snapshots()
    hist = data.get(code, [])
    last = hist[-1] if hist else None
    if not last:
        hist.append({"date": today, "key": key, "fp": fp})
        data[code] = hist
        status, detail = "baseline", "建立版式基线"
    elif last.get("key") == key:
        if last.get("date") == today:
            last["fp"] = fp
        else:
            hist.append({"date": today, "key": key, "fp": fp})
        data[code] = hist
        status, detail = "same", "版式未变"
    else:
        hist.append({"date": today, "key": key, "fp": fp})
        data[code] = hist
        changed = sorted(set((last.get("key") or "").split(",")) ^ set(key.split(",")))
        status, detail = "changed", f"版式结构变化: {', '.join(c for c in changed if c) or '未知'}"
    if snapshot_data is None:
        save_snapshots(data)
    return status, detail


def notify_layout_change(changes):
    """changes: [(code, name, detail)]"""
    if not changes:
        return
    lines = [f"{name}({code}): {detail}" for code, name, detail in changes]
    msg = "知网页面结构可能改版，请检查抓取结果：\n" + "\n".join(lines[:8])
    try:
        script = ('display notification ' + json.dumps(msg[:200], ensure_ascii=False)
                  + ' with title "知网版式变化告警" sound name "Glass"')
        subprocess.run(["osascript", "-e", script], check=False)
    except Exception:
        pass
    cli = os.path.expanduser("~/coding/notification-hub/notify_cli.py")
    if os.path.exists(cli):
        try:
            subprocess.run([sys.executable, cli, "--source", "cnki_layout", "--level", "error",
                            "--no-banner", "--type", "report", "--title", "知网版式变化告警",
                            "--msg", msg[:600], "--result", f"{len(changes)} 刊结构变化"],
                           check=False, capture_output=True)
        except Exception:
            pass


def report_summary():
    data = load_snapshots()
    today = datetime.now().strftime("%Y-%m-%d")
    print(f"版式快照文件: {SNAPSHOT_PATH}")
    for code, hist in sorted(data.items()):
        if not hist:
            continue
        last = hist[-1]
        since = last["date"]
        print(f"  {code}: 最近记录 {since} | 历史 {len(hist)} 条")
    missing = [c for c, h in data.items() if not h or h[-1]["date"] != today]
    if missing:
        print(f"  今日尚无记录: {', '.join(sorted(missing))}")


if __name__ == "__main__":
    report_summary()

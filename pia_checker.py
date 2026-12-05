"""チケットぴあ リセール／追加販売ウォッチ

見ているもの（どれかが変わったらntfyでスマホに通知）:
  1. リセール出品があるか（ぴあのリセール枠 block.do の中身）
  2. 「予定枚数終了」の数が減ったか（＝追加販売・戻り席）
  3. イベントに新しい販売（一般発売など）が増えたか

自動購入はしない。通知をタップするとぴあのページが開くので、そこから自分で買う。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent
CONFIG = ROOT / "pia_watch.json"
STATE = ROOT / "pia_state.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
JST = timezone(timedelta(hours=9))


def now() -> str:
    return datetime.now(JST).strftime("%m/%d %H:%M")


def get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ja"})
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.read().decode("utf-8", errors="replace")


def page_url(ev: str, rls: str) -> str:
    return f"https://t.pia.jp/pia/ticketInformation.do?eventCd={ev}&rlsCd={rls}"


def event_url(ev: str) -> str:
    return f"https://t.pia.jp/pia/event/event.do?eventCd={ev}"


def resale_url(ev: str, rls: str) -> str:
    q = (f"ver=2&rb_eventCd%5B%5D={ev}&rb_rlsCd%5B%5D={rls}&pageType%5B%5D=rls"
         f"&saleStatus%5B%5D=19&eventCd%5B%5D={ev}&rlsCd%5B%5D={rls}"
         f"&dispMode%5B%5D=responsive&noConvert=true")
    return f"https://t.pia.jp/pia/resale/purchase/block.do?{q}"


def send_push(title: str, message: str, url: str) -> None:
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        print(f"[push] NTFY_TOPIC未設定のため送らず: {title}")
        return
    body = {"topic": topic, "title": title, "message": message, "priority": 5,
            "tags": ["ticket"], "click": url,
            "actions": [{"action": "view", "label": "ぴあを開く", "url": url}]}
    req = urllib.request.Request(
        "https://ntfy.sh/", data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "pia-watch"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as res:
        res.read()
    print(f"[push] 送信: {title}")


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def check(w: dict, st: dict) -> None:
    ev, rls, name = w["eventCd"], w["rlsCd"], w["name"]
    url = page_url(ev, rls)

    # 1. リセール
    body = get(resale_url(ev, rls))
    txt = text_of(body)
    has_resale = len(txt) > 0
    h = hashlib.sha1(txt.encode()).hexdigest() if has_resale else ""
    if has_resale and h != st.get("resale_hash"):
        price = "、".join(sorted(set(re.findall(r"[\d,]+円", txt)))[:3])
        send_push(f"🎫 リセール出品！ {name}", f"{price or 'リセールが出ました'}　今すぐタップ", url)
    st["resale_hash"] = h
    if has_resale:
        st["resale_text"] = txt[:400]
        st["resale_seen"] = now()
    print(f"[resale] {'あり' if has_resale else 'なし'}")

    # 2. 予定枚数終了の数
    page = get(url)
    n = page.count("予定枚数終了")
    old = st.get("soldout_count")
    # ぴあが待ち画面などの別ページを返すことがあるので、ふつうの販売ページか確かめる
    if ev not in page or "席種" not in page:
        print(f"[soldout] いつもと違うページだったので今回は判定しない（{len(page)}文字）")
        return
    sell = len(re.findall(r"発売中|残りわずか|空席あり|購入する|予約する", page))
    old_sell = st.get("selling_count")
    selling = old_sell is not None and sell > old_sell
    if old is not None and n < old and selling:
        send_push(f"🎫 追加販売かも！ {name}", f"「予定枚数終了」が{old}→{n}に減りました", url)
    elif old is not None and n < old:
        print(f"[soldout] {old}→{n}に減ったが販売中の表示がないので通知しない")
        return  # 基準値は変えない
    st["soldout_count"] = n
    st["selling_count"] = sell
    print(f"[soldout] 予定枚数終了 {n}件")

    # 3. 新しい販売（rlsCd）
    try:
        evp = get(event_url(ev))
        rlss = sorted(set(re.findall(r"rlsCd=(\d{3})", evp)))
        known = st.get("rls_list")
        new = [r for r in rlss if known is not None and r not in known]
        if new:
            send_push(f"🎫 新しい販売が追加 {name}", f"販売コード {','.join(new)} が増えました",
                      page_url(ev, new[0]))
        st["rls_list"] = sorted(set(rlss) | set(known or []))
    except Exception as e:  # イベントページは補助なので失敗しても続ける
        print(f"[event] 取得失敗: {e}")


def main() -> None:
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    for w in cfg["watches"]:
        if not w.get("active", True):
            continue
        key = f'{w["eventCd"]}_{w["rlsCd"]}'
        st = state.setdefault(key, {})
        try:
            check(w, st)
            st["fail"] = 0
            st["last_ok"] = now()
        except Exception as e:
            st["fail"] = st.get("fail", 0) + 1
            print(f"[error] {w['name']}: {e}", file=sys.stderr)
            if st["fail"] == 5:  # 連続で失敗したら1回だけ知らせる
                send_push(f"⚠️ ぴあ監視が止まっています", f"{w['name']}：{e}"[:200],
                          page_url(w["eventCd"], w["rlsCd"]))
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

import json
from datetime import datetime, timezone, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

import streamlit as st


st.set_page_config(
    page_title="AI Trading Decision System",
    layout="wide",
)

# Original photograph, responsive layout; no generated portrait or image edits.
from pathlib import Path
import base64

# Both photographs are kept byte-for-byte and must stay on the dashboard in every release
# (guarded by tests/test_dashboard_photos.py).
PHOTO_FILES = ('dashboard_photo.jpeg', 'dashboard_photo_2.jpeg')


def load_photo(name):
    path = Path(__file__).resolve().parent / 'assets' / name
    return base64.b64encode(path.read_bytes()).decode('ascii') if path.exists() else ''


photos = [load_photo(name) for name in PHOTO_FILES]
st.markdown('<style>\n.v3-hero{display:flex;align-items:center;justify-content:space-between;gap:24px;padding:22px 26px;margin-bottom:22px;border:1px solid #dce5f2;border-radius:22px;background:linear-gradient(120deg,#eef5ff 0%,#fff 78%);color:#14253d}\n.v3-hero h1{font-size:clamp(22px,3.1vw,38px);line-height:1.15;margin:10px 0!important;padding:0!important;color:#14253d}\n.v3-hero p{margin:8px 0;color:#4b607a;font-size:14px}.v3-label{display:inline-block;background:#173c6b;color:white;border-radius:30px;padding:5px 12px;font-size:12px;letter-spacing:.08em}\n.v3-photos{display:flex;gap:14px;align-items:flex-end;flex-shrink:0}\n.v3-photo{width:148px;aspect-ratio:3/4;object-fit:cover;display:block;border-radius:14px;border:3px solid #fff;box-shadow:0 8px 22px #173c6b24;flex-shrink:0}\n.v3-photo+.v3-photo{transform:translateY(-10px)}\n@media(max-width:560px){.v3-hero{padding:16px;gap:12px}.v3-photos{gap:8px}.v3-photo{width:64px;border-width:2px}.v3-photo+.v3-photo{transform:translateY(-6px)}.v3-hero p{font-size:11px}.v3-label{font-size:10px}}\n</style>', unsafe_allow_html=True)
photo_html = '<div class="v3-photos">' + ''.join(
    f'<img class="v3-photo" src="data:image/jpeg;base64,{photo}" alt="ภาพประจำ dashboard">'
    for photo in photos if photo) + '</div>'
st.markdown(f'<section class="v3-hero"><div><span class="v3-label">AI TRADING · H1CON_F1TP30_V1 · V3</span><h1>AI Trading<br>Decision System</h1><p>XAUUSD · H4 / H1 / M15 / M5</p><p>ระบบหลัก: H1CON + F1 · TP30/SL12 · Shadow: ASIA · EDGE · BREAK</p><p>ข้อมูล MT5 · ประเมินด้วย Python · PAPER ONLY</p></div>{photo_html}</section>', unsafe_allow_html=True)


def fetch_latest():
    url = str(st.secrets["SUPABASE_URL"]).rstrip("/")
    key = str(st.secrets["SUPABASE_SECRET_KEY"]).strip()

    endpoint = (
        url + "/rest/v1/market_latest"
        "?symbol=eq.XAUUSD&timeframe=eq.M15&select=*"
    )
    request = Request(
        endpoint,
        headers={
            "apikey": key,
            "User-Agent": "AITrading-Streamlit/1.0",
            "Accept": "application/json",
        },
    )

    with urlopen(request, timeout=10) as response:
        rows = json.load(response)

    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("Expected one XAUUSD M15 snapshot")

    row = rows[0]
    snapshot = row["snapshot"]

    if (
        row["symbol"] != "XAUUSD"
        or row["timeframe"] != "M15"
        or snapshot["market"]["symbol"] != "XAUUSD"
        or snapshot["market"]["timeframe"] != "M15"
        or snapshot["analysis"]["status"] != "PROCESSED"
        or snapshot["mode"] != "READ_ONLY"
    ):
        raise ValueError("Invalid snapshot")

    return row


MAIN_POLICY = "H1CON_F1TP30_V1"
SHADOW_POLICY = "ASIA_BOX_V1+H1M15_EDGE_V1+H1BOX_M15_BREAK_V1"
SHADOW_NAMES = {"ASIA_BOX_V1": "ASIA", "H1M15_EDGE_V1": "EDGE", "H1BOX_M15_BREAK_V1": "BREAK"}
B2_POLICY = "B2_NR4_V1"
OLD_SHADOW_POLICY = "H1CON_RAW_V1"


def _nth_sunday(year, month, n):
    d = datetime(year, month, 1, tzinfo=timezone.utc)
    first = d + timedelta(days=(6 - d.weekday()) % 7)
    return first + timedelta(days=7 * (n - 1))


def new_york_offset_hours(now_utc):
    """US DST without tz database: 2nd Sunday of March 07:00 UTC to 1st Sunday of November 06:00 UTC."""
    start = _nth_sunday(now_utc.year, 3, 2) + timedelta(hours=7)
    end = _nth_sunday(now_utc.year, 11, 1) + timedelta(hours=6)
    return -4 if start <= now_utc < end else -5


def gold_market_open(now_utc):
    """Hours in which the MT5 feed is expected (New York time): quotes stop at 16:58 and return at the 18:00
    reopen (accepted from the reopen since the V3 package); the week starts Sunday ~21:00 and ends Friday 16:58.
    Outside these hours a missing quote is normal and no alert is shown."""
    ny = now_utc + timedelta(hours=new_york_offset_hours(now_utc))
    minute = ny.hour * 60 + ny.minute
    if ny.weekday() == 5:
        return False
    if ny.weekday() == 6:
        return minute >= 21 * 60
    if ny.weekday() == 4 and minute >= 16 * 60 + 55:
        return False
    return not (16 * 60 + 55 <= minute < 18 * 60 + 15)


def show_feed_alert(quote_time):
    """Prominent alert when quotes stop arriving while the gold market is open."""
    now = datetime.now(timezone.utc)
    if not isinstance(quote_time, (int, float)):
        st.error("⚠️ ไม่พบเวลาราคาล่าสุดจาก MT5 — ตรวจ MT5 และ EA AI_DataSender บน VPS")
        return
    age_min = (now.timestamp() - quote_time) / 60
    if gold_market_open(now) and age_min > 10:
        st.error(f"⚠️ ราคาหยุดส่งมาแล้ว {age_min:,.0f} นาที ขณะที่ตลาดทองเปิดอยู่ — "
                 "ตรวจว่า MT5 เปิดอยู่ และ EA AI_DataSender ยังอยู่บนกราฟ (ระบบจะไม่เข้าไม้จนกว่าราคาจะกลับมา)")
    elif not gold_market_open(now):
        st.info(f"ตลาดทองปิดอยู่ (วันหยุด/ช่วงพักรายวัน) • ราคาล่าสุดเมื่อ {age_min:,.0f} นาทีก่อน")


def show_system_banner(diagnostics):
    policy = (diagnostics or {}).get("policy")
    bangkok = timezone(timedelta(hours=7))
    if policy == MAIN_POLICY:
        since = diagnostics.get("main_policy_since")
        since_text = datetime.fromtimestamp(since, bangkok).strftime("%d/%m/%Y %H:%M") if since else "—"
        st.success(f"✅ ระบบหลัก: **{MAIN_POLICY}** — H1CON ไม่มี AI + ตัวกรอง F1 (ปิด H1 ล่าสุดต้องอยู่ฝั่งเทรนด์ของ EMA50), TP 30 / SL 12, ถือครั้งละไม้ "
                   f"• เริ่มใช้ตั้งแต่ {since_text} น.")
        shadow = diagnostics.get("shadow_policy")
        if shadow == SHADOW_POLICY:
            st.info("🔍 Shadow 3 ตัว (จำลองคู่ขนาน ไม่มีผลต่อระบบหลัก) — **ASIA**: เบรกกรอบ Asian ช่วงลอนดอน/นิวยอร์กเปิด · "
                    "**EDGE**: ทิศ H1 + M15 ตรงกัน เข้าที่ขอบกรอบ M15 (ย่อ/เด้ง) · **BREAK**: ทิศ M15 เข้าตามการเบรกกรอบ H1 · "
                    "EDGE/BREAK: SL 12 / TP 30 ตัดสินทุกแท่ง M1")
        else:
            st.warning(f"Shadow บน VPS ยังเป็น {shadow or 'N/A'} (แพ็ก V3 จะเปลี่ยนเป็น ASIA + EDGE + BREAK)")
    else:
        st.error(f"ระบบบน VPS ยังรายงาน policy = {policy or 'N/A'} (ยังไม่ใช่ {MAIN_POLICY}) — การอัปเกรดยังไม่สมบูรณ์")


def show_compare(report):
    st.divider()
    st.subheader("เทียบผลสะสมตั้งแต่อัปเกรด · ระบบหลัก vs Shadow")
    if not report or report.get("status") != "OK":
        st.info("ยังไม่มีข้อมูลเปรียบเทียบ (รอไม้แรกหลังอัปเกรด หรือรายงานยังไม่อัปเดต)")
        return
    since = report.get("since_utc")
    if since:
        st.caption("ตั้งแต่เวลาไทย " + datetime.fromisoformat(since).astimezone(timezone(timedelta(hours=7))).strftime("%d/%m/%Y %H:%M"))
    cols = st.columns(2)
    shadow_title = ("Shadow · B2 NR4 (ไม่มี TP · 'TP' = ออกตามเวลาแบบกำไร)" if ((report.get("systems") or {}).get("shadow") or {}).get("policy") == SHADOW_POLICY
                    else "Shadow · H1CON TP/SL 12")
    for col, key, title in ((cols[0], "main", "ระบบหลัก · H1CON + F1 · TP30/SL12"), (cols[1], "shadow", shadow_title)):
        v = (report.get("systems") or {}).get(key) or {}
        with col:
            st.markdown(f"**{title}** (`{v.get('policy', 'N/A')}`)")
            a, b, c = st.columns(3)
            a.metric("ไม้ที่ปิดแล้ว", v.get("closed", 0))
            b.metric("TP / SL", f"{v.get('tp', 0)} / {v.get('sl', 0)}")
            win = v.get("win_rate")
            c.metric("อัตรา TP", f"{win*100:.0f}%" if isinstance(win, (int, float)) else "—")
            net = v.get("net_price_move", 0)
            st.metric("ผลรวม (หน่วยราคา ≈ $ ที่ 0.01 lot)", f"{net:+,.2f}")
            st.caption("ไม้ที่เปิดอยู่: " + (v.get("open_side") or "ไม่มี"))
    st.caption("ผลจำลองจากราคาที่ตรวจพบ ไม่ใช่กำไรจริงจากโบรกเกอร์ • ไม้ที่เปิดก่อนอัปเกรดไม่นับในตารางนี้")


def price(value):
    if isinstance(value, (int, float)):
        return f"{value:,.2f}"
    return "N/A"


def show_paper_report(report, title="ออเดอร์จำลองรอบปัจจุบัน · ระบบหลัก H1CON_F1TP30_V1 · เริ่มรอบใหม่ 07:00 น."):
    st.divider()
    st.subheader(title)
    st.caption("ผลจากการรันสด PAPER ONLY — ไม่มีการส่งออเดอร์เข้าบัญชี MT5")
    if not report or report.get("status") != "OK":
        st.info("ยังไม่มีรายงานจาก VPS หรืออ่านประวัติไม่ได้ จึงยังสรุปจำนวนไม่ได้")
        return
    bangkok = timezone(timedelta(hours=7))

    def local_time(value):
        if not value:
            return "—"
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(bangkok).strftime("%d/%m %H:%M:%S")

    st.caption("ตั้งแต่เวลาไทย: " + local_time(report["window_start_utc"]) + " ถึง " +
               local_time(report["window_end_utc"]))
    generated = datetime.fromisoformat(report["generated_at_utc"].replace("Z", "+00:00"))
    if (datetime.now(timezone.utc) - generated).total_seconds() > 180:
        st.warning("รายงานนี้ยังไม่ได้อัปเดตตามเวลาปัจจุบัน")
    started = report.get("audit_started_at_utc")
    if not started:
        st.warning("ยังไม่พบเวลาที่เริ่มบันทึกการประเมินสด จึงยืนยันความครบถ้วนของช่วงเวลาไม่ได้")
    elif datetime.fromisoformat(started) > datetime.fromisoformat(report["window_start_utc"]):
        st.info("เริ่มมีบันทึกสดเวลาไทย " + local_time(started) + " — เริ่มบันทึกหลังเวลาเริ่มรอบ")
    st.caption("เริ่มรอบถัดไป: " + local_time(report["next_reset_utc"]) +
               " น. • อัปเดตอัตโนมัติประมาณ 15–30 วินาที ประวัติเดิมไม่ถูกลบ")
    counts = report["counts"]
    a, b, c = st.columns(3)
    a.metric("เข้า BUY ในช่วงนี้", counts["buy_entries"])
    b.metric("เข้า SELL ในช่วงนี้", counts["sell_entries"])
    c.metric("สถานะจำลองที่ยังเปิด", counts["open_positions"])
    d, e, f = st.columns(3)
    d.metric("ตรวจพบแตะ TP ในช่วงนี้", counts["tp_observed"])
    e.metric("ตรวจพบแตะ SL ในช่วงนี้", counts["sl_observed"])
    f.metric("ยังแยกลำดับ TP/SL ไม่ได้", counts["unresolved_positions"])
    st.caption("นับการเข้าจากเวลา ENTRY และการออกจากเวลา EXIT แยกกัน "
               "ตารางรวมรายการที่เข้า/ออกในช่วงนี้ และรายการเก่าที่ยังเปิดอยู่")
    if counts["exits_with_coverage_gap"]:
        st.warning("มีรายการออก " + str(counts["exits_with_coverage_gap"]) +
                   " รายการที่ข้อมูลราคาไม่ครบ ไม่ถือเป็นผลชนะ/แพ้ที่ยืนยันเส้นทางครบถ้วน")
    labels = {"OPEN": "กำลังติดตาม", "TP_TOUCHED": "ตรวจพบแตะ TP",
              "SL_TOUCHED": "ตรวจพบแตะ SL", "UNRESOLVED_TP_SL": "ลำดับ TP/SL ไม่ชัดเจน",
              "MISSING_EXIT_RECORD": "ยังไม่พบบันทึกออก", "TIME_EXIT": "ออกตามเวลา (16:55 ET)"}
    rows = []
    for trade in report["trades"]:
        result = labels.get(trade["status"], trade["status"])
        if trade["status"] == "OPEN" and not trade["entry_in_window"]:
            result += " • ค้างจากรอบก่อน"
        if trade["coverage_gap"]:
            result += " • ข้อมูลราคาไม่ครบ"
        rows.append({"ID": trade["id"], "ฝั่ง": trade["side"],
                     "เวลาเข้า (ไทย)": local_time(trade["entry_time_utc"]),
                     "ราคาเข้า": trade["entry_price"], "TP": trade["tp"], "SL": trade["sl"],
                     "RR ตอนเข้า": trade.get("rr"), "ผล": result,
                     "MFE ที่พบ": trade.get("mfe_observed"),
                     "MAE ที่พบ": trade.get("mae_observed"),
                     "Policy ตอนเข้า": trade.get("policy"),
                     "เหตุผลเลือกฝั่งตอนเข้า": (trade.get("selection") or {}).get("selection_reason"),
                     "เวลาออก (ไทย)": local_time(trade.get("exit_time_utc")),
                     "ราคาที่ตรวจพบตอนออก": trade.get("exit_observed_price"),
                     "การเปลี่ยนราคาตามฝั่ง": trade.get("observed_price_move"),
                     "รอบที่เข้า": "รอบนี้" if trade["entry_in_window"] else "รอบก่อน"})
    if rows:
        st.dataframe(rows, hide_index=True)
    else:
        st.info("ไม่มีออเดอร์จำลองที่เข้า/ออกในช่วงนี้ และไม่มีสถานะที่ยังเปิดอยู่")
    st.caption("การเปลี่ยนราคาเป็นหน่วยราคา ไม่ใช่กำไรเป็นเงิน ราคาที่ตรวจพบตอนออกไม่ใช่ราคาจับคู่จริง "
               "ข้อมูลขาดรวมถึงช่วงที่ไม่ทราบราคา Ask ย้อนหลัง จึงไม่คำนวณ Win rate จากรายการเหล่านี้")


def show_feed_health(health, quote_time):
    """Why quotes may not be processed (server rejections, EA warnings, VPS clock skew)."""
    if not health or health.get("status") != "OK":
        return
    now = datetime.now(timezone.utc).timestamp()
    sender = health.get("sender") or {}
    last_acc, last_rej = health.get("last_accept_utc"), health.get("last_reject_utc")
    if last_rej and (not last_acc or last_rej > last_acc) and now - last_rej < 600:
        age = health.get("last_reject_quote_age_seconds")
        extra = ""
        if isinstance(age, (int, float)) and age < 0:
            extra = f" • เวลาราคาล่ำหน้านาฬิกา VPS {abs(age):.1f} วินาที → ตรวจ/ซิงก์นาฬิกา VPS (w32tm /resync)"
        st.error(f"⚠️ VPS ปฏิเสธราคาจาก MT5 ล่าสุด: {health.get('last_reject_reason')}{extra}")
    if sender.get("warning"):
        st.warning(f"EA {sender.get('ea_version', '')}: {sender.get('warning')} (อายุราคาที่ EA เห็น {sender.get('age_seconds')} วินาที)")
    with st.expander("สถานะการรับราคา (EA → VPS)", expanded=False):
        bangkok = timezone(timedelta(hours=7))
        t = lambda v: datetime.fromtimestamp(v, bangkok).strftime("%d/%m %H:%M:%S") if v else "—"
        st.write("**รับแล้ว / ปฏิเสธ (ตั้งแต่เปิด server):**", health.get("accepted", 0), "/", health.get("rejected", 0),
                 "| **รับล่าสุด:**", t(last_acc), "| **ปฏิเสธล่าสุด:**", t(last_rej), health.get("last_reject_reason") or "")
        st.write("**อายุราคาตอนรับ (วินาที):**", health.get("last_quote_age_seconds"),
                 "| **EA:**", sender.get("ea_version") or "2.10 (ยังไม่ส่งข้อมูลสถานะ)")
        if health.get("rejects_by_reason"):
            st.json(health.get("rejects_by_reason"))


def show_shadows_status(diagnostics):
    books = (diagnostics or {}).get("shadows")
    if not books:
        return
    st.divider()
    st.subheader("Shadow ตอนนี้ · ASIA / EDGE / BREAK")
    labels = {"IN_TRADE": "มีไม้เปิดอยู่", "WAIT_PRICE_AT_EDGE": "รอราคาเข้าใกล้ขอบกรอบ", "NO_DIRECTION": "ทิศไม่ชัด (งดเข้า)",
              "BUILDING_BOX": "กำลังเก็บกรอบ Asian (ถึง 14:00 น.)", "WAIT_WINDOW": "รอช่วงลอนดอน/นิวยอร์กเปิด",
              "WAIT_NY_WINDOW": "รอช่วงนิวยอร์กเปิด", "NO_BREAK_TODAY": "วันนี้ไม่เบรกกรอบ", "NO_BOX_TODAY": "กรอบ Asian ไม่ครบ",
              "DONE_TODAY": "ปิดไม้ของวันนี้แล้ว", "SKIPPED_TP_ALREADY_PASSED": "ข้าม: ราคาเลยเป้าไปแล้ว", "WAIT": "รอ", "WAIT_BOX": "รอ"}
    bangkok = timezone(timedelta(hours=7))
    rows = []
    for policy, name in SHADOW_NAMES.items():
        b = books.get(policy) or {}
        info = b.get("info") or {}
        pos = b.get("position") or {}
        d = info.get("direction")
        rows.append({"Shadow": name, "สถานะ": labels.get(b.get("status"), b.get("status") or "—"),
                     "ทิศ": "ขึ้น" if d == 1 else "ลง" if d == -1 else "—",
                     "กรอบบน": price(info.get("box_high")), "กรอบล่าง": price(info.get("box_low")),
                     "ไม้": (f"{pos.get('side')} @ {price(pos.get('entry_price'))} · TP {price(pos.get('tp'))} · SL {price(pos.get('sl'))}"
                             if pos else "ไม่มี"),
                     "เข้าเมื่อ": datetime.fromtimestamp(pos["entry_time"], bangkok).strftime("%d/%m %H:%M") if pos.get("entry_time") else "—"})
    st.dataframe(rows, hide_index=True)
    tail = (diagnostics or {}).get("b2_tail_position") or {}
    if tail:
        st.caption(f"ไม้ B2 เดิมที่ยังไม่ปิด: {tail.get('side')} @ {price(tail.get('entry_price'))} · SL {price(tail.get('sl'))} (ถือจนปิดตามกติกา B2)")
    regime = (diagnostics or {}).get("regime_now") or {}
    if regime.get("chop14_h1") is not None:
        d1 = regime.get("d1_trend")
        st.caption(f"ตลาดตอนนี้: Choppiness 14 H1 = {regime['chop14_h1']:.1f} → "
                   + ("แกว่งในกรอบ" if regime.get("market") == "RANGING" else "มีเทรนด์")
                   + (" · ทิศ D1 (20 วัน): " + ("ขึ้น" if d1 == 1 else "ลง" if d1 == -1 else "—")))


def show_contest(report):
    st.divider()
    st.subheader("เทียบระบบเป็น R · F1 กับ Shadow ทั้ง 3 · ทุนจำลอง $1,000")
    if not report or report.get("status") != "OK":
        st.info("ยังไม่มีข้อมูลเทียบ V3 (รอติดตั้งแพ็ก V3 หรือรอไม้แรก)")
        return
    since = report.get("since_utc")
    if since:
        st.caption("ตั้งแต่ติดตั้ง V3 เวลาไทย " + datetime.fromisoformat(since).astimezone(timezone(timedelta(hours=7))).strftime("%d/%m/%Y %H:%M")
                   + f" • {report.get('months', 0):.2f} เดือน • 1R = ${report.get('r_dollars', 12):.0f} (SL 12 ที่ 0.01 lot)")
    systems = report.get("systems") or {}
    order = ["F1"] + list(SHADOW_NAMES) + ["F1+" + p for p in SHADOW_NAMES]
    rows = []
    for key in order:
        v = systems.get(key)
        if not v:
            continue
        rows.append({"ระบบ": v.get("label", key), "ไม้": v.get("trades", 0), "ชนะ": v.get("wins", 0),
                     "รวม R": v.get("total_r"), "R/เดือน": v.get("r_per_month"), "รวม $": v.get("total_usd"),
                     "DD สูงสุด R": v.get("max_dd_r"), "DD สูงสุด %": v.get("max_dd_pct"),
                     "DD ตอนนี้ %": v.get("current_dd_pct"), "R/DD": v.get("r_per_dd")})
    st.dataframe(rows, hide_index=True)
    for key in ["F1"] + list(SHADOW_NAMES):
        v = systems.get(key) or {}
        if v.get("dd_level") == "ALERT":
            st.error(f"🚨 {v.get('label')}: DD ตอนนี้ {v.get('current_dd_pct')}% ของทุน $1,000 (เกณฑ์ {report.get('dd_alert_pct'):.0f}%) — PAPER: แจ้งเตือนเท่านั้น")
        elif v.get("dd_level") == "WARN":
            st.warning(f"⚠️ {v.get('label')}: DD ตอนนี้ {v.get('current_dd_pct')}% ของทุน $1,000 (เตือนที่ {report.get('dd_warn_pct'):.0f}%)")
    promo = (report.get("promotion") or {}).get("systems") or {}
    labels = {"COLLECTING": "กำลังเก็บข้อมูล", "KEEP_F1": "ข้อมูลพอแล้ว — F1 ยังดีกว่า",
              "PROMOTE_CANDIDATE": "ข้อมูลพอแล้ว — ดีกว่า F1 เสนอพิจารณา (ต้องให้ผู้ใช้อนุมัติ)"}
    st.write("**เกณฑ์ (≥ 2 เดือน และ ≥ 20 ไม้):** " + " · ".join(
        f"{SHADOW_NAMES[p]}: {labels.get(v.get('status'), v.get('status'))} ({v.get('trades', 0)} ไม้)" for p, v in promo.items() if p in SHADOW_NAMES))
    st.caption("แถว 'F1 + …' รวมไม้จริงของ F1 กับ shadow นั้น (ไม้ละ 1R) ไม่ได้เปิดไม้แยก • ไม้ที่เข้าหลังข้อมูลขาดไม่นับ • PAPER ONLY")
    trades = report.get("trades") or []
    if trades:
        bangkok = timezone(timedelta(hours=7))
        t = lambda v: datetime.fromisoformat(v).astimezone(bangkok).strftime("%d/%m %H:%M") if v else "—"
        with st.expander("ไม้ที่ปิดแล้ว (ล่าสุด 60)", expanded=False):
            st.dataframe([{"ระบบ": "F1" if x["policy"] == MAIN_POLICY else SHADOW_NAMES.get(x["policy"], x["policy"]),
                           "ฝั่ง": x["side"], "เข้า": t(x["entry_time_utc"]), "ออก": t(x["exit_time_utc"]),
                           "ผล": x.get("outcome"), "R": x["r"], "ตลาด": x.get("market"), "CHOP14": x.get("chop14_h1"),
                           "ตามทิศ D1": x.get("with_d1"), "หลักฐาน": x.get("evidence")} for x in trades], hide_index=True)


def show_post_sl(report):
    st.divider()
    st.subheader('ติดตามหลัง SL · จนปิดแท่ง M5')
    st.caption('ข้อมูลเพื่อวิเคราะห์เท่านั้น • ไม่เปลี่ยนผล SL และไม่ใช้เลือกฝั่งหรือเปิดไม้')
    if not report or report.get('status') != 'OK':
        st.info('ข้อมูลติดตามยังไม่พร้อมหรือยังไม่อัปเดต การตัดสินใจทำงานแยกจากส่วนนี้')
        return
    rows = []
    labels = {'PENDING':'กำลังติดตาม','INSUFFICIENT_DATA':'ข้อมูลไม่พอ',
              'RETURNED_INSIDE_SL_AT_LAST_QUOTE':'ราคาล่าสุดกลับเข้า SL',
              'STILL_OUTSIDE_SL_AT_LAST_QUOTE':'ราคาล่าสุดยังอยู่นอก SL'}
    def local(t):
        return datetime.fromtimestamp(t, timezone(timedelta(hours=7))).strftime('%d/%m %H:%M:%S') if t else '—'
    for v in report.get('items', []):
        rows.append({'ID':v['trade_id'],'ฝั่ง':v['side'],'เวลา SL':local(v['exit_time']),
          'ติดตามถึง':local(v['deadline']),'MFE หลังออก':v['mfe_after_exit'],
          'MAE หลังออก':v['mae_after_exit'],
          'TP เดิมหลัง SL':'ตรวจพบแตะ' if v['tp_observed_after_sl'] else 'ยังไม่พบในข้อมูล',
          'เวลาแตะ TP':local(v.get('first_tp_time')),
          'ผลติดตาม':labels.get(v['classification'],v['classification']),
          'ราคาปิด Bid M5':v.get('exact_bid_candle_close'),
          'ข้อมูล':v['coverage']})
    if rows:st.dataframe(rows,hide_index=True)
    else:st.caption('ยังไม่มีรายการ SL ที่ติดตามในรอบนี้')
    st.caption('MFE/MAE หลังออกวัดจากราคาที่ตรวจพบตอน SL ตามฝั่งเดิม ใช้เฉพาะราคาหลังออก '
               'SELL ใช้ Ask; ราคาปิดแท่งย้อนหลังเป็น Bid จึงยืนยัน Ask ตอนปิดไม่ได้ '
               'ไม่พบการแตะ TP ในข้อมูล ไม่ได้ยืนยันว่าไม่เคยแตะระหว่างจุดบันทึก')


@st.fragment(run_every=15)
def dashboard():
    st.button("Refresh now")

    try:
        row = fetch_latest()
        snapshot = row["snapshot"]
        market = snapshot["market"]
        analysis = snapshot["analysis"]
        decision = analysis.get("decision") or {}
        entry = decision.get("entry") or {}
        target = decision.get("target") or {}

        received = datetime.fromisoformat(
            row["received_at_utc"].replace("Z", "+00:00")
        )
        if received.tzinfo is None:
            raise ValueError("Missing receive-time timezone")

        age = (
            datetime.now(timezone.utc) - received
        ).total_seconds()

    except HTTPError as error:
        st.error(f"Database connection failed: HTTP {error.code}")
        return
    except (URLError, TimeoutError, OSError):
        st.error("Cannot reach database. Please refresh later.")
        return
    except KeyError:
        st.error("Missing app Secrets or required snapshot fields.")
        return
    except (ValueError, TypeError, AttributeError):
        st.error("Database response has an unexpected format.")
        return
    except Exception:
        st.error("Unable to load data. Check the app configuration.")
        return

    st.success("Connected to Supabase — saved MT5 data loaded")
    show_system_banner(decision.get("diagnostics"))
    show_feed_alert((snapshot.get("quote") or {}).get("time"))
    show_feed_health(snapshot.get("feed_health"), (snapshot.get("quote") or {}).get("time"))

    hybrid = decision.get("execution_mode") == "PAPER_ONLY"
    if age > (120 if hybrid else 20 * 60):
        st.warning(
            "Data feed is stale. "
            "The values below are the last saved data."
        )
    elif age < -60:
        st.warning("Receive time is ahead of the app clock.")

    bangkok = timezone(timedelta(hours=7))
    st.write(
        "**Last received (Thailand):**",
        received.astimezone(bangkok).strftime("%Y-%m-%d %H:%M:%S"),
    )
    st.write(
        "**Candle timestamp (UTC for upgraded feed):**",
        market.get("timestamp", "N/A"),
    )
    st.caption("Page refreshes every 15 seconds. VPS evaluates incoming quotes independently; "
               "the dashboard is a sampled view, not a trading terminal.")
    if hybrid:
        st.info("PAPER ONLY — entries and outcomes below are simulated. "
                "Actual MT5 positions are not connected; no orders are sent.")
        st.write("**Lifecycle:**", decision.get("state", "WAIT"))
        st.write("**Reason:**", decision.get("reason", "N/A"))
        st.write("**H4 direction:**", decision.get("direction", "NEUTRAL"))
        st.write("**H1 context:**", (decision.get("timeframes", {}).get("H1") or {}).get("direction", "N/A"))
        st.write("**Candidate setup direction:**", decision.get("setup_direction") or "NONE")
        st.write("**Setup mode:**", decision.get("setup_mode", "N/A"))
        diagnostics = decision.get("diagnostics")
        if diagnostics:
            st.caption("H4/H1 เป็นบริบท ใช้โครงสร้างและปฏิกิริยาราคาเลือกฝั่ง "
                       "ระดับราคาถูกใช้เมื่อพบปฏิกิริยา ไม่ใช่คะแนนความแข็งแรงที่ยืนยันแล้ว "
                       "เงื่อนไขเข้าและ RR เดิมยังทำงาน")
            st.write("**Policy:**", diagnostics.get("policy", "N/A"))
            if diagnostics.get("policy") == MAIN_POLICY:
                st.caption("H1CON_F1TP30_V1: จังหวะเข้าจาก EA H1_con_cool (H1 EMA50/100 + แท่งย่อ M15 + RSI14) • "
                           "ตัวกรอง F1: BUY เมื่อแท่ง H1 ที่ปิดล่าสุดอยู่เหนือ EMA50 / SELL เมื่ออยู่ใต้ EMA50 • "
                           "ไม่มี AI กรอง • TP 30.0 / SL 12.0 • ไม่มีตัวกรองช่วงเวลา • "
                           "ถือได้ครั้งละไม้ • ไม่มีระบบแก้ไม้ • ค่าโอกาสจาก AI บันทึกไว้เพื่อเทียบเท่านั้น")
                signal = diagnostics.get("last_signal") or {}
                if signal.get("side"):
                    p = signal.get("p")
                    st.write("**สัญญาณล่าสุด:**", signal.get("side"), "| **ระบบหลัก:**",
                             {"ENTERED": "เข้าไม้", "MAIN_BUSY": "มีไม้เปิดอยู่ ไม่เข้าเพิ่ม",
                              "FILTERED_F1": "F1 ตัดออก (ราคาอยู่ผิดฝั่ง EMA50)"}.get(signal.get("status"), signal.get("status")),
                             "| **AI ให้โอกาส (ข้อมูลเท่านั้น):**", f"{p*100:.1f}%" if isinstance(p, (int, float)) else "N/A",
                             "| **Shadow:**", {"SHADOW_ENTERED": "เข้าไม้",
                                              "SHADOW_BUSY": "มีไม้เปิดอยู่"}.get(signal.get("shadow_status"), signal.get("shadow_status") or "แยกระบบ (ASIA/EDGE/BREAK)"))
                    f1 = signal.get("f1") or {}
                    if f1:
                        st.write("**F1:** ปิด H1 ล่าสุด", price(f1.get("h1_close")), "| EMA50", price(f1.get("h1_ema50")),
                                 "| ผ่าน" if f1.get("ok") else "| ไม่ผ่าน")
                book = decision.get("paper_trade") or {}
                if book.get("policy") and book.get("policy") != MAIN_POLICY:
                    st.write("**ไม้ที่ถือ:** ไม้เดิมก่อนอัปเกรด (" + str(book.get("policy")) + ") ถือจนปิดตาม TP/SL เดิม")
                sp = diagnostics.get("shadow_position") or {}
                if diagnostics.get("shadow_policy") == SHADOW_POLICY:
                    books = diagnostics.get("shadows") or {}
                    st.write("**ไม้ของ Shadow:**", " · ".join(
                        f"{n} {((books.get(p) or {}).get('position') or {}).get('side') or 'ไม่มี'}" for p, n in SHADOW_NAMES.items()))
                elif diagnostics.get("shadow_policy") == B2_POLICY:
                    st.write("**ไม้ของ Shadow (B2):**", sp.get("side") or "ไม่มี",
                             ("| เข้า " + price(sp.get("entry_price")) + " | SL " + price(sp.get("sl"))) if sp else "")
                else:
                    st.write("**ไม้ของ Shadow (H1CON TP/SL 12):**", sp.get("side") or "ไม่มี",
                             ("| เข้า " + price(sp.get("entry_price")) + " | TP " + price(sp.get("tp")) + " | SL " + price(sp.get("sl"))) if sp else "")
                rg = (book.get("regime") or {}) if book else {}
                if rg.get("chop14_h1") is not None:
                    st.write("**ไม้หลักเข้าในตลาด:**", "แกว่ง" if rg.get("market") == "RANGING" else "มีเทรนด์",
                             f"(CHOP14 {rg['chop14_h1']:.1f} · น้ำหนัก F1B {rg.get('f1b_weight')})",
                             "| ตามทิศ D1" if rg.get("with_d1") else "| สวนทิศ D1" if rg.get("with_d1") is False else "")
                st.caption("ข้อมูล V5 ด้านล่าง (selection / candidate) เป็นข้อมูลวิจัย ไม่ใช่ตัวตัดสินเข้าไม้")
            elif diagnostics.get("policy") == "H1CON_RAW_V1":
                st.caption("H1CON_RAW_V1 (ระบบหลักเดิม): เข้าทุกสัญญาณของ H1_con_cool • TP/SL 12.0 • ไม่มี AI กรอง • ถือได้ครั้งละไม้")
            elif diagnostics.get("policy") == "H1CON_AI_V1":
                st.caption("H1CON AI: จังหวะเข้าจาก EA H1_con_cool (H1 EMA50/100 + แท่งย่อ M15 + RSI14) • "
                           "AI (gradient boosting) ประเมินโอกาสถึง TP ก่อน SL • รับไม้เมื่อโอกาส > 55% • TP/SL 12.0 • "
                           "ไม่มีตัวกรองช่วงเวลา • ถือได้ครั้งละไม้ • ไม่มีระบบแก้ไม้")
                signal = diagnostics.get("last_signal") or {}
                if signal.get("side"):
                    p = signal.get("p")
                    st.write("**สัญญาณล่าสุด:**", signal.get("side"), "| **AI ให้โอกาส:**",
                             f"{p*100:.1f}%" if isinstance(p, (int, float)) else "N/A",
                             "| **ผล:**", {"ENTERED": "เข้าไม้", "SKIPPED_BY_AI": "AI ไม่รับ", "TAKE": "เข้าไม้"}.get(signal.get("status"), signal.get("status")))
                book = decision.get("paper_trade") or {}
                if book.get("policy") and book.get("policy") != "H1CON_AI_V1":
                    st.write("**ไม้ที่ถือ:** ไม้เดิมก่อนติดตั้ง (" + str(book.get("policy")) + ") ถือจนปิดตาม TP/SL เดิม")
                st.caption("ข้อมูล V5 ด้านล่าง (selection / candidate) เป็นข้อมูลวิจัย ไม่ใช่ตัวตัดสินเข้าไม้")
            elif diagnostics.get("policy") == "SESSION_BIAS_S5B_V1":
                st.caption("S5B: เอเชีย 07:00–14:00 รับเฉพาะ BUY • นิวยอร์ก 19:30–02:00 รับเฉพาะ SELL • นอกช่วงไม่เปิดไม้ใหม่ • "
                           "H1 มีเทรนด์ = ย่อแตะ EMA20 M15 (SL 1.0 / TP 1.5 ATR) • M15 ไม่มีเทรนด์ = fade ขอบกรอบไปกึ่งกลาง • ถือได้ครั้งละไม้")
                sess = {"ASIA": "เอเชีย", "NY": "นิวยอร์ก", "OUTSIDE": "นอกช่วงเทรด"}
                st.write("**ช่วงเวลา:**", sess.get(diagnostics.get("session"), diagnostics.get("session")),
                         "| **รับฝั่ง:**", diagnostics.get("session_allowed_side") or "ไม่เปิดไม้ใหม่",
                         "| **H1 / M15:**", diagnostics.get("h1_trend", "N/A"), "/", diagnostics.get("m15_trend", "N/A"))
                signal = diagnostics.get("last_signal") or {}
                if signal.get("status", "").startswith("SKIPPED"):
                    st.info("สัญญาณ " + str(signal.get("signal")) + " " + str(signal.get("side")) + " ถูกกรอง: " + signal["status"])
                book = decision.get("paper_trade") or {}
                if book.get("component") == "LEGACY":
                    st.write("**ไม้ที่ถือ:** ไม้ V5 เดิมก่อนติดตั้ง ถือจนปิดตาม TP/SL เดิม")
                st.caption("ข้อมูล V5 ด้านล่าง (selection / candidate) เป็นข้อมูลวิจัย ไม่ใช่ตัวตัดสินเข้าไม้")
            else:
                st.caption("V5.1: แท่งในกรอบ + 2 quote + chase 0.45 ATR; เฉพาะ setup ที่อ้างตามขาต่อจาก M5 ต้องมี M15 candidate ตรงฝั่ง")
            if decision.get('reason') == 'M15_TREND_AGAINST_ENTRY':
                st.info("ยกเลิก setup: เทรนด์ M15 สวนฝั่งที่จะเข้าไม้")
            if decision.get('reason') == 'CONTINUATION_WITHOUT_M15_CANDIDATE':
                st.info('ยกเลิก setup ตามขาต่อ: ยังไม่มี M15 candidate ตรงฝั่ง')
            selection = diagnostics.get("selection") or {}
            st.write("**เหตุผลเลือกฝั่ง:**", selection.get("selection_reason", "N/A"))
            st.write("**M15 / M5 candidate:**", selection.get("m15_candidate") or "NONE",
                     "/", selection.get("m5_candidate") or "NONE")
            rows = []
            for tf in ("H4", "H1", "M15", "M5"):
                f = (decision.get("timeframes") or {}).get(tf) or {}
                rows.append({"Timeframe": tf, "Direction": f.get("direction"),
                             "Structure": f.get("structure"),
                             "Swing high": (f.get("price_action") or {}).get("swing_high"),
                             "Swing low": (f.get("price_action") or {}).get("swing_low"),
                             "Close": f.get("last_close"),
                             "EMA20": f.get("ema20"), "EMA50": f.get("ema50")})
            st.dataframe(rows, hide_index=True)
            with st.expander("Entry checks and blocking values"):
                st.json(diagnostics)
            with st.expander("แนวรับ–ต้านและปฏิกิริยา (ข้อมูลเสริม ไม่บล็อกไม้)"):
                st.json({tf: ((decision.get("timeframes") or {}).get(tf) or {}).get("price_action", {})
                         for tf in ("M15", "M5")})
        trade = decision.get("paper_trade") or {}
        st.write("**Paper position:**", trade.get("side", "NONE"))
        if trade:
            st.write("**Paper entry price:**", price(trade.get("entry_price")))
            st.write("**MFE observed (price units):**", price(trade.get("mfe_observed")))
            st.write("**MAE observed (price units):**", price(trade.get("mae_observed")))
            st.caption("Observed MFE can miss movement between quotes. Historical SELL exits "
                       "cannot be reconstructed exactly without ask-price history.")
        quote = snapshot.get("quote") or {}
        if quote:
            quote_age = datetime.now(timezone.utc).timestamp() - quote["time"]
            st.write("**Last sampled bid / ask:**", price(quote.get("bid")), "/", price(quote.get("ask")))
            if quote_age > 120:
                st.warning("Live quote is stale. Do not interpret this snapshot as a current entry.")

    col1, col2, col3 = st.columns(3)
    col1.metric("Candle close", price(market.get("close")))
    col2.metric("New entry / lifecycle action", decision.get("decision", "N/A"))
    col3.metric("Quality (not a win probability)", entry.get("quality", "N/A"))

    col4, col5 = st.columns(2)
    col4.metric("Paper target price" if hybrid else "Target price", price(target.get("target_price")))
    col5.metric("Paper invalidation price" if hybrid else "Invalidation price", price(target.get("invalid_price")))

    show_contest(snapshot.get("system_contest"))
    show_shadows_status(decision.get("diagnostics"))
    show_paper_report(snapshot.get("paper_report_session"))
    shadow_now = (decision.get("diagnostics") or {}).get("shadow_policy")
    show_paper_report(snapshot.get("shadow_report_session"),
                      ("Shadow · ASIA / EDGE / BREAK" if shadow_now == SHADOW_POLICY else f"Shadow · {shadow_now or 'N/A'}")
                      + " · ออเดอร์จำลองรอบปัจจุบัน · ไม่มีผลต่อระบบหลัก")
    show_post_sl(snapshot.get("post_sl_research"))
    with st.expander('ประวัติเหตุผล setup: ต้นกำเนิด → ระหว่างรอ → ตอนเข้า',expanded=False):
        report=snapshot.get('setup_lifecycle') or {}
        st.caption('ข้อมูลสำหรับวิเคราะห์ ไม่เปลี่ยนการตัดสินใจ แสดงรายการล่าสุด; ประวัติครบอยู่ใน ZIP')
        st.write('สถานะข้อมูล:',report.get('status','WAITING_FOR_V5_SYNC'))
        for item in report.get('items',[]):
            origin=item.get('origin') or {}; oe=origin.get('evidence') or {}; entry=item.get('entry') or {}
            ee=entry.get('evidence') or {}; pending=item.get('latest_setup') or {}
            st.write('**Setup:**',item.get('setup_id'), '—',item.get('status'))
            st.write('**ต้นกำเนิด:**',(oe.get('selection') or {}).get('selection_reason') or item.get('origin_status'))
            st.write('**เหตุผลล่าสุด:**',((item.get('last_evidence') or {}).get('selection') or {}).get('selection_reason','N/A'))
            st.write('**เหตุผลตอนเข้า:**',(ee.get('selection') or {}).get('selection_reason','ยังไม่เข้า'))
            st.write('**โซน / จุดที่เหตุผลเสีย:**',price(pending.get('zone_low')),'–',price(pending.get('zone_high')),'/',price(pending.get('sl')))
            st.caption('ระดับที่ใช้วางแผน อาจต่างจาก SL ตอนเข้าที่คำนวณจากจังหวะย่อ')
            st.json(item)


    st.divider()
    st.subheader("MT5 candle")
    st.json(market)

    st.subheader("Analysis from VPS")
    st.json(decision)


dashboard()

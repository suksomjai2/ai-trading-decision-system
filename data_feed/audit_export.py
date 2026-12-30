"""Read-only dated audit export; standard library only, never trades or stops MT5."""
import argparse
import csv
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from contextlib import closing
from datetime import datetime,timezone,timedelta
from pathlib import Path

THAI=timezone(timedelta(hours=7))

def desktop():
    if os.name=='nt':
        import ctypes
        buffer=ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None,0x10,None,0,buffer)==0:
            return Path(buffer.value)
    p=Path.home()/'Desktop'
    if p.is_dir():return p
    raise RuntimeError('Desktop not found; specify --output DIRECTORY')

def read_snapshot(source):
    # V2: read the live database directly inside ONE read transaction (WAL gives a consistent snapshot while the
    # server keeps writing). The old VACUUM INTO copied the whole growing database first and took minutes.
    c=sqlite3.connect(Path(source).resolve().as_uri()+'?mode=ro',uri=True,timeout=60)
    c.execute('BEGIN')
    c.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchall()     # starts the read snapshot now
    return c

def dump(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')

def scrub(text):
    text=re.sub(r'(?:sb_secret_|ghp_|github_pat_)[A-Za-z0-9_\-.]+','[REDACTED]',text)
    text=re.sub(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+','[REDACTED_JWT]',text)
    return re.sub(r'''(?i)(secret_key|apikey|password|token)(["']?\s*[:=]\s*["']?)([^"'\s,}]+)''',r'\1\2[REDACTED]',text)

def export_audit(root,start_date,end_date,output=None,now=None):
    root=Path(root).resolve();now=datetime.now(timezone.utc) if now is None else now
    start=datetime.strptime(start_date,'%Y-%m-%d').replace(tzinfo=THAI)
    end=datetime.strptime(end_date,'%Y-%m-%d').replace(tzinfo=THAI)+timedelta(days=1)
    if start>=end:raise ValueError('Start date is after end date')
    end=min(end,now.astimezone(THAI))
    if start>=end:raise ValueError('No elapsed time in requested dates')
    context_start=start-timedelta(days=1)
    output=Path(output) if output else desktop();output.mkdir(parents=True,exist_ok=True)
    name='AITrading-H1CONF1V3-Audit-'+start_date+'_'+end_date+'-'+now.astimezone(THAI).strftime('%Y%m%d-%H%M%S-%f')+'.zip'
    destination=output/name
    with tempfile.TemporaryDirectory(prefix='AITrading-audit-') as tmp:
        folder=Path(tmp)
        with closing(read_snapshot(root/'runtime/engine.sqlite3')) as c:
            values=c.execute('SELECT id,symbol,time,kind,value FROM events WHERE time>=? AND time<? ORDER BY id',
                             (context_start.timestamp(),end.timestamp())).fetchall()
            state={s:json.loads(v) for s,v in c.execute('SELECT symbol,value FROM engine_state')}
        with (folder/'events.jsonl').open('w',encoding='utf-8') as f:
            for event_id,symbol,t,kind,raw in values:
                f.write(json.dumps(dict(id=event_id,symbol=symbol,time=t,kind=kind,data=json.loads(raw)),ensure_ascii=False)+'\n')
        trades={}
        counts={}
        for _,_,t,kind,raw in values:
            if start.timestamp()<=t<end.timestamp():counts[kind]=counts.get(kind,0)+1
            if kind in ('ENTRY','EXIT'):
                tr=json.loads(raw)['trade'];trades[tr['id']]={**trades.get(tr['id'],{}),**tr}
        relevant=[t for t in trades.values() if start.timestamp()<=t['entry_time']<end.timestamp()
                  or start.timestamp()<=t.get('exit_time',-1)<end.timestamp()]
        dump(folder/'trades.json',relevant)
        fields=['id','side','entry_time','entry_price','tp','sl','exit_time','exit_observed_price','outcome',
                'mfe_observed','mae_observed','policy','coverage_gap','observed_price_move','outcome_evidence',
                'chop14_h1','f1b_weight','d1_trend','with_d1','risk','r_multiple','combined_weight']
        with (folder/'trades.csv').open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fields,extrasaction='ignore');writer.writeheader()
            for tr in relevant:
                move=(1 if tr['side']=='BUY' else -1)*(tr['exit_observed_price']-tr['entry_price']) if tr.get('exit_observed_price') is not None else None
                writer.writerow({**tr,**(tr.get('regime') or {}),'observed_price_move':move})
        shadow={}
        for _,_,t,kind,raw in values:
            if kind in ('SHADOW_ENTRY','SHADOW_EXIT'):
                tr=json.loads(raw)['trade'];shadow[tr['id']]={**shadow.get(tr['id'],{}),**tr}
        shadow_relevant=[t for t in shadow.values() if start.timestamp()<=t['entry_time']<end.timestamp()
                         or start.timestamp()<=t.get('exit_time',-1)<end.timestamp()]
        dump(folder/'shadow_trades.json',shadow_relevant)
        with (folder/'shadow_trades.csv').open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fields,extrasaction='ignore');writer.writeheader()
            for tr in shadow_relevant:
                move=(1 if tr['side']=='BUY' else -1)*(tr['exit_observed_price']-tr['entry_price']) if tr.get('exit_observed_price') is not None else None
                writer.writerow({**tr,**(tr.get('regime') or {}),'observed_price_move':move})
        dump(folder/'engine_state_at_export.json',state)
        # V3: shadow skips (+ old B2 plans), the F1-vs-shadows contest and the feed health seen by the server
        dump(folder/'shadow_events.json',[dict(event_id=i,**json.loads(raw)) for i,symbol,stamp,kind,raw in values
                                          if kind in ('SHADOW_SKIPPED','B2_DAY_PLAN','B2_SKIPPED') and start.timestamp()<=stamp<end.timestamp()])
        try:
            from data_feed.trade_report import build_contest
            dump(folder/'system_contest.json',build_contest(root/'runtime/engine.sqlite3',min(end.timestamp(),now.timestamp())))
        except Exception as exc:
            dump(folder/'system_contest.json',{'status':'UNAVAILABLE','error':type(exc).__name__})
        if (root/'runtime/feed_health.json').exists():
            (folder/'feed_health.json').write_text((root/'runtime/feed_health.json').read_text(encoding='utf-8'),encoding='utf-8')
        vetoes=[dict(event_id=i,symbol=symbol,**json.loads(raw))
                for i,symbol,stamp,kind,raw in values
                if kind=='CANCEL' and start.timestamp()<=stamp<end.timestamp()
                and json.loads(raw).get('reason')=='M15_TREND_AGAINST_ENTRY']
        dump(folder/'entry_vetoes.json',vetoes)
        continuation=[dict(event_id=i,symbol=symbol,**json.loads(raw)) for i,symbol,stamp,kind,raw in values if kind=='CANCEL' and start.timestamp()<=stamp<end.timestamp() and json.loads(raw).get('reason')=='CONTINUATION_WITHOUT_M15_CANDIDATE']
        dump(folder/'continuation_entry_vetoes.json',continuation)
        research_status='NOT_FOUND'
        if (root/'runtime/research.sqlite3').exists():
            with closing(read_snapshot(root/'runtime/research.sqlite3')) as c:
                xs=c.execute('SELECT value FROM post_sl WHERE exit_time>=? AND exit_time<? ORDER BY exit_time',
                             (start.timestamp(),end.timestamp())).fetchall()
                dump(folder/'post_sl_research.json',[json.loads(x[0]) for x in xs])
                with (folder/'decision_explanations.jsonl').open('w',encoding='utf-8') as f:
                    for (raw,) in c.execute('SELECT value FROM decision_explanations WHERE time>=? AND time<? ORDER BY event_id',
                                           (context_start.timestamp(),end.timestamp())):f.write(raw+'\n')
                from data_feed.setup_lifecycle import export_history
                try:
                    summaries,trace=export_history(c,start.timestamp(),end.timestamp())
                    dump(folder/'setup_lifecycle.json',summaries)
                    with (folder/'setup_lifecycle_events.jsonl').open('w',encoding='utf-8') as f:
                        for item in trace:f.write(json.dumps(item,ensure_ascii=False)+'\n')
                except sqlite3.OperationalError:
                    dump(folder/'setup_lifecycle.json',[])
                    (folder/'setup_lifecycle_events.jsonl').write_text('',encoding='utf-8')
                heartbeat=c.execute("SELECT value FROM observer_state WHERE key='heartbeat'").fetchone()
                dump(folder/'research_progress.json',json.loads(heartbeat[0]) if heartbeat else {})
            research_status='EXPORTED_CHECK_PROGRESS_FOR_BACKLOG'
        hashes={}
        paths=[]
        for part in ['core','data_feed']:
            paths.extend((root/part).glob('*.py'))
        paths.extend(root/p for p in ['run_vps_server.py','streamlit_app.py','v3_release.json','v4_release.json','v5_release.json','s5b_release.json','h1con_release.json','h1con_raw_release.json','h1con_f1_release.json','h1con_f1v2_release.json','h1con_f1v3_release.json','core/models/h1con_gbm_v1.json','docs/V5_ARCHITECTURE_RULES_TH.md'] if (root/p).exists())
        for p in paths:
            rel=p.relative_to(root);target=folder/'source'/rel;target.parent.mkdir(parents=True,exist_ok=True)
            raw=p.read_bytes();target.write_bytes(raw);hashes[str(rel).replace('\\','/')]=hashlib.sha256(raw).hexdigest()
        # Bounded diagnostics only; never include credential/config directories.
        for log in sorted((root/'logs').glob('server-*.log'),key=lambda p:p.stat().st_mtime)[-3:]:
            target=folder/'logs'/log.name;target.parent.mkdir(exist_ok=True)
            with log.open('rb') as f:
                f.seek(max(0,log.stat().st_size-200_000));raw=f.read()
            target.write_text(scrub(raw.decode('utf-8',errors='replace')),encoding='utf-8')
        # Configuration lives in source; credential files are never exported.
        try:
            commit=subprocess.run(['git','-C',str(root),'rev-parse','HEAD'],capture_output=True,text=True,timeout=5).stdout.strip()
        except (OSError,subprocess.TimeoutExpired):commit='UNAVAILABLE'
        dump(folder/'metadata.json',dict(export_version='AUDIT_H1CONF1_V3',exported_utc=now.isoformat(),
             requested_start_thai=start.isoformat(),end_exclusive_thai=end.isoformat(),context_start_thai=context_start.isoformat(),
             git_commit=commit,source_sha256=hashes,event_counts_in_requested_window=counts,
             research_status=research_status,m15_entry_veto_count=len(vetoes),continuation_veto_count=len(continuation),notes=[
                 'Decision and research databases are each read inside one SQLite read transaction (consistent snapshot); see observer cursor.',
                 'engine_state_at_export is current state, not state at requested historical end.',
                 'setup_lifecycle_events.jsonl includes complete known origin before requested start, cut strictly at requested end. Research backlog may omit unprojected events; events.jsonl is the source.',
                 'events.jsonl includes one prior context day. Filter by requested window for trade counts.',
                 'All results PAPER_ONLY and sampled, not broker fills or monetary profit.',
                 'No credentials, raw runtime database, browser sessions or .env files included.']))
        (folder/'START_HERE_TH.txt').write_text('เริ่มที่ metadata.json แล้วอ่าน trades.csv / trades.json\n'
              'entry_vetoes.json บันทึก setup ที่ถูกยกเลิกเพราะ M15 สวนฝั่งก่อนเข้าไม้\n'
              'ระบบหลักคือ ENTRY/EXIT (policy H1CON_F1TP30_V1 = H1CON ไม่มี AI + ตัวกรอง F1 + TP30/SL12) คอลัมน์ chop14_h1 / f1b_weight / d1_trend / with_d1 = สภาพตลาดตอนเข้า (ข้อมูลเท่านั้น)\n'
              'Shadow ตั้งแต่ V3 (โครงการ 9187) มี 3 ตัวใน shadow_trades.csv แยกด้วยคอลัมน์ policy: ASIA_BOX_V1 (เบรกกรอบ Asian), H1M15_EDGE_V1 (EDGE), H1BOX_M15_BREAK_V1 (BREAK); ไม้ก่อน V3 เป็น B2_NR4_V1 / H1CON_RAW_V1\n'
              'system_contest.json = เทียบ F1 กับ shadow ทั้ง 3 เป็น R และ $ (1R = $12) พร้อม DD เทียบทุน $1000; shadow_events.json = วันที่ shadow ข้าม\n'
              'feed_health.json = จำนวนราคาที่รับ/ปฏิเสธ เหตุผลล่าสุด และอายุราคา (ใช้ตรวจปัญหานาฬิกา VPS / EA)\n'
              'H1CON_SIGNAL_FILTERED คือสัญญาณที่ F1 ตัดออก (ปิด H1 ล่าสุดอยู่ผิดฝั่ง EMA50) ระบบหลักไม่เข้า\n'
              'H1CON_SIGNAL_BUSY คือสัญญาณที่ระบบหลักไม่เข้าเพราะมีไม้เปิดอยู่; V5_CANDIDATE_* เป็นสัญญาณ V5 สำหรับวิจัย\n'
              'events.jsonl เป็นข้อมูลตัดสินใจ; post_sl_research.json และ decision_explanations.jsonl เป็นข้อมูลวิเคราะห์แยกส่วน\n'
              'setup_lifecycle.json และ setup_lifecycle_events.jsonl แยกต้นกำเนิด เหตุผลระหว่างรอ และหลักฐานตอนเข้า\n'
              'ตรวจ research_progress.json ว่า observer ตามข้อมูลทันหรือไม่ ช่วงข้อมูลขาดไม่เท่ากับยืนยันว่าไม่แตะ TP\n'
              'มีข้อมูลประกอบก่อนวันเริ่มหนึ่งวัน ห้ามนำมานับรวมผลโดยไม่กรองเวลา\n',encoding='utf-8')
        with zipfile.ZipFile(destination,'x',zipfile.ZIP_DEFLATED) as z:
            for p in sorted(folder.rglob('*')):
                if p.is_file() and p.suffix not in ('.sqlite3','-wal','-shm'):z.write(p,p.relative_to(folder).as_posix())
        with zipfile.ZipFile(destination) as z:
            if z.testzip():raise RuntimeError('ZIP validation failed')
    return destination

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',type=Path,default=Path(__file__).resolve().parents[1])
    today=datetime.now(THAI).strftime('%Y-%m-%d')
    parser.add_argument('--from',dest='start',default=today)
    parser.add_argument('--to',dest='end',default=today)
    parser.add_argument('--output',type=Path)
    a=parser.parse_args();print(export_audit(a.project,a.start,a.end,a.output))

if __name__=='__main__':
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))   # allow: python data_feed\audit_export.py
    main()

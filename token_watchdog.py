#!/usr/bin/env python3
"""Daily Meta Page Token Watchdog.

Checks every configured Facebook Page token (`FB_TOKEN_*`) via Graph API
`/me` + `/debug_token` to verify:
1. Token is valid and resolves to the expected Page ID.
2. Exact expiry date (permanent never-expiring Page token vs. N days remaining).
3. Granted permissions/scopes.

Emails a clean HTML alert (`From: META TOKEN WATCHDOG`) ONLY when any token is
invalid, expiring within `WARN_DAYS` (default 7), or when `--force-email` is
passed (for initial verification).
"""

import argparse
import datetime as dt
import html
import json
import os
import smtplib
import sys
import urllib.error
import urllib.parse
import urllib.request
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, List

FB_GRAPH_VERSION = (os.environ.get("FB_GRAPH_VERSION") or "v27.0").strip()
GRAPH = f"https://graph.facebook.com/{FB_GRAPH_VERSION}"
WARN_DAYS = int(os.environ.get("TOKEN_WARN_DAYS", "7") or "7")
NPT = dt.timezone(dt.timedelta(hours=5, minutes=45))

PAGES = [
    ("CreepToons", "1170796379455586", "FB_TOKEN_CREEPTOONS"),
    ("Our Cozy Orbit", "1303093119561259", "FB_TOKEN_OURCOZYORBIT"),
    ("ASMR Tool Restoration", "1225737790631919", "FB_TOKEN_ASMR_RESTORATION"),
    ("Oddly Encountered", "1267583199781267", "FB_TOKEN_ODDLY_ENCOUNTERED"),
    ("Untamed Habits", "1465237933346017", "FB_TOKEN_UNTAMED_HABITS"),
    ("Chemistry Only", "1546725888520078", "FB_TOKEN_CHEMISTRY_ONLY"),
]


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"error": {"message": f"HTTP {e.code}"}}
    except Exception as e:
        return {"error": {"message": str(e)}}


def inspect_token(page_name: str, expected_id: str, token: str) -> Dict[str, Any]:
    now_utc = dt.datetime.now(dt.timezone.utc)
    res: Dict[str, Any] = {
        "page": page_name,
        "expected_id": expected_id,
        "status": "OK",
        "alert": False,
        "expiry_label": "Unknown",
        "days_left": None,
        "scopes": [],
        "detail": "",
    }

    me = _get_json(f"{GRAPH}/me?{urllib.parse.urlencode({'fields': 'id,name', 'access_token': token})}")
    if "error" in me:
        res["status"] = "INVALID"
        res["alert"] = True
        res["expiry_label"] = "Expired / Revoked"
        res["detail"] = (me["error"] or {}).get("message", "Unknown Graph API error")
        return res

    if str(me.get("id")) != str(expected_id):
        res["status"] = "MISMATCH"
        res["alert"] = True
        res["detail"] = f"Resolved to {me.get('name')} ({me.get('id')}) instead of {expected_id}"
        return res

    dbg = _get_json(
        f"{GRAPH}/debug_token?{urllib.parse.urlencode({'input_token': token, 'access_token': token})}"
    )
    data = dbg.get("data") or {}
    if not data:
        res["status"] = "OK"
        res["expiry_label"] = "Valid (debug_token unavailable)"
        res["detail"] = f"Active as {me.get('name')}"
        return res

    res["scopes"] = data.get("scopes") or []
    is_valid = data.get("is_valid", True)
    expires_at = int(data.get("expires_at", 0) or 0)

    if not is_valid:
        res["status"] = "INVALID"
        res["alert"] = True
        res["expiry_label"] = "Invalid"
        res["detail"] = (data.get("error") or {}).get("message", "Token marked invalid")
        return res

    if expires_at == 0:
        res["status"] = "PERMANENT"
        res["expiry_label"] = "Never expires"
        res["detail"] = f"Permanent Page token ({len(res['scopes'])} scopes)"
        return res

    exp_dt = dt.datetime.fromtimestamp(expires_at, tz=dt.timezone.utc)
    days_left = round((exp_dt - now_utc).total_seconds() / 86400.0, 1)
    res["days_left"] = days_left
    res["expiry_label"] = f"{days_left:.1f}d left ({exp_dt.astimezone(NPT).strftime('%b %d')})"
    if days_left <= WARN_DAYS:
        res["status"] = "EXPIRING_SOON"
        res["alert"] = True
        res["detail"] = f"Expires in {days_left:.1f} days — refresh in Meta Developer Portal"
    else:
        res["status"] = "OK"
        res["detail"] = f"Active ({len(res['scopes'])} scopes)"
    return res


def send_alert_email(rows: List[Dict[str, Any]], has_alerts: bool) -> None:
    user = (os.environ.get("SMTP_USERNAME") or "").strip()
    passwd = (os.environ.get("SMTP_PASSWORD") or "").strip()
    to_email = (os.environ.get("NOTIFY_EMAIL_TO") or user).strip()
    if not user or not passwd:
        print("[warn] SMTP credentials missing; skipping email alert.")
        return

    now_npt = dt.datetime.now(NPT).strftime("%a, %b %d, %Y • %H:%M NPT")
    alert_cnt = sum(1 for r in rows if r["alert"])
    subject = (
        f"🚨 Meta Token Alert ({alert_cnt} page{'s' if alert_cnt != 1 else ''} need refresh)"
        if has_alerts
        else f"✅ Meta Token Health Check • All {len(rows)} Facebook Pages Active"
    )

    tr_html = []
    for idx, r in enumerate(rows):
        btop = "border-top:1px solid #e2e8f0;" if idx > 0 else ""
        st = r["status"]
        if st in ("PERMANENT", "OK"):
            bg, col = "#dcfce7", "#15803d"
        elif st == "EXPIRING_SOON":
            bg, col = "#fef3c7", "#b45309"
        else:
            bg, col = "#fee2e2", "#b91c1c"
        tr_html.append(
            f'<tr><td style="padding:11px 12px;{btop}font-size:13px;">'
            '<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;"><tr>'
            f'<td style="text-align:left;"><b>{html.escape(r["page"])}</b></td>'
            f'<td style="text-align:right;white-space:nowrap;"><span style="display:inline-block;background:{bg};color:{col};padding:2px 8px;border-radius:999px;font-size:10px;font-weight:800;">{st}</span></td>'
            '</tr></table>'
            f'<div style="margin-top:4px;font-size:12px;color:#334155;">Expiry: <b>{html.escape(r["expiry_label"])}</b></div>'
            f'<div style="margin-top:2px;font-size:11px;color:#64748b;">{html.escape(r["detail"])}</div>'
            '</td></tr>'
        )

    hero_bg = "#7f1d1d" if has_alerts else "#0f172a"
    body_html = f"""<!DOCTYPE html>
<html><body style="margin:0;padding:16px;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#0f172a;">
  <div style="max-width:640px;margin:0 auto;">
    <div style="background:{hero_bg};color:#ffffff;border-radius:12px;padding:18px 20px;margin-bottom:14px;">
      <div style="font-size:11px;font-weight:700;letter-spacing:0.06em;text-transform:uppercase;color:#cbd5e1;">Meta Page Token Watchdog</div>
      <div style="font-size:20px;font-weight:800;margin-top:4px;">{'Action Required: Refresh Expiring Token' if has_alerts else 'All Facebook Page Tokens Healthy'}</div>
      <div style="font-size:12px;color:#cbd5e1;margin-top:4px;">{now_npt} &bull; Alert threshold: &le;{WARN_DAYS} days</div>
    </div>
    <table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;">
      {''.join(tr_html)}
    </table>
  </div>
</body></html>"""

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"META TOKEN WATCHDOG <{user}>"
    msg["To"] = to_email
    msg.attach(MIMEText(body_html, "html", "utf-8"))
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=25) as server:
        server.starttls()
        server.login(user, passwd)
        server.sendmail(user, [to_email], msg.as_string())
    print(f"[EMAIL SENT] Watchdog report delivered to {to_email}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Daily Meta Page Token expiry watchdog.")
    parser.add_argument("--force-email", action="store_true", help="Send health summary email even if all tokens are OK")
    args = parser.parse_args()

    results: List[Dict[str, Any]] = []
    for name, pid, env_var in PAGES:
        tok = (os.environ.get(env_var) or "").strip()
        if not tok:
            continue
        r = inspect_token(name, pid, tok)
        results.append(r)
        print(f"[{r['status']:13s}] {name:22s} | {r['expiry_label']:26s} | {r['detail']}")

    if not results:
        print("No FB_TOKEN_* secrets configured.")
        return 0

    has_alerts = any(r["alert"] for r in results)
    if has_alerts or args.force_email:
        send_alert_email(results, has_alerts=has_alerts)
    else:
        print("All configured Meta tokens healthy — no alert email needed.")
    return 1 if any(r["status"] in ("INVALID", "MISMATCH") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())

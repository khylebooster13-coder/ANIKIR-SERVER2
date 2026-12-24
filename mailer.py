import html as _html
import json
import urllib.error
import urllib.request
import config

RESEND_URL = "https://api.resend.com/emails"


class MailError(RuntimeError):
    pass


def enabled():
    return bool(config.RESEND_KEY)


def send_reset_code(to_email, username, code):
    if not config.RESEND_KEY:
        raise MailError("Email isn't set up on this server yet.")
    subject = f"{code} is your ANIKIR password reset code"
    text = (
        f"Hi {username},\n\n"
        f"Your ANIKIR password reset code is: {code}\n\n"
        "This code expires in 15 minutes. If you didn't ask to reset your password, you can ignore this email.\n"
    )
    html = (
        "<div style=\"background:#0b0b0c;color:#ededef;font-family:system-ui,-apple-system,Segoe UI,sans-serif;padding:32px 20px\">"
        "<div style=\"max-width:440px;margin:0 auto;background:#151517;border:1px solid #26262a;border-radius:14px;padding:28px\">"
        "<div style=\"font-size:18px;font-weight:800;letter-spacing:1px;margin-bottom:16px\">ANI<span style=\"color:#ff5a3c\">KIR</span></div>"
        f"<p style=\"margin:0 0 12px;color:#d4d4d8;font-size:15px\">Hi <strong>{_html.escape(username)}</strong>,</p>"
        "<p style=\"margin:0 0 18px;color:#a1a1aa;font-size:14px;line-height:1.5\">Use this code to reset your password. It expires in <strong>15 minutes</strong>.</p>"
        f"<div style=\"background:#0b0b0c;border:1px solid #2f2f35;border-radius:10px;padding:16px;text-align:center;font-size:30px;font-weight:800;letter-spacing:8px;color:#ffffff\">{code}</div>"
        "<p style=\"margin:18px 0 0;color:#71717a;font-size:12px;line-height:1.5\">If you didn't ask to reset your password, you can safely ignore this email.</p>"
        "</div></div>"
    )
    payload = json.dumps({
        "from": config.EMAIL_FROM,
        "to": [to_email],
        "subject": subject,
        "text": text,
        "html": html,
    }).encode("utf-8")
    req = urllib.request.Request(
        RESEND_URL,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {config.RESEND_KEY}",
            "Content-Type": "application/json",
            "User-Agent": "ANIKIR-Server/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            if r.status not in (200, 201):
                raise MailError("Couldn't send reset email.")
            return True
    except urllib.error.HTTPError as e:
        raise MailError(f"Email provider returned HTTP {e.code}.")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise MailError("Couldn't reach the email service.")

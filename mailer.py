import html as _html
import json
import urllib.error
import urllib.request
import config

RESEND_URL = "https://api.resend.com/emails"
LOGO_URL = "https://anikir.khria.tech/assets/anikir-mark-96.png"


class MailError(RuntimeError):
    pass


def enabled():
    return bool(config.RESEND_KEY)


def build_reset_email(to_email, username, code):
    site = (config.SITE_URL or "https://anikir.khria.tech").rstrip("/")
    u = _html.escape(str(username))
    cd = _html.escape(str(code))
    st = _html.escape(site)
    subject = f"{code} is your ANIKIR password reset code"
    text = (
        f"Hi {username},\n\n"
        f"Use this code to reset your ANIKIR password:\n\n"
        f"    {code}\n\n"
        "This code expires in 15 minutes and can only be used once.\n"
        "If you didn't request this, you can safely ignore this email.\n\n"
        f"— ANIKIR ({site})\n"
    )
    html = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<meta name=\"color-scheme\" content=\"dark\"><meta name=\"supported-color-schemes\" content=\"dark\">"
        f"<title>{_html.escape(subject)}</title></head>"
        "<body style=\"margin:0;padding:0;background:#0b0b0c;color:#ededef;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased\">"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" border=\"0\" style=\"background:#0b0b0c;padding:36px 16px\">"
        "<tr><td align=\"center\">"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" border=\"0\" style=\"max-width:480px;background:#151517;border:1px solid #26262b;border-top:3px solid #ff5a3c;border-radius:16px;overflow:hidden\">"
        "<tr><td style=\"padding:26px 28px 8px\">"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" border=\"0\"><tr>"
        "<td style=\"vertical-align:middle\">"
        "<table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\" border=\"0\"><tr>"
        f"<td style=\"vertical-align:middle;padding-right:10px\"><img src=\"{LOGO_URL}\" width=\"30\" height=\"30\" alt=\"ANIKIR\" style=\"display:block;border-radius:7px;border:0\"></td>"
        "<td style=\"vertical-align:middle;font-size:19px;font-weight:800;letter-spacing:0.8px;color:#ffffff\">ANI<span style=\"color:#ff5a3c\">KIR</span></td>"
        "</tr></table></td>"
        "<td align=\"right\" style=\"vertical-align:middle\">"
        "<span style=\"display:inline-block;padding:4px 10px;border-radius:999px;background:#201614;border:1px solid #44231c;color:#ff846d;font-size:10.5px;font-weight:700;letter-spacing:0.9px;text-transform:uppercase\">Security</span>"
        "</td></tr></table></td></tr>"
        "<tr><td style=\"padding:18px 28px 0\">"
        "<h1 style=\"margin:0 0 8px;font-size:23px;line-height:1.25;font-weight:700;color:#ffffff;letter-spacing:-0.3px\">Reset your password</h1>"
        f"<p style=\"margin:0 0 22px;font-size:14.5px;line-height:1.55;color:#a1a1aa\">Hi <strong style=\"color:#ededef\">{u}</strong>, enter this 6-digit verification code in ANIKIR to choose a new password.</p>"
        "</td></tr>"
        "<tr><td style=\"padding:0 28px\">"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" border=\"0\" style=\"background:#0c0c0e;border:1px solid #2e2e35;border-radius:12px\">"
        "<tr><td align=\"center\" style=\"padding:22px 16px 18px\">"
        "<div style=\"font-size:11px;font-weight:600;letter-spacing:1.2px;text-transform:uppercase;color:#71717a;margin-bottom:10px\">Verification Code</div>"
        f"<div style=\"font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;font-size:36px;font-weight:700;letter-spacing:10px;padding-left:10px;color:#ffffff;line-height:1.1\">{cd}</div>"
        "<div style=\"font-size:12px;color:#8e8e97;margin-top:12px\">Expires in <strong style=\"color:#d4d4d8\">15 minutes</strong> &middot; Single use</div>"
        "</td></tr></table></td></tr>"
        "<tr><td align=\"center\" style=\"padding:24px 28px 6px\">"
        f"<a href=\"{st}/login\" style=\"display:inline-block;padding:11px 22px;border-radius:9px;background:#ff5a3c;color:#ffffff;font-size:14px;font-weight:600;text-decoration:none\">Open ANIKIR</a>"
        "</td></tr>"
        "<tr><td style=\"padding:18px 28px 26px\">"
        "<p style=\"margin:0;padding-top:18px;border-top:1px solid #222227;font-size:12.5px;line-height:1.55;color:#71717a\">Didn&rsquo;t request a password reset? You can safely ignore this email &mdash; your account password won&rsquo;t change unless this code is entered.</p>"
        "</td></tr></table>"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" border=\"0\" style=\"max-width:480px\">"
        "<tr><td align=\"center\" style=\"padding:18px 12px 0;font-size:11.5px;line-height:1.5;color:#52525b\">"
        f"Sent by <a href=\"{st}\" style=\"color:#71717a;text-decoration:none;font-weight:600\">ANIKIR</a> &middot; Automated message, please do not reply."
        "</td></tr></table>"
        "</td></tr></table></body></html>"
    )
    return subject, text, html


def send_reset_code(to_email, username, code):
    if not config.RESEND_KEY:
        raise MailError("Email isn't set up on this server yet.")
    subject, text, html = build_reset_email(to_email, username, code)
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

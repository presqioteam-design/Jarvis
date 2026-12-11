"""
Outreach emails. Fixed wording (not AI-written) so every email is accurate
and on-message; only the business name, area, sender and a few category words
(hotel, hospital, school...) are filled in.
Plain text, one link, an opt-out line: this keeps Gmail from flagging them.
"""

from dataclasses import dataclass

from . import categories
from .presqio import PHONE, SIGNUP_URL, WEBSITE


@dataclass
class Email:
    subject: str
    body: str


SIGNATURE = """Regards,
{sender}
{phone} (call or WhatsApp)
{website}"""

OPT_OUT = 'If you\'d rather not hear from us, reply "stop" and we won\'t email you again.'

FIRST = """Hello {hotel} team,

We're writing from Presqio, a staff attendance and payroll tool that suits {fit} in {area}.

Your staff check in from the phone they already carry. Each check-in takes a selfie and a GPS reading at your {place}, so nobody can mark attendance for a colleague or check in from home. {shifts} Attendance flows straight into monthly payroll and payslips. There's no machine to buy and no app to install, and staff without a smartphone can use one shared tablet at the entrance.

If you run more than one {branch}, you can see all of them on one dashboard.

You can try it free for 14 days, no card needed:
{signup}

Or just reply to this email, or call us on {phone}, and we'll help you set it up.

{signature}

{opt_out}"""

FOLLOW_UP_1 = """Hello again,

A quick follow-up on staff attendance at {hotel}.

If month-end payroll means copying hours from a register, Presqio does that part for you. Attendance from the selfie check-ins goes straight into payroll, with loss-of-pay days suggested automatically and payslips that include PAN, UAN, ESI and bank details.

The 14-day free trial is here: {signup}
Or we're happy to walk you through it on a 10-minute call: {phone}

{signature}

{opt_out}"""

FOLLOW_UP_2 = """Hello,

This is our last note about Presqio for {hotel}.

If staff attendance isn't a priority right now, no problem, and we won't follow up again. If it is, you can start the free trial any time at {signup}, or call us on {phone}.

Thank you for your time.

{signature}"""

SEQUENCE = [FIRST, FOLLOW_UP_1, FOLLOW_UP_2]

# Outside India the same emails, without India's payroll words (PAN, UAN, ESI, loss-of-pay, monthly runs).
ABROAD = {
    0: ("Attendance flows straight into monthly payroll and payslips.", "Attendance flows straight into payroll and payslips."),
    1: ("""If month-end payroll means copying hours from a register, Presqio does that part for you. Attendance from the selfie check-ins goes straight into payroll, with loss-of-pay days suggested automatically and payslips that include PAN, UAN, ESI and bank details.""",
        """If payroll day means copying hours from a paper register or a spreadsheet, Presqio does that part for you. Hours from the selfie check-ins go straight into payroll, with unpaid days worked out automatically and payslips ready to share."""),
}

# Presqio's kind of business for each category: the sign-up link carries it, so the trial starts
# with shifts and leave types that suit them.
PRESQIO_TYPE = {
    "hotels": "restaurant", "hospitals": "clinic", "schools": "school", "restaurants": "restaurant",
    "factories": "factory", "retail": "retail", "it": "office", "offices": "office",
    "security": "security", "gyms": "salon", "coaching": "school",
}


def signup_link(category: str | None) -> str:
    kind = PRESQIO_TYPE.get(categories.get(category).key)
    return f"{SIGNUP_URL}?type={kind}" if kind else SIGNUP_URL


def render(step: int, hotel: str, area: str, sender: str = "Presqio Team", category: str | None = None,
           phone: str = PHONE, website: str = WEBSITE, country: str = "IN", postal_address: str = "") -> Email:
    """step 0 = first email; 1 and 2 are follow-ups sent as replies in the same thread.
    Outside India the wording drops India's payroll terms, and the postal address goes under the
    opt-out line (the USA's CAN-SPAM law asks for one)."""
    cat = categories.get(category)
    fields = {"hotel": hotel.strip(), "area": area.strip() or "your area", "signup": signup_link(category), "phone": phone,
              "fit": cat.fit, "place": cat.place, "shifts": cat.shifts, "branch": cat.branch}
    sender = sender if "presqio" in sender.lower() else f"{sender}\nPresqio"
    signature = SIGNATURE.format(sender=sender, phone=phone, website=website)
    text = SEQUENCE[step]
    if country != "IN" and step in ABROAD:
        text = text.replace(*ABROAD[step])
    opt_out = OPT_OUT
    if country != "IN" and postal_address.strip():
        signature += f"\n{postal_address.strip()}"
    body = text.format(**fields, signature=signature, opt_out=opt_out)
    subject = f"Staff attendance for {fields['hotel']}"
    return Email(subject=subject if step == 0 else f"Re: {subject}", body=body)


def area_from(address: str, campaign_label: str = "") -> str:
    """'Madhapur, Hyderabad, Telangana' -> 'Madhapur'."""
    source = campaign_label or address
    return source.split(",")[0].strip()

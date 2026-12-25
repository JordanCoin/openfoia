"""Delivery gateways for sending FOIA requests.

Adapters for different delivery methods:
- Fax (via Twilio)
- Mail (via Lob, or MailmanAPI without an account)
- Email (via SMTP or API)
- Web Portal (via browser automation)
"""

from .base import DeliveryGateway, DeliveryResult
from .email import EmailGateway
from .fax import TwilioFaxGateway
from .mail import LobMailGateway
from .mailmanapi import MailmanAPIGateway

__all__ = [
    "DeliveryGateway",
    "DeliveryResult",
    "EmailGateway",
    "LobMailGateway",
    "MailmanAPIGateway",
    "TwilioFaxGateway",
]
